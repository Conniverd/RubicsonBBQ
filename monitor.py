"""
Desktop monitor for the Rubicson Smart BBQ Thermometer and the iDigit A550 two-probe thermometer.

Live probe temperature with a progress ring towards your target, session
min/max, rate of rise and time-to-target, a graph, a target alarm, calibration,
and a notification-area (tray) icon showing the current temperature.
Every reading is logged to logs/session-<timestamp>.csv.

    .venv\\Scripts\\python monitor.py
"""

from __future__ import annotations

import asyncio
import bisect
import csv
import datetime as dt
import math
import os
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

import idigit
import rubicson
import theme as T
from appconfig import APP_DIR, LOG_DIR, SETTINGS_PATH, load_settings, save_settings  # noqa: F401
from calibration import STABLE_TOLERANCE_C, STABLE_WINDOW_S, CalibrationDialog
from settings_dialog import SettingsDialog
from theme import F, px
from tray import Tray, promote_in_taskbar

try:
    import winsound
except ImportError:  # non-Windows
    winsound = None

STALE_AFTER_S = 30
NEAR_TARGET_C = 5          # tray icon turns orange this close to the target
RATE_WINDOW_S = 180        # rate of rise is fitted over this many seconds
GRAPH_WINDOWS = {"10m": 600, "30m": 1800, "1h": 3600, "3h": 10800, "All": None}
FULL_RES_S = 10800         # every reading is kept this long (the longest graph window short of All)
THIN_S = 30                # older readings are thinned to one per this many seconds
COMPACT_EVERY = 3600       # thin again after this many new readings (about an hour)

PRESETS = [
    ("Beef, rare", 52), ("Beef, medium rare", 57), ("Beef, medium", 63), ("Beef, well done", 71),
    ("Pork", 63), ("Pulled pork", 93), ("Brisket", 95),
    ("Chicken / turkey", 74), ("Fish", 60),
    ("Sourdough bread", 96),
]

RESOURCE_DIR = pathlib.Path(getattr(sys, "_MEIPASS", pathlib.Path(__file__).parent))
SOUND_DIR = RESOURCE_DIR / "sounds"
ALARM_SOUNDS = [  # file stem in sounds/, menu label
    ("bright-chimes", "Bright chimes"),
    ("three-tones", "Three tones"),
    ("single-bell", "Single bell"),
    ("soft-swell", "Soft swell"),
    ("low-pulses", "Low pulses"),
    ("high-shimmer", "High shimmer (quiet)"),
]
DEFAULT_SOUND = "bright-chimes"


