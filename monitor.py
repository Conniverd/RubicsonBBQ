"""
Desktop monitor for the Rubicson Smart BBQ Thermometer.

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

import rubicson
import theme as T
from appconfig import APP_DIR, LOG_DIR, SETTINGS_PATH, load_settings, save_settings  # noqa: F401
from calibration import STABLE_TOLERANCE_C, STABLE_WINDOW_S, CalibrationDialog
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

PRESETS = [
    ("Beef, rare", 52), ("Beef, medium rare", 57), ("Beef, medium", 63), ("Beef, well done", 71),
    ("Pork", 63), ("Pulled pork", 93), ("Brisket", 95),
    ("Chicken / turkey", 74), ("Fish", 60),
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


def fmt_temp(v: float | None, unit: bool = True) -> str:
    if v is None:
        return "—"
    return f"{v:.1f}°C" if unit else f"{v:.1f}°"


def fmt_age(s: float) -> str:
    s = max(0, round(s))
    return f"{s}s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60:02d} min"


def fmt_minutes(m: float) -> str:
    m = max(0, round(m))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


class Monitor(tk.Tk):
    def __init__(self) -> None:
        T.enable_dpi_awareness()
        super().__init__()
        T.init(self)
        self.title("BBQ Thermometer")
        self.geometry(f"{px(1040)}x{px(680)}")
        self.minsize(px(900), px(600))
        self.configure(bg=T.BG)
        self.icon_path = str(RESOURCE_DIR / "icon.ico")
        try:
            self.iconbitmap(self.icon_path)
        except Exception:  # noqa: BLE001
            pass

        self.q: queue.Queue = queue.Queue()
        self.settings = load_settings()
        self.offset: float = float(self.settings.get("offset_c", 0.0))
        self.gain: float = float(self.settings.get("gain", 1.0))
        # history and session min/max hold *uncalibrated* values; calibration is
        # applied when displaying, so changing calibration updates everything.
        self.history: list[tuple[dt.datetime, float]] = []
        self.sess_min: float | None = None
        self.sess_max: float | None = None
        self.sess_start = dt.datetime.now()
        self.cal_win: CalibrationDialog | None = None
        self.last: rubicson.Reading | None = None
        self.last_logged: tuple | None = None
        self.alarm_active = False
        self.alarm_sound_on = False   # the looping alarm sound is playing
        self.alarm_silenced = False
        self.was_reached = False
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
                           "session_max_c", "device_max_c", "device_min_c", "battery", "rssi", "raw_hex"])

        self._build_ui()
        T.dark_titlebar(self)
        self.tray = Tray(on_show=lambda: self.q.put(("tray", "show")),
                         on_silence=lambda: self.q.put(("tray", "silence")),
                         on_toggle=lambda: self.q.put(("tray", "toggle")),
                         on_exit=lambda: self.q.put(("tray", "exit")))
        self.worker = BleWorker(self.q)
        self.worker.start()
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
        self.ring = tk.Canvas(hero.body, width=px(300), height=px(300), bg=T.CARD, highlightthickness=0)
        self.ring.pack()
        self.hero_status = tk.Label(hero.body, text="Looking for the thermometer…", bg=T.CARD, fg=T.MUTED,
                                    font=F.body_sb)
        self.hero_status.pack(pady=(px(10), 0))

        # target
        tgt = T.Card(left, pad=16)
        tgt.pack(fill="both", expand=True, pady=(px(16), 0))
        top = tk.Frame(tgt.body, bg=T.CARD)
        top.pack(fill="x")
        T.caps_label(top, "Target").pack(side="left")
        self.presets_btn = T.FlatButton(top, "Presets  ▾", self._show_presets, kind="ghost", small=True)
        self.presets_btn.pack(side="right")

        row = tk.Frame(tgt.body, bg=T.CARD)
        row.pack(fill="x", pady=(px(10), 0))
        T.FlatButton(row, "−", lambda: self._nudge_target(-1)).pack(side="left")
        saved_target = self.settings.get("target_c")
        self.target_c: float | None = None if saved_target is None else float(saved_target)
        self._target_job: str | None = None
        self.target_var = tk.StringVar(value="" if saved_target is None else f"{saved_target:g}")
        te = T.entry(row, self.target_var, width=5, font=F.input, justify="center")
        te.pack(side="left", padx=px(6))
        te.bind("<KeyRelease>", lambda _e: self._on_target_typed())
        te.bind("<Return>", self._apply_target)
        te.bind("<KP_Enter>", self._apply_target)
        te.bind("<FocusOut>", self._apply_target)
        T.FlatButton(row, "+", lambda: self._nudge_target(1)).pack(side="left")
        tk.Label(row, text="°C", bg=T.CARD, fg=T.MUTED, font=F.body).pack(side="left", padx=(px(8), 0))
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
        for name, temp in PRESETS:
            self.presets_menu.add_command(label=f"{name}   {temp}°C",
                                          command=lambda t=temp: self._set_target_text(str(t)))

        # stat tiles
        tiles = tk.Frame(right, bg=T.BG)
        tiles.pack(fill="x")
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

        # ---- footer
        foot = tk.Frame(root, bg=T.BG)
        foot.pack(fill="x", pady=(px(12), 0))
        tk.Label(foot, text="Calibration:", bg=T.BG, fg=T.FAINT, font=F.small).pack(side="left")
        self.cal_lbl = tk.Label(foot, text="", bg=T.BG, fg=T.MUTED, font=F.small)
        self.cal_lbl.pack(side="left", padx=(px(4), px(6)))
        T.FlatButton(foot, "Calibrate…", self._open_calibration, kind="ghost", small=True).pack(side="left")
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
                elif not self.monitoring:
                    pass  # a straggler from the scan that was just stopped
                else:
                    self.bt_error = None
                    self._on_reading(item)
        except queue.Empty:
            pass
        self.after(200, self._poll)

    def _cal(self, v: float | None) -> float | None:
        """Apply calibration (corrected = gain * probe + offset) to an uncalibrated temperature."""
        return None if v is None else round(self.gain * v + self.offset, 1) + 0.0  # +0.0 avoids "-0.0"

    def stability(self) -> tuple[bool, float | None]:
        """(stable?, spread in degC) of the uncalibrated probe over the last STABLE_WINDOW_S seconds."""
        if not self.history or self.last is None or not self.last.probe_connected:
            return False, None
        now = dt.datetime.now()
        recent = [v for t, v in self.history if (now - t).total_seconds() <= STABLE_WINDOW_S]
        span = (now - self.history[0][0]).total_seconds()
        if len(recent) < 2 or span < STABLE_WINDOW_S:
            return False, None
        spread = max(recent) - min(recent)
        return spread <= STABLE_TOLERANCE_C, spread

    def current_temp(self) -> float | None:
        """Calibrated current probe temperature, or None."""
        if self.last is None or not self.last.probe_connected:
            return None
        return self._cal(self.last.current)

    def rate_per_min(self) -> float | None:
        """Calibrated rate of change in degC/min (least squares over RATE_WINDOW_S)."""
        if not self.history:
            return None
        now = dt.datetime.now()
        pts = [(t, v) for t, v in self.history if (now - t).total_seconds() <= RATE_WINDOW_S]
        if len(pts) < 5 or (pts[-1][0] - pts[0][0]).total_seconds() < 60:
            return None
        xs = [(t - pts[0][0]).total_seconds() / 60 for t, _ in pts]
        ys = [self.gain * v for _, v in pts]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        den = sum((x - mx) ** 2 for x in xs)
        return None if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den

    def eta_minutes(self) -> float | None:
        cur, target, rate = self.current_temp(), self._target(), self.rate_per_min()
        if cur is None or target is None or rate is None or cur >= target or rate < 0.05:
            return None
        m = (target - cur) / rate
        return m if m < 24 * 60 else None

    def _on_reading(self, r: rubicson.Reading) -> None:
        self.last = r
        if r.current is not None and r.probe_connected:
            if not self.history or (r.time - self.history[-1][0]).total_seconds() >= 1:
                self.history.append((r.time, r.current))
            self.sess_min = r.current if self.sess_min is None else min(self.sess_min, r.current)
            self.sess_max = r.current if self.sess_max is None else max(self.sess_max, r.current)
        key = (r.current, r.battery, self.gain, self.offset)
        if key != self.last_logged:
            self.last_logged = key
            self.log.writerow([r.time.isoformat(timespec="seconds"), self.current_temp(), r.current,
                               self.gain, self.offset, self._cal(self.sess_min), self._cal(self.sess_max),
                               r.maximum, r.minimum, r.battery, r.rssi, r.raw.hex()])
            self.log_fh.flush()
        if self.cal_win is not None:
            self.cal_win.update_live()
        self._refresh()

    def _reset_session(self) -> None:
        self.sess_min = self.sess_max = None
        if self.last and self.last.probe_connected and self.last.current is not None:
            self.sess_min = self.sess_max = self.last.current
        self.sess_start = dt.datetime.now()
        self._refresh()

    # ================================================================ calibration
    def set_calibration(self, gain: float, offset: float, points: list | None = None) -> None:
        self.gain = round(gain, 5)
        self.offset = round(offset, 2)
        self.settings["gain"] = self.gain
        self.settings["offset_c"] = self.offset
        if points is not None:
            self.settings["cal_points"] = points
        elif self.gain == 1.0:
            self.settings.pop("cal_points", None)
        save_settings(self.settings)
        self._update_cal_label()
        self._refresh()

    def set_offset(self, offset: float) -> None:
        """Change only the offset, keeping any two-point gain."""
        self.set_calibration(self.gain, offset)

    def cal_description(self) -> str:
        if self.gain == 1.0 and self.offset == 0:
            return "off"
        if self.gain == 1.0:
            return f"{self.offset:+.1f}°C"
        return f"2-point (×{self.gain:.4f} {self.offset:+.2f})"

    def _update_cal_label(self) -> None:
        self.cal_lbl.config(text=self.cal_description())

    def _open_calibration(self) -> None:
        if self.cal_win is not None and self.cal_win.winfo_exists():
            self.cal_win.lift()
            return
        self.cal_win = CalibrationDialog(self)

    # ================================================================ target
    TARGET_TYPING_DELAY_MS = 1500

    def _target(self) -> float | None:
        """The target in effect. Typed digits only take effect after a pause, Enter, or leaving the box."""
        return self.target_c

    def _typed_target(self) -> float | None:
        try:
            return float(self.target_var.get().replace(",", "."))
        except ValueError:
            return None

    def _set_target_text(self, text: str) -> None:
        """For buttons and presets: change the box and apply at once."""
        self.target_var.set(text)
        self._apply_target()

    def _nudge_target(self, delta: int) -> None:
        t = self._typed_target()
        if t is None:
            cur = self.current_temp()
            t = 60 if cur is None else round(cur)
        self._set_target_text(f"{t + delta:g}")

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
        if new == self.target_c:
            return
        self.target_c = new
        self.alarm_silenced = False
        self.settings["target_c"] = new
        save_settings(self.settings)
        self._refresh()

    def _silence(self) -> None:
        self.alarm_silenced = True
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
        self.worker.set_enabled(self.monitoring)
        self.bt_error = None
        if self.monitoring:
            self.last = None  # show "searching" until the first fresh reading
            self.run_btn.config(text="Stop")
            self.run_btn.set_kind("secondary")
        else:
            self.alarm_silenced = False
            self.run_btn.config(text="Start")
            self.run_btn.set_kind("primary")
        self.tray.set_monitoring(self.monitoring)
        self._refresh()

    def quit_app(self) -> None:
        self._stop_sound()
        self.worker.stop()
        self.tray.stop()
        self.log_fh.close()
        self.destroy()

    # ================================================================ state + render
    def _state(self) -> str:
        if not self.monitoring:
            return "stopped"
        if self.last is None:
            return "searching"
        if (dt.datetime.now() - self.last.time).total_seconds() > STALE_AFTER_S:
            return "stale"
        if not self.last.probe_connected:
            return "noprobe"
        return "live"

    def _refresh(self) -> None:
        cur, target = self.current_temp(), self._target()
        reached = self.monitoring and target is not None and cur is not None and cur >= target
        if reached and not self.was_reached:
            self.tray.notify("Target reached", f"The probe is at {cur:.1f}°C (target {target:g}°C).")
        self.was_reached = reached
        if not reached:
            self.alarm_silenced = False
        self.alarm_active = reached and not self.alarm_silenced
        self._update_alarm_sound()

        # tiles
        since = f"since {self.sess_start:%H:%M}"
        self.tiles["max"][0].config(text=fmt_temp(self._cal(self.sess_max)))
        self.tiles["max"][1].config(text=since)
        self.tiles["min"][0].config(text=fmt_temp(self._cal(self.sess_min)))
        self.tiles["min"][1].config(text=since)
        # The thermometer's own max/min since power-on. Highlighted when it is beyond the
        # session value, i.e. something happened before the app started (or before a reset).
        r = self.last
        dev_max = self._cal(r.maximum) if r is not None else None
        dev_min = self._cal(r.minimum) if r is not None else None
        s_max, s_min = self._cal(self.sess_max), self._cal(self.sess_min)
        for key, v, beyond in (("max", dev_max, dev_max is not None and s_max is not None and dev_max > s_max + 0.2),
                               ("min", dev_min, dev_min is not None and s_min is not None and dev_min < s_min - 0.2)):
            self.device_tiles[key].config(text=f"Since power-on: {fmt_temp(v)}",
                                          fg=T.ACCENT if beyond else T.MUTED)
        rate = self.rate_per_min()
        self.tiles["rate"][0].config(text="—" if rate is None else f"{rate:+.1f}°/min")
        self.tiles["rate"][1].config(text="last 3 minutes" if rate is not None else "collecting data…")
        eta = self.eta_minutes()
        if reached:
            self.tiles["eta"][0].config(text="Reached", fg=T.GOOD)
            self.tiles["eta"][1].config(text=f"target {target:g}°C")
        elif eta is not None:
            self.tiles["eta"][0].config(text=fmt_minutes(eta), fg=T.FG)
            self.tiles["eta"][1].config(text=f"around {dt.datetime.now() + dt.timedelta(minutes=eta):%H:%M}")
        else:
            self.tiles["eta"][0].config(text="—", fg=T.FG)
            self.tiles["eta"][1].config(text="set a target" if target is None else "not heating up yet")

        # alarm area
        if self.alarm_active:
            self.alarm_hint.pack_forget()
            self.silence_btn.pack(fill="x")
        else:
            self.silence_btn.pack_forget()
            self.alarm_hint.pack(anchor="w")
            if target is None:
                self.alarm_hint.config(text="Set a target to get an alarm when the food is done.")
            elif reached:
                self.alarm_hint.config(text="Target reached. Alarm silenced.")
            else:
                self.alarm_hint.config(text=f"Alarm sounds when the probe reaches {target:g}°C.")

        self.title(f"{cur:.1f}°C · BBQ Thermometer" if cur is not None and self._state() == "live"
                   else "BBQ Thermometer")
        self._draw_header()
        self._draw_ring()
        self._draw_graph()
        self._update_tray()

    def _tick(self) -> None:
        """Twice a second: staleness, alarm flash/beep, moving graph."""
        self.flash_on = not self.flash_on
        if self.alarm_active and self.flash_on and not self.alarm_sound_on:
            self.bell()  # fallback when the sound file can't be played
        self._refresh()
        self.after(500, self._tick)

    # ---- header: status pill, battery, signal
    def _draw_header(self) -> None:
        state = self._state()
        r = self.last
        if state == "stopped":
            text, color = "Stopped", T.MUTED
        elif self.bt_error and state in ("searching", "stale"):
            text, color = "Bluetooth problem: retrying", T.ALARM
        elif state == "searching":
            text, color = "Searching…", T.WARN
        elif state == "stale":
            age = (dt.datetime.now() - r.time).total_seconds()
            text, color = f"No signal for {fmt_age(age)} · reconnecting", T.ALARM
        elif state == "noprobe":
            text, color = "No probe plugged in", T.WARN
        elif self.alarm_active or self.was_reached:
            text, color = "Target reached", T.GOOD
        else:
            text, color = "Live", T.GOOD
        if r is not None:
            self.device_lbl.config(text=f"Rubicson Smart BBQ · {r.address}")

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
        if r is not None:
            lvl = max(0, min(100, r.battery))
            col = T.GOOD if lvl > 40 else T.WARN if lvl > 15 else T.ALARM
            c.create_rectangle(px(4), y0 + px(2), px(4) + (bw - px(4)) * lvl / 100, y0 + bh - px(2) + 1,
                               fill=col, outline="")
            c.create_text(px(2) + bw + px(8), h / 2, text=f"{lvl}%", fill=T.MUTED, font=F.small, anchor="w")

        # signal bars
        c = self.signal_cv
        c.delete("all")
        h = c.winfo_reqheight()
        bars = 0
        if r is not None and state != "stale":
            bars = 4 if r.rssi > -60 else 3 if r.rssi > -70 else 2 if r.rssi > -80 else 1
        for i in range(4):
            x = px(4) + i * px(6)
            bh = px(4) + i * px(3.5)
            c.create_rectangle(x, h / 2 + px(7) - bh, x + px(4), h / 2 + px(7),
                               fill=T.FG if i < bars else T.BORDER, outline="")
        if r is not None:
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

        state = self._state()
        cur, target = self.current_temp(), self._target()
        live = state == "live" and cur is not None

        frac = None  # progress from 0 degC towards the target
        if live and target is not None:
            frac = 1.0 if cur >= target else 0.0 if target <= 0 else max(0.0, min(1.0, cur / target))
        if frac is not None and frac > 0:
            color = T.ALARM if (self.alarm_active and self.flash_on) else T.GOOD if cur >= target else T.ACCENT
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
            main_txt, main_col = f"{cur:.1f}", T.FG
            if self.alarm_active and self.flash_on:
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
            c.create_text(cx + half + px(4), top, text="°C", fill=T.MUTED, font=F.hero_unit, anchor="nw")
        sub = ("no target set" if target is None else f"target {target:g}°C")
        c.create_text(cx, cy + px(40), text=sub, fill=T.MUTED, font=F.body)

        # status line under the ring
        rate, eta = self.rate_per_min(), self.eta_minutes()
        if state == "stopped":
            txt, col = "Monitoring stopped. Press Start to listen again.", T.MUTED
        elif state == "searching":
            txt, col = "Looking for the thermometer… (is it switched on?)", T.MUTED
        elif state == "stale":
            txt, col = "Lost contact, trying to reconnect… Move closer or check the batteries.", T.ALARM
        elif state == "noprobe":
            txt, col = "Plug the probe into the thermometer.", T.WARN
        elif target is not None and cur is not None and cur >= target:
            txt, col = f"Done! {cur - target:+.1f}° over target", T.GOOD
        elif target is not None and cur is not None:
            extra = f"  ·  about {fmt_minutes(eta)}" if eta is not None else ""
            txt, col = f"{target - cur:.1f}° to go{extra}", T.FG
        elif rate is not None:
            trend = "Heating" if rate > 0.05 else "Cooling" if rate < -0.05 else "Steady"
            txt, col = f"{trend}  ·  {rate:+.1f}°/min", T.MUTED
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
        pts = self.history if span is None else [p for p in self.history if (now - p[0]).total_seconds() <= span]
        pts = [(t, self.gain * v + self.offset) for t, v in pts]
        target = self._target()

        if len(pts) < 2:
            c.create_text(w / 2, h / 2, text="Waiting for data…", fill=T.FAINT, font=F.body)
            return

        t0 = pts[0][0]
        if span is not None and (now - t0).total_seconds() >= span:
            t0 = now - dt.timedelta(seconds=span)
        total = max(30.0, (now - t0).total_seconds())
        vals = [v for _, v in pts] + ([target] if target is not None else [])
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
            c.create_line(pad_l, y, x_end, y, fill=T.GRID)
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

        # downsample to about one point per pixel
        k = max(1, math.ceil(len(pts) / max(1, (x_end - pad_l))))
        sample = pts[::k]
        if sample[-1] is not pts[-1]:
            sample.append(pts[-1])
        coords: list[float] = []
        for t, val in sample:
            x, y = X(t), Y(val)
            coords.extend((x, y))
            self._graph_xy.append((x, y, t, val))

        # target line
        if target is not None:
            y = Y(target)
            c.create_line(pad_l, y, x_end, y, fill=T.GOOD, dash=(px(6), px(4)), width=px(1.5))
            label = f"target {target:g}°"
            f = tkfont.Font(font=F.small)
            lw = f.measure(label) + px(14)
            T.rounded_rect(c, x_end - lw, y - px(10), x_end, y + px(10), px(8), fill="#12271d", outline="")
            c.create_text(x_end - lw / 2, y, text=label, fill=T.GOOD, font=F.small)

        # area + line
        area = [coords[0], y_end] + coords + [coords[-2], y_end]
        c.create_polygon(area, fill=T.ACCENT_DIM, outline="")
        c.create_line(*coords, fill=T.ACCENT, width=px(2.4), capstyle="round", joinstyle="round")
        x, y = coords[-2], coords[-1]
        c.create_oval(x - px(8), y - px(8), x + px(8), y + px(8), fill=T.ACCENT_DIM, outline="")
        c.create_oval(x - px(4), y - px(4), x + px(4), y + px(4), fill=T.ACCENT, outline=T.CARD, width=px(1.5))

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
        c.create_oval(x - px(5), y - px(5), x + px(5), y + px(5), fill=T.FG, outline=T.ACCENT, width=px(2),
                      tags="hover")
        txt = f"{v:.1f}°C  ·  {t:%H:%M:%S}"
        f = tkfont.Font(font=F.body_sb)
        tw, th = f.measure(txt) + px(18), px(26)
        bx = x + px(12) if x + px(12) + tw < c.winfo_width() else x - px(12) - tw
        by = max(px(4), y - th - px(10))
        T.rounded_rect(c, bx, by, bx + tw, by + th, px(8), fill=T.CARD_HI, outline="", tags="hover")
        c.create_text(bx + tw / 2, by + th / 2, text=txt, fill=T.FG, font=F.body_sb, tags="hover")

    # ---- tray
    def _update_tray(self) -> None:
        state, cur, target = self._state(), self.current_temp(), self._target()
        if state != "live" or cur is None:
            text, icon_state = "--", "idle"
            tip = {"searching": "BBQ Thermometer: searching…", "stale": "BBQ Thermometer: no signal, reconnecting",
                   "stopped": "BBQ Thermometer: stopped",
                   "noprobe": "BBQ Thermometer: no probe"}.get(state, "BBQ Thermometer")
        else:
            text = f"{round(cur)}"
            if self.alarm_active or (target is not None and cur >= target):
                icon_state = "alarm"
            elif target is not None and target - cur <= NEAR_TARGET_C:
                icon_state = "near"
            else:
                icon_state = "normal"
            tip = f"BBQ {cur:.1f}°C"
            if target is not None:
                tip += f"  ·  target {target:g}°C"
                eta = self.eta_minutes()
                if cur >= target:
                    tip += "  ·  DONE"
                elif eta is not None:
                    tip += f"  ·  ~{fmt_minutes(eta)}"
        self.tray.update(text, icon_state, tip)


if __name__ == "__main__":
    Monitor().mainloop()
