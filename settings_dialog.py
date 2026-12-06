"""Settings window: which thermometers to use, °C or °F, and calibration per probe (with import/export).

The calibration file is JSON and the same format the Android app reads and writes:

    {"format": "bbq-thermometer-calibration", "version": 1, "exported": "2026-12-05T14:00:00",
     "probes": {"rub": {"gain": 1.0, "offset_c": -0.4},
                "id1": {"gain": 1.0123, "offset_c": 0.31, "points": [...]}, ...}}

Offsets are always degC; a probe missing from "probes" is left as it is when importing.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import tkinter as tk
from tkinter import filedialog
from typing import TYPE_CHECKING

import theme as T
from theme import F, px

if TYPE_CHECKING:
    from monitor import Monitor

CAL_FORMAT = "bbq-thermometer-calibration"
GAIN_RANGE = (0.8, 1.25)
OFFSET_LIMIT_C = 25.0


def export_calibration(cals: dict[str, dict], probe_keys: list[str]) -> dict:
    probes = {}
    for k in probe_keys:
        c = cals.get(k) or {}
        entry = {"gain": float(c.get("gain", 1.0)), "offset_c": float(c.get("offset_c", 0.0))}
        if c.get("points"):
            entry["points"] = c["points"]
        probes[k] = entry
    return {"format": CAL_FORMAT, "version": 1, "exported": dt.datetime.now().isoformat(timespec="seconds"),
            "probes": probes}


def parse_calibration(data: object, probe_keys: list[str]) -> dict[str, dict]:
    """Validated calibrations from an exported file; raises ValueError with a readable message."""
    if not isinstance(data, dict) or data.get("format") != CAL_FORMAT:
        raise ValueError("This is not a BBQ Thermometer calibration file.")
    probes = data.get("probes")
    if not isinstance(probes, dict):
        raise ValueError("The file has no probe calibrations.")
    out: dict[str, dict] = {}
    for k, c in probes.items():
        if k not in probe_keys:
            continue  # a probe this version doesn't know: ignore
        try:
            gain, offset = float(c.get("gain", 1.0)), float(c.get("offset_c", 0.0))
        except (AttributeError, TypeError, ValueError):
            raise ValueError(f"The calibration for {k} is not readable.") from None
        if not GAIN_RANGE[0] <= gain <= GAIN_RANGE[1] or abs(offset) > OFFSET_LIMIT_C:
            raise ValueError(f"The calibration for {k} is out of range (×{gain:g} {offset:+g}°C).")
        entry = {"gain": round(gain, 5), "offset_c": round(offset, 2)}
        if isinstance(c.get("points"), list):
            entry["points"] = c["points"]
        out[k] = entry
    if not out:
        raise ValueError("The file has no calibrations for these probes.")
    return out


class SettingsDialog(tk.Toplevel):
    def __init__(self, app: Monitor):
        super().__init__(app)
        self.app = app
        self.title("Settings")
        self.configure(bg=T.BG)
        self.resizable(False, False)
        self.transient(app)
        self.protocol("WM_DELETE_WINDOW", self.close)
        try:
            self.iconbitmap(app.icon_path)
        except Exception:  # noqa: BLE001
            pass

        outer = tk.Frame(self, bg=T.BG)
        outer.pack(fill="both", expand=True, padx=px(20), pady=px(18))
        tk.Label(outer, text="Settings", bg=T.BG, fg=T.FG, font=F.title).pack(anchor="w", pady=(0, px(12)))

        # ---- thermometers
        card = T.Card(outer, pad=14)
        card.pack(fill="x")
        b = card.body
        T.caps_label(b, "Thermometers").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, px(6)))
        rows = [
            ("rubicson", "Rubicson Smart BBQ", "One probe. Listens to its broadcasts."),
            ("idigit", "iDigit A550", "Two probes. Allows one connection at a time:\n"
                                       "turn it off here to let a phone use it."),
        ]
        self.device_seg: dict[str, T.Segmented] = {}
        for i, (dev, name, note) in enumerate(rows, start=1):
            col = tk.Frame(b, bg=T.CARD)
            col.grid(row=i, column=0, sticky="w", pady=px(5))
            tk.Label(col, text=name, bg=T.CARD, fg=T.FG, font=F.body_sb).pack(anchor="w")
            tk.Label(col, text=note, bg=T.CARD, fg=T.MUTED, font=F.small, justify="left").pack(anchor="w")
            seg = T.Segmented(b, ["On", "Off"], "On" if app.enabled[dev] else "Off",
                              command=lambda v, d=dev: self._set_device(d, v == "On"))
            seg.grid(row=i, column=1, sticky="e", padx=(px(24), 0))
            self.device_seg[dev] = seg
        b.columnconfigure(0, weight=1)

        # ---- unit
        card = T.Card(outer, pad=14)
        card.pack(fill="x", pady=(px(12), 0))
        b = card.body
        T.caps_label(b, "Temperature unit").pack(side="left")
        T.Segmented(b, ["°C", "°F"], app.U, command=lambda v: app.set_unit(v == "°F")).pack(side="right")

        # ---- calibration
        card = T.Card(outer, pad=14)
        card.pack(fill="x", pady=(px(12), 0))
        b = card.body
        T.caps_label(b, "Calibration (per probe)").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, px(6)))
        self.cal_lbls: dict[str, tk.Label] = {}
        for i, p in enumerate(app.probes, start=1):
            tk.Label(b, text=f"● {p.name}", bg=T.CARD, fg=p.color, font=F.body_sb).grid(
                row=i, column=0, sticky="w", pady=px(3))
            lbl = tk.Label(b, text="", bg=T.CARD, fg=T.MUTED, font=F.small)
            lbl.grid(row=i, column=1, sticky="w", padx=px(12))
            self.cal_lbls[p.key] = lbl
            T.FlatButton(b, "Calibrate…", lambda q=p: app.open_calibration(q), kind="ghost", small=True).grid(
                row=i, column=2, sticky="e")
        b.columnconfigure(1, weight=1)
        io = tk.Frame(b, bg=T.CARD)
        io.grid(row=len(app.probes) + 1, column=0, columnspan=3, sticky="w", pady=(px(10), 0))
        T.FlatButton(io, "Export…", self._export, small=True).pack(side="left")
        T.FlatButton(io, "Import…", self._import, small=True).pack(side="left", padx=(px(8), 0))
        tk.Label(io, text="A file the phone app can import too", bg=T.CARD, fg=T.FAINT, font=F.small).pack(
            side="left", padx=(px(10), 0))

        self.msg = tk.Label(outer, text="", bg=T.BG, fg=T.MUTED, font=F.body, justify="left", wraplength=px(440))
        self.msg.pack(fill="x", pady=(px(10), 0))
        bottom = tk.Frame(outer, bg=T.BG)
        bottom.pack(fill="x", pady=(px(8), 0))
        T.FlatButton(bottom, "Done", self.close, kind="primary").pack(side="right")

        self.update_calibration()
        T.dark_titlebar(self)

    def _say(self, text: str, error: bool = False) -> None:
        self.msg.config(text=text, fg=T.ALARM if error else T.MUTED)

    def _set_device(self, device: str, on: bool) -> None:
        self.app.set_device_enabled(device, on)
        if not any(self.app.enabled.values()):
            self._say("Both thermometers are off: nothing will be shown.", error=True)
        else:
            self._say("")

    def update_calibration(self) -> None:
        for p in self.app.probes:
            self.cal_lbls[p.key].config(text=self.app.cal_description(p))

    def _export(self) -> None:
        path = filedialog.asksaveasfilename(
            parent=self, title="Export calibration", defaultextension=".json",
            initialfile=f"bbq-calibration-{dt.date.today():%Y-%m-%d}.json",
            filetypes=[("Calibration file", "*.json"), ("All files", "*.*")])
        if not path:
            return
        data = export_calibration(self.app.cals, [p.key for p in self.app.probes])
        try:
            pathlib.Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError as e:
            return self._say(f"Could not save: {e}", error=True)
        self._say(f"Saved {pathlib.Path(path).name}.")

    def _import(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Import calibration",
                                          filetypes=[("Calibration file", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
            cals = parse_calibration(data, [p.key for p in self.app.probes])
        except (OSError, ValueError) as e:  # json errors are ValueErrors
            msg = str(e) if isinstance(e, ValueError) and not isinstance(e, json.JSONDecodeError) \
                else "The file could not be read as a calibration file."
            return self._say(msg, error=True)
        self.app.replace_calibration(cals)
        names = ", ".join(self.app.pmap[k].name for k in cals)
        self._say(f"Imported calibration for {names}.")

    def close(self) -> None:
        self.app.settings_win = None
        self.destroy()