class BleWorker(threading.Thread):
    """Runs the asyncio BLE scanner in a background thread and pushes readings to a queue.

    While enabled it keeps itself alive: if the scan fails it retries, and if nothing has
    been heard for RESTART_AFTER_S (Windows sometimes stops delivering advertisements
    without any error, e.g. after sleep or a Bluetooth hiccup) the scanner is restarted.
    Puts ("ble", "restart") on the queue each time it restarts after silence.
    """

    RESTART_AFTER_S = 20
    RETRY_AFTER_ERROR_S = 3
    STOP_TIMEOUT_S = 5

    def __init__(self, out: queue.Queue):
        super().__init__(daemon=True)
        self.out = out
        self.loop: asyncio.AbstractEventLoop | None = None
        self.enabled = True
        self._quit = False
        self._wake: asyncio.Event | None = None
        self._last_heard = time.monotonic()
        self._readings = 0

    def run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._wake = asyncio.Event()
        self.loop.run_until_complete(self._main())

    def _on_reading(self, r) -> None:
        self._last_heard = time.monotonic()
        self._readings += 1
        self.out.put(r)

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake early when enabled/quit changes."""
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _main(self) -> None:
        while not self._quit:
            if not self.enabled:
                await self._sleep(3600)
                continue
            self._last_heard = time.monotonic()
            self._readings = 0
            stop = asyncio.Event()
            task = asyncio.ensure_future(rubicson.listen(self._on_reading, stop=stop))
            self._log("scan started")
            silent = False
            while not task.done() and self.enabled and not self._quit:
                await self._sleep(1)
                if time.monotonic() - self._last_heard > self.RESTART_AFTER_S:
                    silent = True
                    break
            reason = ("quit" if self._quit else "stopped by user" if not self.enabled
                      else f"nothing heard for {self.RESTART_AFTER_S}s" if silent else "scan ended by itself")
            self._log(f"stopping scan ({reason}; {self._readings} readings)")
            stop.set()
            # bleak's WinRT scanner can wait forever for Windows to confirm a start or stop.
            # Never let that block us: give it a few seconds, then cancel, then abandon it.
            await asyncio.wait({task}, timeout=self.STOP_TIMEOUT_S)
            if not task.done():
                self._log(f"scan did not stop within {self.STOP_TIMEOUT_S}s, cancelling")
                task.cancel()
                await asyncio.wait({task}, timeout=2)
            if not task.done():
                self._log("scan still stuck, abandoning it")
                self.out.put(("ble", "restart"))
                continue  # leave the stuck scan behind and start a fresh one
            try:
                task.result()
            except asyncio.CancelledError:
                pass
            except Exception as e:  # noqa: BLE001  - adapter off, driver hiccup, ...
                self._log(f"scan error: {type(e).__name__}: {e}")
                if self.enabled and not self._quit:
                    self.out.put(e)
                    await self._sleep(self.RETRY_AFTER_ERROR_S)
                continue
            if silent and self.enabled and not self._quit:
                self.out.put(("ble", "restart"))
                await asyncio.sleep(0.5)  # give Windows a moment before the new scan

    def _log(self, msg: str) -> None:
        """Append to logs/ble-events.log, so connection problems can be diagnosed afterwards."""
        try:
            path = LOG_DIR / "ble-events.log"
            if path.exists() and path.stat().st_size > 1_000_000:
                path.replace(path.with_suffix(".old.log"))
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
        except OSError:
            pass

    def _poke(self) -> None:
        if self.loop and self._wake:
            self.loop.call_soon_threadsafe(self._wake.set)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self._poke()

    def stop(self) -> None:
        self._quit = True
        self._poke()


def fmt_age(s: float) -> str:
    s = max(0, round(s))
    return f"{s}s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60:02d} min"


def fmt_minutes(m: float) -> str:
    m = max(0, round(m))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def blend(color: str, bg: str, a: float) -> str:
    """Mix colour into background (a = colour share), for dimmed fills on the dark canvas."""
    c1 = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    c2 = [int(bg[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(a * x + (1 - a) * y):02x}" for x, y in zip(c1, c2))


# key, display name, graph/card colour, device ("rubicson" / "idigit": turned on and off together)
PROBE_DEFS = [
    ("rub", "Rubicson", T.ACCENT, "rubicson"),
    ("id1", "iDigit 1", "#4da3ff", "idigit"),
    ("id2", "iDigit 2", "#b98cff", "idigit"),
]
DEVICE_NAMES = {"rubicson": "Rubicson", "idigit": "iDigit"}


class Probe:
    """One temperature probe: its readings, session min/max, target and alarm state.

    Values are stored *uncalibrated* and in degC; each probe's calibration and the
    chosen unit are applied for display.
    """

    def __init__(self, key: str, name: str, color: str, device: str):
        self.key, self.name, self.color, self.device = key, name, color, device
        self.history: list[tuple[dt.datetime, float]] = []
        self.ts: list[float] = []                # history's times as epoch seconds, for bisect
        self._compacted_at = 0                   # len(history) after the last compaction
        self.sess_min: float | None = None
        self.sess_max: float | None = None
        self.sess_start = dt.datetime.now()
        self.value: float | None = None          # latest reading, None = no probe plugged in
        self.last_time: dt.datetime | None = None
        self.target: float | None = None
        self.alarm_silenced = False
        self.was_reached = False
        self.alarm_active = False

    def add(self, t: dt.datetime, value: float | None) -> None:
        self.last_time = t
        self.value = value
        if value is None:
            return
        if not self.history or (t - self.history[-1][0]).total_seconds() >= 1:
            self.history.append((t, value))
            self.ts.append(t.timestamp())
            if len(self.history) - self._compacted_at >= COMPACT_EVERY:
                self._compact()
        self.sess_min = value if self.sess_min is None else min(self.sess_min, value)
        self.sess_max = value if self.sess_max is None else max(self.sess_max, value)

    def since(self, seconds: float, now: dt.datetime | None = None) -> list[tuple[dt.datetime, float]]:
        """The readings of the last `seconds` (a binary search, not a scan of the whole history)."""
        cutoff = (now or dt.datetime.now()).timestamp() - seconds
        return self.history[bisect.bisect_left(self.ts, cutoff):]

    def _compact(self) -> None:
        """Thin readings older than FULL_RES_S to one per THIN_S, so a run of days stays small and fast.

        The newest FULL_RES_S keep every reading (rate, stability and the 10m..3h graphs use those).
        """
        cut = bisect.bisect_left(self.ts, self.ts[-1] - FULL_RES_S)
        kept: list[tuple[dt.datetime, float]] = []
        last = -math.inf
        for (t, v), s in zip(self.history[:cut], self.ts[:cut]):
            if s - last >= THIN_S:
                kept.append((t, v))
                last = s
        self.history = kept + self.history[cut:]
        self.ts = [t.timestamp() for t, _ in kept] + self.ts[cut:]
        self._compacted_at = len(self.history)

    def reset_session(self) -> None:
        self.sess_min = self.sess_max = self.value
        self.sess_start = dt.datetime.now()

    def forget_live(self) -> None:
        self.value = None
        self.last_time = None


class Monitor(tk.Tk):
    def __init__(self) -> None:
        T.enable_dpi_awareness()
        super().__init__()
        T.init(self)
        self.title("BBQ Thermometer")
        self.geometry(f"{px(1080)}x{px(720)}")
        self.minsize(px(960), px(660))
        self.configure(bg=T.BG)
        self.icon_path = str(RESOURCE_DIR / "icon.ico")
        try:
            self.iconbitmap(self.icon_path)
        except Exception:  # noqa: BLE001
            pass

        self.q: queue.Queue = queue.Queue()
        self.settings = load_settings()
        self.fahrenheit = self.settings.get("unit") == "F"
        # Probes hold *uncalibrated* values; calibration is applied when displaying,
        # so changing calibration updates everything.
        self.probes = [Probe(*d) for d in PROBE_DEFS]
        self.pmap = {p.key: p for p in self.probes}
        self.rub = self.pmap["rub"]
        self.cals: dict[str, dict] = self._load_calibration()
        self.enabled = {"rubicson": bool(self.settings.get("rubicson_enabled", True)),
                        "idigit": bool(self.settings.get("idigit_enabled", True))}
        self.settings_win = None
        targets = dict(self.settings.get("targets") or {})
        if "target_c" in self.settings and "rub" not in targets:  # settings from before iDigit support
            targets["rub"] = self.settings["target_c"]
        for p in self.probes:
            t = targets.get(p.key)
            p.target = None if t is None else float(t)
        self.sel = self.pmap.get(self.settings.get("selected_probe"), self.rub)
        if not self.device_on(self.sel) and self.visible_probes():
            self.sel = self.visible_probes()[0]
        self.cal_win: CalibrationDialog | None = None
        self.last: rubicson.Reading | None = None   # latest Rubicson advertisement
        self.idigit_status = "searching" if self.idigit_enabled else "off"
        self.idigit_address: str | None = self.settings.get("idigit_address")
        self.idigit_battery: int | None = None
        self.last_logged: tuple | None = None
        self.alarm_active = False     # any probe alarming
        self.alarm_sound_on = False   # the looping alarm sound is playing
        self.flash_on = False
        self.bt_error: str | None = None
        self.monitoring = True
        self.reconnects = 0          # scanner restarts after silence, this session
        self._graph_xy: list[tuple[float, float, dt.datetime, float]] = []
        self._hover_x: int | None = None

        LOG_DIR.mkdir(exist_ok=True)
        self.log_path = LOG_DIR / f"session-{dt.datetime.now():%Y%m%d-%H%M%S}.csv"
        self.log_fh = self.log_path.open("w", newline="", encoding="utf-8")
        self.log = csv.writer(self.log_fh)
        self.log.writerow(["time", "probe_c", "probe_uncalibrated_c", "gain", "offset_c", "session_min_c",
                           "session_max_c", "device_max_c", "device_min_c", "battery", "rssi", "raw_hex",
                           "idigit1_c", "idigit2_c", "idigit_battery"])

        self._build_ui()
        T.dark_titlebar(self)
        self.tray = Tray(on_show=lambda: self.q.put(("tray", "show")),
                         on_silence=lambda: self.q.put(("tray", "silence")),
                         on_toggle=lambda: self.q.put(("tray", "toggle")),
                         on_exit=lambda: self.q.put(("tray", "exit")))
        self.worker = BleWorker(self.q)
        self.worker.enabled = self.enabled["rubicson"]
        self.worker.start()
        self.idigit_worker = idigit.IDigitWorker(self.q, self.idigit_address, log=self.worker._log)
        self.idigit_worker.enabled = self.idigit_enabled
        self.idigit_worker.start()
        self.protocol("WM_DELETE_WINDOW", self._on_close_button)
        self.after(200, self._poll)
        self.after(500, self._tick)
        self._promote_tries = 0
        self.after(3000, self._promote_tray_icon)

    # ================================================================ UI
    def _build_ui(self) -> None:
        root = tk.Frame(self, bg=T.BG)
        root.pack(fill="both", expand=True, padx=px(22), pady=px(18))

        # ---- header
        hdr = tk.Frame(root, bg=T.BG)
        hdr.pack(fill="x")
        logo = tk.Canvas(hdr, width=px(38), height=px(38), bg=T.BG, highlightthickness=0)
        logo.pack(side="left")
        self._draw_logo(logo, px(38))
        titles = tk.Frame(hdr, bg=T.BG)
        titles.pack(side="left", padx=(px(12), 0))
        tk.Label(titles, text="BBQ Thermometer", bg=T.BG, fg=T.FG, font=F.title).pack(anchor="w")
        self.device_lbl = tk.Label(titles, text="Rubicson Smart BBQ · searching…", bg=T.BG, fg=T.MUTED,
                                   font=F.small)
        self.device_lbl.pack(anchor="w")

        self.signal_cv = tk.Canvas(hdr, width=px(70), height=px(28), bg=T.BG, highlightthickness=0)
        self.signal_cv.pack(side="right")
        self.batt_cv = tk.Canvas(hdr, width=px(80), height=px(28), bg=T.BG, highlightthickness=0)
        self.batt_cv.pack(side="right", padx=(px(8), px(4)))
        self.run_btn = T.FlatButton(hdr, "Stop", self.toggle_monitoring, small=True)
        self.run_btn.pack(side="right", padx=(px(10), 0))
        self.pill_cv = tk.Canvas(hdr, width=px(260), height=px(28), bg=T.BG, highlightthickness=0)
        self.pill_cv.pack(side="right", padx=(0, px(8)))

        # ---- main grid
        main = tk.Frame(root, bg=T.BG)
        main.pack(fill="both", expand=True, pady=(px(18), 0))
        main.columnconfigure(0, minsize=px(350))
        main.columnconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)

        left = tk.Frame(main, bg=T.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(16)))
        right = tk.Frame(main, bg=T.BG)
        right.grid(row=0, column=1, sticky="nsew")

        # hero ring
        hero = T.Card(left, pad=18)
        hero.pack(fill="x")
        self.ring = tk.Canvas(hero.body, width=px(260), height=px(260), bg=T.CARD, highlightthickness=0)
        self.ring.pack()
        self.hero_status = tk.Label(hero.body, text="Looking for the thermometer…", bg=T.CARD, fg=T.MUTED,
                                    font=F.body_sb)
        self.hero_status.pack(pady=(px(10), 0))

        # target
        tgt = T.Card(left, pad=16)
        tgt.pack(fill="both", expand=True, pady=(px(16), 0))
        top = tk.Frame(tgt.body, bg=T.CARD)
        top.pack(fill="x")
        self.target_title = T.caps_label(top, "Target")
        self.target_title.pack(side="left")
        self.presets_btn = T.FlatButton(top, "Presets  ▾", self._show_presets, kind="ghost", small=True)
        self.presets_btn.pack(side="right")

        row = tk.Frame(tgt.body, bg=T.CARD)
        row.pack(fill="x", pady=(px(10), 0))
        T.FlatButton(row, "−", lambda: self._nudge_target(-1)).pack(side="left")
        self._target_job: str | None = None
        self.target_var = tk.StringVar(value=self.target_text(self.sel.target))
        te = T.entry(row, self.target_var, width=5, font=F.input, justify="center")
        te.pack(side="left", padx=px(6))
        te.bind("<KeyRelease>", lambda _e: self._on_target_typed())
        te.bind("<Return>", self._apply_target)
        te.bind("<KP_Enter>", self._apply_target)
        te.bind("<FocusOut>", self._apply_target)
        T.FlatButton(row, "+", lambda: self._nudge_target(1)).pack(side="left")
        self.target_unit_lbl = tk.Label(row, text=self.U, bg=T.CARD, fg=T.MUTED, font=F.body)
        self.target_unit_lbl.pack(side="left", padx=(px(8), 0))
        T.FlatButton(row, "Clear", lambda: self._set_target_text(""), kind="ghost", small=True).pack(side="right")

        self.alarm_area = tk.Frame(tgt.body, bg=T.CARD)
        self.alarm_area.pack(fill="x", pady=(px(12), 0))
        self.alarm_hint = tk.Label(self.alarm_area, text="", bg=T.CARD, fg=T.MUTED, font=F.small,
                                   justify="left", wraplength=px(300))
        self.alarm_hint.pack(anchor="w")
        self.silence_btn = T.FlatButton(self.alarm_area, "Silence alarm", self._silence, kind="danger")

        # alarm sound picker
        srow = tk.Frame(tgt.body, bg=T.CARD)
        srow.pack(fill="x", pady=(px(10), 0))
        tk.Label(srow, text="Sound:", bg=T.CARD, fg=T.MUTED, font=F.small).pack(side="left")
        self.sound_btn = T.FlatButton(srow, "", self._show_sounds, kind="ghost", small=True)
        self.sound_btn.pack(side="left", padx=(px(2), 0))
        T.FlatButton(srow, "▶ Test", self._test_sound, kind="ghost", small=True).pack(side="left")
        self.sound_var = tk.StringVar(value=self.settings.get("alarm_sound", DEFAULT_SOUND))
        if self.sound_var.get() not in dict(ALARM_SOUNDS):
            self.sound_var.set(DEFAULT_SOUND)
        self.sounds_menu = tk.Menu(self, tearoff=0, bg=T.CARD_HI, fg=T.FG, activebackground=T.ACCENT,
                                   activeforeground="#1a0f08", selectcolor=T.ACCENT, font=F.body, bd=0,
                                   relief="flat")
        for key, label in ALARM_SOUNDS:
            self.sounds_menu.add_radiobutton(label=label, value=key, variable=self.sound_var,
                                             command=self._on_sound_change)
        self._update_sound_label()

        self.presets_menu = tk.Menu(self, tearoff=0, bg=T.CARD_HI, fg=T.FG, activebackground=T.ACCENT,
                                    activeforeground="#1a0f08", font=F.body, bd=0, relief="flat")
        self._fill_presets_menu()

        # probe cards: one per probe of the turned-on thermometers; click to show it in the ring / tiles / target
        strip = tk.Frame(right, bg=T.BG)
        strip.pack(fill="x", pady=(0, px(12)))
        self.card_strip = strip
        self.cards: dict[str, dict] = {}
        for p in self.probes:
            card = T.Card(strip, pad=10)
            head = tk.Frame(card.body, bg=T.CARD)
            head.pack(fill="x")
            dot = tk.Canvas(head, width=px(10), height=px(10), bg=T.CARD, highlightthickness=0)
            dot.create_oval(1, 1, px(10) - 1, px(10) - 1, fill=p.color, outline="")
            dot.pack(side="left", padx=(0, px(6)))
            name = T.caps_label(head, p.name)
            name.pack(side="left")
            badge = tk.Label(head, text="", bg=T.CARD, fg=T.MUTED, font=F.caps)
            badge.pack(side="right")
            temp = tk.Label(card.body, text="—", bg=T.CARD, fg=T.FG, font=F.value)
            temp.pack(anchor="w", pady=(px(2), 0))
            sub = tk.Label(card.body, text="", bg=T.CARD, fg=T.MUTED, font=F.small)
            sub.pack(anchor="w")
            widgets = [card, card.body, head, dot, name, badge, temp, sub]
            for w in widgets:
                w.bind("<Button-1>", lambda _e, key=p.key: self._select_probe(key))
                w.config(cursor="hand2")
            self.cards[p.key] = {"card": card, "badge": badge, "temp": temp, "sub": sub}

        # stat tiles
        tiles = tk.Frame(right, bg=T.BG)
        tiles.pack(fill="x")
        self.tiles_frame = tiles
        self._layout_cards()
        self.tiles: dict[str, tuple[tk.Label, tk.Label]] = {}
        self.device_tiles: dict[str, tk.Label] = {}
        for i, (key, title) in enumerate((("max", "Session max"), ("min", "Session min"),
                                          ("rate", "Rate"), ("eta", "Time to target"))):
            tiles.columnconfigure(i, weight=1, uniform="tiles")
            card = T.Card(tiles, pad=14)
            card.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else px(12), 0))
            T.caps_label(card.body, title).pack(anchor="w")
            val = tk.Label(card.body, text="—", bg=T.CARD, fg=T.FG, font=F.value)
            val.pack(anchor="w", pady=(px(4), 0))
            sub = tk.Label(card.body, text="", bg=T.CARD, fg=T.FAINT, font=F.small)
            sub.pack(anchor="w")
            self.tiles[key] = (val, sub)
            if key in ("max", "min"):
                # the thermometer's own max/min since it was switched on (covers time before the app ran)
                dev = tk.Label(card.body, text="", bg=T.CARD, fg=T.MUTED, font=F.small)
                dev.pack(anchor="w", pady=(px(6), 0))
                self.device_tiles[key] = dev

        # graph
        gcard = T.Card(right, pad=16)
        gcard.pack(fill="both", expand=True, pady=(px(16), 0))
        gh = tk.Frame(gcard.body, bg=T.CARD)
        gh.pack(fill="x")
        tk.Label(gh, text="Temperature", bg=T.CARD, fg=T.FG, font=F.h2).pack(side="left")
        self.range = T.Segmented(gh, list(GRAPH_WINDOWS), self.settings.get("graph_range", "30m"),
                                 command=self._on_range)
        self.range.pack(side="right")
        self.canvas = tk.Canvas(gcard.body, bg=T.CARD, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=(px(10), 0))
        self.canvas.bind("<Configure>", lambda _e: self._draw_graph())
        self.canvas.bind("<Motion>", self._on_graph_motion)
        self.canvas.bind("<Leave>", self._on_graph_leave)
        self.legend = tk.Frame(gh, bg=T.CARD)
        self.legend.pack(side="left", padx=(px(14), 0))
        self.legend_items: dict[str, tk.Label] = {}
        for p in self.probes:
            lbl = tk.Label(self.legend, text=f"● {p.name}", bg=T.CARD, fg=p.color, font=F.small)
            self.legend_items[p.key] = lbl

        # ---- footer
        foot = tk.Frame(root, bg=T.BG)
        foot.pack(fill="x", side="bottom", pady=(px(12), 0), before=main)  # always visible
        T.FlatButton(foot, "⚙  Settings…", self.open_settings, kind="secondary", small=True).pack(side="left")
        self.cal_lbl = tk.Label(foot, text="", bg=T.BG, fg=T.FAINT, font=F.small)
        self.cal_lbl.pack(side="left", padx=(px(12), px(4)))
        T.FlatButton(foot, "Calibrate…", lambda: self.open_calibration(self.sel), kind="ghost",
                     small=True).pack(side="left")
        T.FlatButton(foot, "Reset min/max", self._reset_session, kind="ghost", small=True).pack(side="left")
        T.FlatButton(foot, f"Log: {self.log_path.name}", self._open_logs, kind="ghost", small=True).pack(
            side="right")
        self._update_cal_label()

    @staticmethod
    def _draw_logo(c: tk.Canvas, s: int) -> None:
        T.rounded_rect(c, 1, 1, s - 1, s - 1, px(9), fill=T.ACCENT, outline="")
        cx = s / 2
        c.create_line(cx, s * 0.22, cx, s * 0.62, fill="#1a0f08", width=px(5), capstyle="round")
        r = s * 0.13
        c.create_oval(cx - r, s * 0.66 - r, cx + r, s * 0.66 + r, fill="#1a0f08", outline="")

    # ================================================================ data
    def _poll(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                if isinstance(item, Exception):
                    self.bt_error = str(item) or type(item).__name__
                elif isinstance(item, tuple) and item and item[0] == "tray":
                    self._on_tray(item[1])
                elif isinstance(item, tuple) and item == ("ble", "restart"):
                    self.reconnects += 1
                elif isinstance(item, tuple) and item and item[0] == "idigit":
                    if self.monitoring and self.idigit_enabled:  # drop stragglers after turning it off
                        self._on_idigit(item)
                elif not (self.monitoring and self.enabled["rubicson"]):
                    pass  # a straggler from the scan that was just stopped
                else:
                    self.bt_error = None
                    self._on_reading(item)
        except queue.Empty:
            pass
        self.after(200, self._poll)

    # ---- units: everything is kept in degC; these convert for display and for typed input
    @property
    def U(self) -> str:
        return "°F" if self.fahrenheit else "°C"

    def disp(self, c: float | None) -> float | None:
        """degC -> display unit, rounded to 0.1."""
        if c is None:
            return None
        return round(c * 1.8 + 32 if self.fahrenheit else c, 1) + 0.0  # +0.0 avoids "-0.0"

    def from_disp(self, v: float | None) -> float | None:
        """Display unit -> degC."""
        if v is None:
            return None
        return (v - 32) / 1.8 if self.fahrenheit else v

    def disp_delta(self, d: float) -> float:
        """A temperature difference (or a rate) in the display unit."""
        return d * 1.8 if self.fahrenheit else d

    def fmt(self, c: float | None, unit: bool = True) -> str:
        v = self.disp(c)
        if v is None:
            return "—"
        return f"{v:.1f}{self.U}" if unit else f"{v:.1f}°"

    def target_text(self, c: float | None) -> str:
        """A target for display/typing: whole numbers stay whole (e.g. 200 °F stored as 93.33 °C)."""
        return "" if c is None else f"{round(self.disp(c)):g}" if abs(self.disp(c) - round(self.disp(c))) < 0.06 \
            else f"{self.disp(c):g}"

    def set_unit(self, fahrenheit: bool) -> None:
        if fahrenheit == self.fahrenheit:
            return
        self._apply_target()  # a half-typed target is in the old unit
        self.fahrenheit = fahrenheit
        self.settings["unit"] = "F" if fahrenheit else "C"
        save_settings(self.settings)
        self.target_unit_lbl.config(text=self.U)
        self.target_var.set(self.target_text(self.sel.target))
        self._fill_presets_menu()
        self._update_cal_label()
        if self.cal_win is not None and self.cal_win.winfo_exists():
            self.cal_win.close()
        self._refresh()

    def _fill_presets_menu(self) -> None:
        self.presets_menu.delete(0, "end")
        for name, temp in PRESETS:
            shown = f"{round(self.disp(temp))}"  # e.g. 96 °C -> 205 °F
            self.presets_menu.add_command(label=f"{name}   {shown}{self.U}",
                                          command=lambda s=shown: self._set_target_text(s))

    # ---- thermometers turned on/off in Settings
    def device_on(self, p: Probe) -> bool:
        return self.enabled[p.device]

    @property
    def idigit_enabled(self) -> bool:
        return self.enabled["idigit"]

    def visible_probes(self) -> list[Probe]:
        return [p for p in self.probes if self.device_on(p)]

    def set_device_enabled(self, device: str, on: bool) -> None:
        """Turn a thermometer on or off. Off: stop listening/connecting and hide it everywhere.
        (The iDigit takes one connection at a time: turning it off lets a phone have it.)"""
        if self.enabled[device] == on:
            return
        self.enabled[device] = on
        self.settings[f"{device}_enabled"] = on
        save_settings(self.settings)
        if device == "rubicson":
            self.worker.set_enabled(self.monitoring and on)
            self.last = None
            self.bt_error = None
        else:
            self.idigit_worker.set_enabled(self.monitoring and on)
            self.idigit_status = "searching" if on else "off"
        for p in self.probes:
            if p.device == device:
                p.forget_live()
                p.alarm_silenced = False
        vis = self.visible_probes()
        if vis and self.sel not in vis:
            self._select_probe(vis[0].key)
        elif on and len(vis) == len([p for p in self.probes if p.device == device]):
            self._select_probe(vis[0].key)  # the only thermometer on: show it
        self._layout_cards()
        self._refresh()

    def _layout_cards(self) -> None:
        """Show one card per probe of the turned-on thermometers, sharing the width evenly."""
        strip = self.card_strip
        for i in range(len(self.probes)):
            strip.columnconfigure(i, weight=0, uniform="")
        for w in self.cards.values():
            w["card"].grid_forget()
        vis = self.visible_probes()
        for i, p in enumerate(vis):
            strip.columnconfigure(i, weight=1, uniform="cards")
            self.cards[p.key]["card"].grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else px(12), 0))
        # a single card is just a repeat of the ring, so the strip is only shown for two or more
        if len(vis) >= 2:
            strip.pack(fill="x", pady=(0, px(12)), before=self.tiles_frame)
        else:
            strip.pack_forget()

    # ---- calibration, per probe: corrected = gain * probe + offset (degC)
    def _load_calibration(self) -> dict[str, dict]:
        cals = {k: dict(v) for k, v in (self.settings.get("calibration") or {}).items() if k in self.pmap}
        if "rub" not in cals and ("gain" in self.settings or "offset_c" in self.settings):
            # settings from before per-probe calibration: it was the Rubicson's
            cals["rub"] = {"gain": float(self.settings.get("gain", 1.0)),
                           "offset_c": float(self.settings.get("offset_c", 0.0))}
            if self.settings.get("cal_points"):
                cals["rub"]["points"] = self.settings["cal_points"]
        return cals

    def cal_of(self, p: Probe) -> tuple[float, float]:
        c = self.cals.get(p.key) or {}
        return float(c.get("gain", 1.0)), float(c.get("offset_c", 0.0))

    def cal_points(self, p: Probe) -> list | None:
        return (self.cals.get(p.key) or {}).get("points")

    def _pcal(self, p: Probe, v: float | None) -> float | None:
        """Calibrated degC for a probe's uncalibrated value."""
        if v is None:
            return None
        g, o = self.cal_of(p)
        return round(g * v + o, 2) + 0.0

    def stability(self, p: Probe | None = None) -> tuple[bool, float | None]:
        """(stable?, spread in degC) of the uncalibrated probe over the last STABLE_WINDOW_S seconds."""
        p = p or self.rub
        h = p.history
        if not h or self._state(p) != "live":
            return False, None
        now = dt.datetime.now()
        recent = [v for _, v in p.since(STABLE_WINDOW_S, now)]
        span = (now - h[0][0]).total_seconds()
        if len(recent) < 2 or span < STABLE_WINDOW_S:
            return False, None
        spread = max(recent) - min(recent)
        return spread <= STABLE_TOLERANCE_C, spread

    def current_temp(self, p: Probe | None = None) -> float | None:
        """Calibrated degC of a probe (default: the Rubicson), or None."""
        p = p or self.rub
        return self._pcal(p, p.value)

    def rate_per_min(self, p: Probe | None = None) -> float | None:
        """Rate of change in degC/min (least squares over RATE_WINDOW_S)."""
        p = p or self.sel
        if not p.history:
            return None
        pts = p.since(RATE_WINDOW_S)
        if len(pts) < 5 or (pts[-1][0] - pts[0][0]).total_seconds() < 60:
            return None
        gain = self.cal_of(p)[0]
        xs = [(t - pts[0][0]).total_seconds() / 60 for t, _ in pts]
        ys = [gain * v for _, v in pts]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        den = sum((x - mx) ** 2 for x in xs)
        return None if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den

    def eta_minutes(self, p: Probe | None = None) -> float | None:
        p = p or self.sel
        cur, target, rate = self.current_temp(p), p.target, self.rate_per_min(p)
        if cur is None or target is None or rate is None or cur >= target or rate < 0.05:
            return None
        m = (target - cur) / rate
        return m if m < 24 * 60 else None

    def _on_reading(self, r: rubicson.Reading) -> None:
        self.last = r
        self.rub.add(r.time, r.current if r.probe_connected else None)
        self._log_row(r.time)
        self._update_cal_win()

    def _on_idigit(self, item: tuple) -> None:
        if item[1] == "status":
            self.idigit_status = item[2]
            if item[3] and item[3] != self.idigit_address:
                self.idigit_address = item[3]
                self.settings["idigit_address"] = item[3]  # stick to this unit from now on
                save_settings(self.settings)
        elif item[1] == "reading":
            rd: idigit.ProbeReading = item[2]
            p = self.pmap.get(f"id{rd.probe + 1}")
            if p is None:
                return
            if rd.battery is not None:
                self.idigit_battery = rd.battery
            p.add(dt.datetime.fromtimestamp(rd.time), rd.temp_c)
            self._log_row(dt.datetime.fromtimestamp(rd.time))
            self._update_cal_win()

    def _update_cal_win(self) -> None:
        if self.cal_win is not None and self.cal_win.winfo_exists():
            self.cal_win.update_live()

    def _log_row(self, t: dt.datetime) -> None:
        """One CSV row whenever any shown value changes. Always degC; iDigit columns calibrated."""
        r = self.last
        id1, id2 = self.current_temp(self.pmap["id1"]), self.current_temp(self.pmap["id2"])
        gain, offset = self.cal_of(self.rub)
        key = (r.current if r else None, r.battery if r else None, gain, offset,
               id1, id2, self.idigit_battery)
        if key == self.last_logged:
            return
        self.last_logged = key
        self.log.writerow([t.isoformat(timespec="seconds"), self.current_temp(), r.current if r else None,
                           gain, offset, self._pcal(self.rub, self.rub.sess_min),
                           self._pcal(self.rub, self.rub.sess_max),
                           r.maximum if r else None, r.minimum if r else None, r.battery if r else None,
                           r.rssi if r else None, r.raw.hex() if r else None, id1, id2, self.idigit_battery])
        self.log_fh.flush()

    def _reset_session(self) -> None:
        for p in self.probes:
            p.reset_session()
        self._refresh()

    # ================================================================ calibration
    def set_calibration(self, p: Probe, gain: float, offset: float, points: list | None = None) -> None:
        """Calibration of one probe, in degC: corrected = gain * probe + offset."""
        gain, offset = round(gain, 5), round(offset, 2)
        if gain == 1.0 and offset == 0.0:
            self.cals.pop(p.key, None)
        else:
            c = {"gain": gain, "offset_c": offset}
            old_points = self.cal_points(p)
            if points is not None:
                c["points"] = points
            elif gain != 1.0 and old_points and gain == self.cal_of(p)[0]:
                c["points"] = old_points  # offset tweak on top of a two-point fit
            self.cals[p.key] = c
        self._save_calibration()

    def _save_calibration(self) -> None:
        self.settings["calibration"] = self.cals
        for k in ("gain", "offset_c", "cal_points"):  # the single-probe format from before
            self.settings.pop(k, None)
        save_settings(self.settings)
        self._update_cal_label()
        self._update_cal_win()
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.update_calibration()
        self._refresh()

    def replace_calibration(self, cals: dict[str, dict]) -> None:
        """Import: every probe named in cals gets that calibration."""
        for key, c in cals.items():
            if (c["gain"], c["offset_c"]) == (1.0, 0.0):
                self.cals.pop(key, None)
            else:
                self.cals[key] = c
        self._save_calibration()

    def set_offset(self, p: Probe, offset: float) -> None:
        """Change only the offset, keeping any two-point gain."""
        self.set_calibration(p, self.cal_of(p)[0], offset)

    def cal_description(self, p: Probe) -> str:
        gain, offset = self.cal_of(p)
        if gain == 1.0 and offset == 0:
            return "not calibrated"
        if gain == 1.0:
            return f"offset {self.disp_delta(offset):+.1f}{self.U}"
        return f"2-point (×{gain:.4f} {offset:+.2f}°C)"

    def _update_cal_label(self) -> None:
        self.cal_lbl.config(text=f"{self.sel.name}: {self.cal_description(self.sel)}")

    def open_calibration(self, p: Probe) -> None:
        if self.cal_win is not None and self.cal_win.winfo_exists():
            if self.cal_win.probe is p:
                self.cal_win.lift()
                return
            self.cal_win.close()
        self.cal_win = CalibrationDialog(self, p)

    def open_settings(self) -> None:
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            return
        self.settings_win = SettingsDialog(self)

    # ================================================================ target
    TARGET_TYPING_DELAY_MS = 1500

    def _target(self) -> float | None:
        """The selected probe's target. Typed digits only take effect after a pause, Enter, or leaving the box."""
        return self.sel.target

    def _select_probe(self, key: str) -> None:
        if key == self.sel.key:
            return
        self._apply_target()  # a half-typed target belongs to the probe it was typed for
        self.sel = self.pmap[key]
        self.settings["selected_probe"] = key
        save_settings(self.settings)
        self.target_var.set(self.target_text(self.sel.target))
        self._update_cal_label()
        self._refresh()

    def _typed_target(self) -> float | None:
        """The typed target in degC (typed in the display unit)."""
        try:
            return self.from_disp(float(self.target_var.get().replace(",", ".")))
        except ValueError:
            return None

    def _set_target_text(self, text: str) -> None:
        """For buttons and presets: change the box and apply at once."""
        self.target_var.set(text)
        self._apply_target()

    def _nudge_target(self, delta: int) -> None:
        t = self.disp(self._typed_target())  # steps of one degree in the display unit
        if t is None:
            cur = self.disp(self.current_temp(self.sel))
            t = self.disp(60) if cur is None else cur
        self._set_target_text(f"{round(t) + delta:g}")

    def _show_presets(self) -> None:
        b = self.presets_btn
        self.presets_menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def _on_target_typed(self) -> None:
        """Typing in the box: wait until the user pauses, so "9" on the way to "91" doesn't set off the alarm."""
        if self._target_job is not None:
            self.after_cancel(self._target_job)
        self._target_job = self.after(self.TARGET_TYPING_DELAY_MS, self._apply_target)

    def _apply_target(self, _event=None) -> None:
        if self._target_job is not None:
            self.after_cancel(self._target_job)
            self._target_job = None
        new = self._typed_target()
        p = self.sel
        if new == p.target or (new is not None and p.target is not None and abs(new - p.target) < 1e-6)                 or self.target_text(new) == self.target_text(p.target):
            return
        p.target = new
        p.alarm_silenced = False
        self.settings["targets"] = {q.key: q.target for q in self.probes if q.target is not None}
        self.settings.pop("target_c", None)
        save_settings(self.settings)
        self._refresh()

    def _silence(self) -> None:
        """Silence every probe that is ringing now."""
        for p in self.probes:
            if p.alarm_active:
                p.alarm_silenced = True
        self._refresh()

    # ================================================================ alarm sound
    def _sound_path(self) -> pathlib.Path:
        return SOUND_DIR / f"{self.sound_var.get()}.wav"

    def _play(self, loop: bool) -> bool:
        """Play the chosen sound asynchronously (looping for the alarm). False if it can't."""
        path = self._sound_path()
        if winsound is None or not path.exists():
            return False
        flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        if loop:
            flags |= winsound.SND_LOOP
        try:
            winsound.PlaySound(str(path), flags)
            return True
        except RuntimeError:
            return False

    @staticmethod
    def _stop_sound() -> None:
        if winsound is not None:
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError:
                pass

    def _update_alarm_sound(self) -> None:
        """Start the looping sound when the alarm goes off, stop it when silenced/cleared."""
        if self.alarm_active and not self.alarm_sound_on:
            self.alarm_sound_on = self._play(loop=True)
        elif not self.alarm_active and self.alarm_sound_on:
            self._stop_sound()
            self.alarm_sound_on = False

    def _update_sound_label(self) -> None:
        self.sound_btn.config(text=f"{dict(ALARM_SOUNDS)[self.sound_var.get()]}  ▾")

    def _show_sounds(self) -> None:
        b = self.sound_btn
        self.sounds_menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def _on_sound_change(self) -> None:
        self.settings["alarm_sound"] = self.sound_var.get()
        save_settings(self.settings)
        self._update_sound_label()
        if self.alarm_sound_on:
            self.alarm_sound_on = self._play(loop=True)  # switch the ringing alarm to the new sound
        else:
            self._play(loop=False)  # preview

    def _test_sound(self) -> None:
        if not self.alarm_sound_on:
            self._play(loop=False)

    def _on_range(self, value: str) -> None:
        self.settings["graph_range"] = value
        save_settings(self.settings)
        self._draw_graph()

    def _open_logs(self) -> None:
        try:
            os.startfile(LOG_DIR)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass

    # ================================================================ tray / window
    def _on_tray(self, action: str) -> None:
        if action == "show":
            self.deiconify()
            self.lift()
            self.focus_force()
        elif action == "silence":
            self._silence()
        elif action == "toggle":
            self.toggle_monitoring()
        elif action == "exit":
            self.quit_app()

    def _on_close_button(self) -> None:
        if not self.tray.available:
            return self.quit_app()
        self.withdraw()
        if not self.settings.get("tray_hint_shown"):
            self.tray.notify("Still running",
                             "BBQ Thermometer keeps monitoring in the notification area. "
                             "Right-click the icon and choose Exit to quit.")
            self.settings["tray_hint_shown"] = True
            save_settings(self.settings)

    def _promote_tray_icon(self) -> None:
        """Once, switch the tray icon to "always show" (Windows hides new icons under ^).

        Only for the packaged exe (as a script the entry would be python.exe). Done once,
        so if you later hide the icon in Windows settings, that choice is kept.
        """
        if not (self.tray.available and getattr(sys, "frozen", False)):
            return
        if self.settings.get("tray_promoted") == sys.executable:  # already done for this exe location
            return
        result = promote_in_taskbar(sys.executable)
        if result is None and self._promote_tries < 10:  # Windows hasn't recorded the icon yet
            self._promote_tries += 1
            self.after(3000, self._promote_tray_icon)
            return
        if result is not None:
            self.settings["tray_promoted"] = sys.executable
            save_settings(self.settings)

    def toggle_monitoring(self) -> None:
        """Stop listening to the thermometer, or start again. While running, the worker
        reconnects by itself whenever the signal is lost."""
        self.monitoring = not self.monitoring
        self.worker.set_enabled(self.monitoring and self.enabled["rubicson"])
        self.idigit_worker.set_enabled(self.monitoring and self.idigit_enabled)
        self.bt_error = None
        if self.monitoring:
            self.last = None  # show "searching" until the first fresh reading
            for p in self.probes:
                p.forget_live()
            self.idigit_status = "searching" if self.idigit_enabled else "off"
            self.run_btn.config(text="Stop")
            self.run_btn.set_kind("secondary")
        else:
            for p in self.probes:
                p.alarm_silenced = False
            self.run_btn.config(text="Start")
            self.run_btn.set_kind("primary")
        self.tray.set_monitoring(self.monitoring)
        self._refresh()

    def quit_app(self) -> None:
        self._stop_sound()
        self.worker.stop()
        self.idigit_worker.stop()
        self.tray.stop()
        self.log_fh.close()
        self.destroy()

    # ================================================================ state + render
    def _state(self, p: Probe | None = None) -> str:
        p = p or self.sel
        if not self.device_on(p):
            return "off"
        if not self.monitoring:
            return "stopped"
        if p.last_time is None:
            return "searching"
        if (dt.datetime.now() - p.last_time).total_seconds() > STALE_AFTER_S:
            return "stale"
        if p.value is None:
            return "noprobe"
        return "live"

    def _update_alarms(self) -> None:
        for p in self.probes:
            cur = self.current_temp(p)
            reached = (self.monitoring and p.target is not None and cur is not None and cur >= p.target
                       and self._state(p) == "live")
            if reached and not p.was_reached:
                self.tray.notify(f"{p.name}: target reached",
                                 f"{p.name} is at {self.fmt(cur)} (target {self.target_text(p.target)}{self.U}).")
            p.was_reached = reached
            if not reached:
                p.alarm_silenced = False
            p.alarm_active = reached and not p.alarm_silenced
        self.alarm_active = any(p.alarm_active for p in self.probes)
        self._update_alarm_sound()

    def _update_cards(self) -> None:
        for p in self.visible_probes():
            w = self.cards[p.key]
            state, cur = self._state(p), self.current_temp(p)
            selected = p is self.sel
            w["card"].config(highlightbackground=p.color if selected else T.BORDER,
                             highlightthickness=2 if selected else 1)
            if state == "live" and cur is not None:
                w["temp"].config(text=self.fmt(cur),
                                 fg=T.ALARM if (p.alarm_active and self.flash_on) else T.FG)
            else:
                w["temp"].config(text="—", fg=T.FAINT)
            if p.alarm_active:
                badge, bcol = "ALARM", T.ALARM
            elif p.was_reached:
                badge, bcol = "DONE", T.GOOD
            else:
                badge, bcol = "", T.MUTED
            w["badge"].config(text=badge, fg=bcol)
            if state == "stopped":
                sub = "stopped"
            elif p.key != "rub" and self.idigit_status != "connected" and state != "live":
                sub = {"searching": "looking for the iDigit…", "connecting": "connecting…",
                       "lost": "connection lost, retrying…"}.get(self.idigit_status, "connecting…")
            elif state == "searching":
                sub = "searching…"
            elif state == "stale":
                sub = "no signal, reconnecting…"
            elif state == "noprobe":
                sub = "no probe plugged in"
            elif p.target is None:
                sub = "no target"
            else:
                eta = self.eta_minutes(p)
                sub = f"→ {self.target_text(p.target)}{self.U}" + (f"  ·  {fmt_minutes(eta)}" if eta is not None and not p.was_reached else "")
            w["sub"].config(text=sub)

    def _refresh(self) -> None:
        self._update_alarms()
        self._update_cards()
        p = self.sel
        cur, target = self.current_temp(p), p.target
        reached = p.was_reached
        self.target_title.config(text=f"TARGET · {p.name.upper()}")

        # tiles
        since = f"since {p.sess_start:%H:%M}"
        s_max, s_min = self._pcal(p, p.sess_max), self._pcal(p, p.sess_min)
        self.tiles["max"][0].config(text=self.fmt(s_max))
        self.tiles["max"][1].config(text=since)
        self.tiles["min"][0].config(text=self.fmt(s_min))
        self.tiles["min"][1].config(text=since)
        # The Rubicson's own max/min since power-on. Highlighted when it is beyond the
        # session value, i.e. something happened before the app started (or before a reset).
        r = self.last
        if p.key == "rub":
            dev_max = self._pcal(p, r.maximum) if r is not None else None
            dev_min = self._pcal(p, r.minimum) if r is not None else None
            for key, v, beyond in (("max", dev_max, dev_max is not None and s_max is not None and dev_max > s_max + 0.2),
                                   ("min", dev_min, dev_min is not None and s_min is not None and dev_min < s_min - 0.2)):
                self.device_tiles[key].config(text=f"Since power-on: {self.fmt(v)}",
                                              fg=T.ACCENT if beyond else T.MUTED)
        else:
            for key in ("max", "min"):
                self.device_tiles[key].config(text="", fg=T.MUTED)
        rate = self.rate_per_min()
        self.tiles["rate"][0].config(text="—" if rate is None else f"{self.disp_delta(rate):+.1f}°/min")
        self.tiles["rate"][1].config(text="last 3 minutes" if rate is not None else "collecting data…")
        eta = self.eta_minutes()
        if reached:
            self.tiles["eta"][0].config(text="Reached", fg=T.GOOD)
            self.tiles["eta"][1].config(text=f"target {self.target_text(target)}{self.U}")
        elif eta is not None:
            self.tiles["eta"][0].config(text=fmt_minutes(eta), fg=T.FG)
            self.tiles["eta"][1].config(text=f"around {dt.datetime.now() + dt.timedelta(minutes=eta):%H:%M}")
        else:
            self.tiles["eta"][0].config(text="—", fg=T.FG)
            self.tiles["eta"][1].config(text="set a target" if target is None else "not heating up yet")

        # alarm area
        if self.alarm_active:
            ringing = [q.name for q in self.probes if q.alarm_active]
            self.silence_btn.config(text=f"Silence alarm ({', '.join(ringing)})")
            self.alarm_hint.pack_forget()
            self.silence_btn.pack(fill="x")
        else:
            self.silence_btn.pack_forget()
            self.alarm_hint.pack(anchor="w")
            if target is None:
                self.alarm_hint.config(text=f"Set a target to get an alarm when {p.name} reaches it.")
            elif reached:
                self.alarm_hint.config(text="Target reached. Alarm silenced.")
            else:
                self.alarm_hint.config(text=f"Alarm sounds when {p.name} reaches {self.target_text(target)}{self.U}.")

        live = [f"{self.disp(self.current_temp(q)):.0f}°" for q in self.probes
                if self._state(q) == "live" and self.current_temp(q) is not None]
        self.title(f"{' · '.join(live)} · BBQ Thermometer" if live else "BBQ Thermometer")
        self._draw_header()
        self._draw_ring()
        self._draw_graph()
        self._update_tray()

    def _tick(self) -> None:
        """Twice a second: redraw (new readings, staleness, alarm flash/beep, moving graph).

        Readings only update the data; redrawing for each one, several a second, was too much.
        """
        self.flash_on = not self.flash_on
        if self.alarm_active and self.flash_on and not self.alarm_sound_on:
            self.bell()  # fallback when the sound file can't be played
        self._refresh()
        self.after(500, self._tick)

    # ---- header: status pill, battery, signal
    def _draw_header(self) -> None:
        p = self.sel
        state = self._state()
        r = self.last
        is_rub = p.key == "rub"
        if state == "stopped":
            text, color = "Stopped", T.MUTED
        elif state == "off":
            text, color = "No thermometer turned on", T.MUTED
        elif is_rub and self.bt_error and state in ("searching", "stale"):
            text, color = "Bluetooth problem: retrying", T.ALARM
        elif not is_rub and state != "live" and self.idigit_status in ("searching", "connecting", "lost"):
            text, color = {"searching": "Looking for the iDigit…", "connecting": "Connecting to the iDigit…",
                           "lost": "iDigit lost · reconnecting"}[self.idigit_status], T.WARN
        elif state == "searching":
            text, color = "Searching…", T.WARN
        elif state == "stale":
            age = (dt.datetime.now() - p.last_time).total_seconds()
            text, color = f"No signal for {fmt_age(age)} · reconnecting", T.ALARM
        elif state == "noprobe":
            text, color = "No probe plugged in", T.WARN
        elif p.alarm_active or p.was_reached:
            text, color = "Target reached", T.GOOD
        else:
            text, color = "Live", T.GOOD
        devices = []
        if r is not None and self.enabled["rubicson"]:
            devices.append(f"Rubicson {r.address}")
        if self.idigit_address and self.idigit_enabled:
            devices.append(f"iDigit {self.idigit_address}" +
                           ("" if self.idigit_status == "connected" else f" ({self.idigit_status})"))
        self.device_lbl.config(text=" · ".join(devices) if devices else "Searching for thermometers…"
                               if self.visible_probes() else "No thermometer turned on: see Settings")
        battery = (r.battery if r is not None else None) if is_rub else self.idigit_battery

        c = self.pill_cv
        c.delete("all")
        f = tkfont.Font(font=F.body_sb)
        w, h = c.winfo_reqwidth(), c.winfo_reqheight()
        tw = f.measure(text) + px(34)
        x0 = w - tw
        T.rounded_rect(c, x0, 1, w - 1, h - 1, px(12), fill=T.CARD_HI, outline="")
        dot = px(4)
        c.create_oval(x0 + px(12) - dot, h / 2 - dot, x0 + px(12) + dot, h / 2 + dot, fill=color, outline="")
        c.create_text(x0 + px(22), h / 2, text=text, fill=T.FG, font=F.body_sb, anchor="w")

        # battery
        c = self.batt_cv
        c.delete("all")
        h = c.winfo_reqheight()
        bw, bh = px(24), px(12)
        y0 = (h - bh) / 2
        c.create_rectangle(px(2), y0, px(2) + bw, y0 + bh, outline=T.MUTED, width=px(1.4))
        c.create_rectangle(px(2) + bw, y0 + bh * 0.3, px(2) + bw + px(3), y0 + bh * 0.7, fill=T.MUTED, outline="")
        if battery is not None:
            lvl = max(0, min(100, battery))
            col = T.GOOD if lvl > 40 else T.WARN if lvl > 15 else T.ALARM
            c.create_rectangle(px(4), y0 + px(2), px(4) + (bw - px(4)) * lvl / 100, y0 + bh - px(2) + 1,
                               fill=col, outline="")
            c.create_text(px(2) + bw + px(8), h / 2, text=f"{lvl}%", fill=T.MUTED, font=F.small, anchor="w")

        # signal bars
        c = self.signal_cv
        c.delete("all")
        h = c.winfo_reqheight()
        bars = 0
        if is_rub and r is not None and state != "stale":
            bars = 4 if r.rssi > -60 else 3 if r.rssi > -70 else 2 if r.rssi > -80 else 1
        elif not is_rub and self.idigit_status == "connected" and state != "stale":
            bars = 4  # connected link; the iDigit gives no signal strength while connected
        for i in range(4):
            x = px(4) + i * px(6)
            bh = px(4) + i * px(3.5)
            c.create_rectangle(x, h / 2 + px(7) - bh, x + px(4), h / 2 + px(7),
                               fill=T.FG if i < bars else T.BORDER, outline="")
        if is_rub and r is not None:
            c.create_text(px(32), h / 2, text=f"{r.rssi}", fill=T.MUTED, font=F.small, anchor="w")

    # ---- hero ring
    def _draw_ring(self) -> None:
        c = self.ring
        c.delete("all")
        s = int(c.cget("width"))
        cx = cy = s / 2
        width = px(14)
        rad = s / 2 - width / 2 - px(4)
        box = (cx - rad, cy - rad, cx + rad, cy + rad)
        c.create_oval(*box, outline=T.GRID, width=width)

        p = self.sel
        state = self._state()
        cur, target = self.current_temp(p), p.target
        live = state == "live" and cur is not None
        c.create_text(cx, cy - px(62), text=p.name.upper(), fill=p.color, font=F.caps)

        frac = None  # progress from 0 degC towards the target
        if live and target is not None:
            frac = 1.0 if cur >= target else 0.0 if target <= 0 else max(0.0, min(1.0, cur / target))
        if frac is not None and frac > 0:
            color = T.ALARM if (p.alarm_active and self.flash_on) else T.GOOD if cur >= target else p.color
            if frac >= 0.999:
                c.create_oval(*box, outline=color, width=width)
            else:
                c.create_arc(*box, start=90, extent=-360 * frac, style="arc", outline=color, width=width)
                for ang in (90, 90 - 360 * frac):  # round caps
                    a = math.radians(ang)
                    x, y = cx + rad * math.cos(a), cy - rad * math.sin(a)
                    c.create_oval(x - width / 2, y - width / 2, x + width / 2, y + width / 2, fill=color,
                                  outline="")

        if live:
            main_txt, main_col = f"{self.disp(cur):.1f}", T.FG
            if p.alarm_active and self.flash_on:
                main_col = T.ALARM
        elif state == "noprobe":
            main_txt, main_col = "No probe", T.MUTED
        else:
            main_txt, main_col = "--.-", T.FAINT
        big = F.hero if live or state not in ("noprobe",) else (F.hero[0], 26)
        c.create_text(cx, cy - px(8), text=main_txt, fill=main_col, font=big)
        if live or state in ("searching", "stale"):
            f = tkfont.Font(font=big)
            half = f.measure(main_txt) / 2
            top = cy - px(8) - f.metrics("linespace") / 2 + f.metrics("ascent") * 0.24
            c.create_text(cx + half + px(4), top, text=self.U, fill=T.MUTED, font=F.hero_unit, anchor="nw")
        sub = ("no target set" if target is None else f"target {self.target_text(target)}{self.U}")
        c.create_text(cx, cy + px(40), text=sub, fill=T.MUTED, font=F.body)

        # status line under the ring
        rate, eta = self.rate_per_min(), self.eta_minutes()
        if state == "stopped":
            txt, col = "Monitoring stopped. Press Start to listen again.", T.MUTED
        elif state == "off":
            txt, col = "No thermometer is turned on. Open Settings to choose one.", T.MUTED
        elif state == "searching":
            txt, col = f"Looking for the {p.name.split()[0]}… (is it switched on?)", T.MUTED
        elif state == "stale":
            txt, col = "Lost contact, trying to reconnect… Move closer or check the batteries.", T.ALARM
        elif state == "noprobe":
            txt, col = (f"Plug probe {p.key[-1]} into the iDigit." if p.key != "rub"
                        else "Plug the probe into the thermometer."), T.WARN
        elif target is not None and cur is not None and cur >= target:
            txt, col = f"Done! {self.disp_delta(cur - target):+.1f}° over target", T.GOOD
        elif target is not None and cur is not None:
            extra = f"  ·  about {fmt_minutes(eta)}" if eta is not None else ""
            txt, col = f"{self.disp_delta(target - cur):.1f}° to go{extra}", T.FG
        elif rate is not None:
            trend = "Heating" if rate > 0.05 else "Cooling" if rate < -0.05 else "Steady"
            txt, col = f"{trend}  ·  {self.disp_delta(rate):+.1f}°/min", T.MUTED
        else:
            txt, col = "Set a target below to track progress", T.MUTED
        self.hero_status.config(text=txt, fg=col)

    # ---- graph
    def _draw_graph(self) -> None:
        c = self.canvas
        c.delete("all")
        self._graph_xy = []
        w, h = c.winfo_width(), c.winfo_height()
        if w < 80 or h < 60:
            return
        pad_l, pad_r, pad_t, pad_b = px(42), px(16), px(12), px(26)
        span = GRAPH_WINDOWS.get(self.range.value)
        now = dt.datetime.now()
        target = self.disp(self._target())

        # one series per probe with data in the window; the selected probe is drawn on top
        series: list[tuple[Probe, list[tuple[dt.datetime, float]]]] = []
        per_px = max(1, w - pad_l - pad_r)
        for p in self.visible_probes():
            hist = p.history if span is None else p.since(span, now)
            if len(hist) > per_px:  # about one point per pixel, before the per-point conversion
                k = math.ceil(len(hist) / per_px)
                hist = hist[::k] + ([hist[-1]] if (len(hist) - 1) % k else [])
            pts = [(t, self.disp(self._pcal(p, v))) for t, v in hist]
            if len(pts) >= 2:
                series.append((p, pts))
        shown = [p.key for p in self.probes if len(series) > 1 and any(s[0] is p for s in series)]
        if shown != getattr(self, "_legend_shown", None):  # re-pack only on change, in fixed order
            self._legend_shown = shown
            for lbl in self.legend_items.values():
                lbl.pack_forget()
            for key in shown:
                self.legend_items[key].pack(side="left", padx=(0, px(8)))
        series.sort(key=lambda s: s[0] is self.sel)  # selected last = on top
        if not series:
            c.create_text(w / 2, h / 2, text="Waiting for data…", fill=T.FAINT, font=F.body)
            return

        t0 = min(pts[0][0] for _, pts in series)
        if span is not None and (now - t0).total_seconds() >= span:
            t0 = now - dt.timedelta(seconds=span)
        total = max(30.0, (now - t0).total_seconds())
        vals = [v for _, pts in series for _, v in pts] + ([target] if target is not None else [])
        lo, hi = min(vals), max(vals)
        margin = max(2.0, (hi - lo) * 0.12)
        lo, hi = lo - margin, hi + margin
        x_end = w - pad_r
        y_end = h - pad_b

        def X(t: dt.datetime) -> float:
            return pad_l + (t - t0).total_seconds() / total * (x_end - pad_l)

        def Y(v: float) -> float:
            return pad_t + (hi - v) / (hi - lo) * (y_end - pad_t)

        # horizontal grid + labels
        step = next((s for s in (1, 2, 5, 10, 20, 25, 50, 100) if (hi - lo) / s <= 5), 200)
        v = math.ceil(lo / step) * step
        while v <= hi:
            y = Y(v)
            c.create_line(pad_l, y, x_end, y, fill=T.GRID, tags="grid")
            c.create_text(pad_l - px(8), y, text=f"{v:g}°", fill=T.FAINT, anchor="e", font=F.small)
            v += step
        # time ticks aligned to the clock
        # (runs of more than a day used to find no step here, and the graph stayed empty)
        tstep = next((s for s in (30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400)
                      if total / s <= 6), 86400 * math.ceil(total / 86400 / 6))
        if tstep >= 3600:  # align to local clock hours, not UTC
            off = -time.localtime(t0.timestamp()).tm_gmtoff
            first = math.ceil((t0.timestamp() - off) / tstep) * tstep + off
        else:
            first = math.ceil(t0.timestamp() / tstep) * tstep
        tt = first
        while tt <= now.timestamp():
            x = X(dt.datetime.fromtimestamp(tt))
            if pad_l + px(10) < x < x_end - px(10):
                c.create_line(x, y_end, x, y_end + px(4), fill=T.BORDER)
                fmt = "%H:%M:%S" if tstep < 60 else "%H:%M" if total < 86400 else "%a %H:%M"
                c.create_text(x, y_end + px(14), text=dt.datetime.fromtimestamp(tt).strftime(fmt),
                              fill=T.FAINT, font=F.small)
            tt += tstep

        # target line (selected probe)
        if target is not None:
            y = Y(target)
            c.create_line(pad_l, y, x_end, y, fill=T.GOOD, dash=(px(6), px(4)), width=px(1.5))
            label = f"target {target:g}°"
            f = tkfont.Font(font=F.small)
            lw = f.measure(label) + px(14)
            T.rounded_rect(c, x_end - lw, y - px(10), x_end, y + px(10), px(8), fill="#12271d", outline="")
            c.create_text(x_end - lw / 2, y, text=label, fill=T.GOOD, font=F.small)

        for p, pts in series:
            # downsample to about one point per pixel
            k = max(1, math.ceil(len(pts) / max(1, (x_end - pad_l))))
            sample = pts[::k]
            if sample[-1] is not pts[-1]:
                sample.append(pts[-1])
            coords: list[float] = []
            xy = []
            for t, val in sample:
                x, y = X(t), Y(val)
                coords.extend((x, y))
                xy.append((x, y, t, val))
            top = p is series[-1][0]
            if top:
                self._graph_xy = xy  # hover follows the selected (top) series
                dim = blend(p.color, T.CARD, 0.16)
                area = c.create_polygon([coords[0], y_end] + coords + [coords[-2], y_end], fill=dim, outline="")
                c.tag_lower(area)  # under every line, so colder probes stay visible
                c.tag_raise(area, "grid")
            c.create_line(*coords, fill=p.color, width=px(2.4 if top else 1.6), capstyle="round",
                          joinstyle="round")
            x, y = coords[-2], coords[-1]
            if top:
                c.create_oval(x - px(8), y - px(8), x + px(8), y + px(8), fill=blend(p.color, T.CARD, 0.25),
                              outline="")
            r = px(4 if top else 3)
            c.create_oval(x - r, y - r, x + r, y + r, fill=p.color, outline=T.CARD, width=px(1.5))

        if self._hover_x is not None:
            self._draw_hover(self._hover_x)

    def _on_graph_motion(self, e) -> None:
        self._hover_x = e.x
        self._draw_hover(e.x)

    def _on_graph_leave(self, _e) -> None:
        self._hover_x = None
        self.canvas.delete("hover")

    def _draw_hover(self, mx: int) -> None:
        c = self.canvas
        c.delete("hover")
        if not self._graph_xy:
            return
        xs = [p[0] for p in self._graph_xy]
        i = min(bisect.bisect_left(xs, mx), len(xs) - 1)
        if i > 0 and abs(xs[i - 1] - mx) < abs(xs[i] - mx):
            i -= 1
        x, y, t, v = self._graph_xy[i]
        h = c.winfo_height()
        c.create_line(x, px(8), x, h - px(26), fill=T.FAINT, dash=(px(2), px(3)), tags="hover")
        c.create_oval(x - px(5), y - px(5), x + px(5), y + px(5), fill=T.FG, outline=self.sel.color, width=px(2),
                      tags="hover")
        txt = f"{self.sel.name}  {v:.1f}{self.U}  ·  {t:%H:%M:%S}"
        f = tkfont.Font(font=F.body_sb)
        tw, th = f.measure(txt) + px(18), px(26)
        bx = x + px(12) if x + px(12) + tw < c.winfo_width() else x - px(12) - tw
        by = max(px(4), y - th - px(10))
        T.rounded_rect(c, bx, by, bx + tw, by + th, px(8), fill=T.CARD_HI, outline="", tags="hover")
        c.create_text(bx + tw / 2, by + th / 2, text=txt, fill=T.FG, font=F.body_sb, tags="hover")

    # ---- tray
    def _update_tray(self) -> None:
        """Icon shows the selected probe (or a ringing one); the tooltip lists every live probe."""
        ringing = [p for p in self.probes if p.alarm_active]
        p = ringing[0] if ringing else self.sel
        state, cur, target = self._state(p), self.current_temp(p), p.target
        if state != "live" or cur is None:
            text, icon_state = "--", "alarm" if self.alarm_active else "idle"
        else:
            text = f"{round(self.disp(cur))}"
            if self.alarm_active or (target is not None and cur >= target):
                icon_state = "alarm"
            elif target is not None and target - cur <= NEAR_TARGET_C:
                icon_state = "near"
            else:
                icon_state = "normal"
        lines = []
        for q in self.probes:
            s, v = self._state(q), self.current_temp(q)
            if s == "live" and v is not None:
                line = f"{q.name} {self.fmt(v)}"
                if q.target is not None:
                    eta = self.eta_minutes(q)
                    line += " DONE" if v >= q.target else f" → {self.target_text(q.target)}" + (f" ~{fmt_minutes(eta)}" if eta else "")
                lines.append(line)
        if not lines:
            vis = self.visible_probes()
            lines.append("BBQ Thermometer: " + ("no thermometer turned on" if not vis else
                         {"stopped": "stopped", "stale": "no signal"}.get(self._state(vis[0]), "searching…")))
        self.tray.update(text, icon_state, "\n".join(lines))


if __name__ == "__main__":
    import single_instance

    running: list[Monitor] = []
    if not single_instance.claim(lambda: running and running[0].q.put(("tray", "show"))):
        sys.exit(0)  # the copy already running shows its window instead
    running.append(Monitor())
    running[0].mainloop()
