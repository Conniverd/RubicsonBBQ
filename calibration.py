"""Calibration dialog: quick single-point offset, or two-point (ice + boiling) gain + offset."""

from __future__ import annotations

import datetime as dt
import math
import tkinter as tk
from typing import TYPE_CHECKING

import theme as T
from appconfig import save_settings
from theme import F, px

if TYPE_CHECKING:
    from monitor import Monitor, Probe

STABLE_WINDOW_S = 20      # probe counts as "stable" if it moved less than
STABLE_TOLERANCE_C = 0.2  # this much over the last STABLE_WINDOW_S seconds
MIN_CAL_SPAN_C = 15       # two-point calibration needs points at least this far apart


class CalibrationDialog(tk.Toplevel):
    """Calibrates one probe.

    Quick tab:     one reference reading -> offset only.
    Two-point tab: cold + hot reading     -> corrected = gain * probe + offset.

    Kept in degC; entered and shown in the app's display unit (degC or degF).
    """

    def __init__(self, app: Monitor, probe: Probe):
        super().__init__(app)
        self.app = app
        self.probe = probe
        self.title(f"Calibrate {probe.name}")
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

        tk.Label(outer, text=f"Calibrate {probe.name}", bg=T.BG, fg=probe.color, font=F.title).pack(anchor="w")
        tk.Label(outer, text="Correct this probe against known temperatures. Each probe has its own calibration.",
                 bg=T.BG, fg=T.MUTED, font=F.body).pack(anchor="w", pady=(px(2), px(12)))

        # live readout
        live = T.Card(outer, pad=14)
        live.pack(fill="x")
        b = live.body
        for col in range(3):
            b.columnconfigure(col, weight=1)
        T.caps_label(b, "Probe (raw)").grid(row=0, column=0, sticky="w")
        T.caps_label(b, "Calibrated").grid(row=0, column=1, sticky="w")
        T.caps_label(b, "Steadiness").grid(row=0, column=2, sticky="w")
        self.raw_lbl = tk.Label(b, text="--", bg=T.CARD, fg=T.FG, font=F.value)
        self.raw_lbl.grid(row=1, column=0, sticky="w")
        self.cal_lbl = tk.Label(b, text="--", bg=T.CARD, fg=probe.color, font=F.value)
        self.cal_lbl.grid(row=1, column=1, sticky="w")
        self.stable_lbl = tk.Label(b, text="", bg=T.CARD, fg=T.MUTED, font=F.body_sb)
        self.stable_lbl.grid(row=1, column=2, sticky="w")
        self.cal_desc = tk.Label(b, text="", bg=T.CARD, fg=T.MUTED, font=F.small)
        self.cal_desc.grid(row=2, column=0, columnspan=3, sticky="w", pady=(px(4), 0))

        # tabs
        self.tabs = T.Segmented(outer, ["Two-point (ice + boiling)", "Quick (one point)"],
                                "Two-point (ice + boiling)", command=self._show_tab)
        self.tabs.pack(anchor="w", pady=(px(14), px(8)))
        self.pages = {
            "Two-point (ice + boiling)": self._build_two_point(outer),
            "Quick (one point)": self._build_quick(outer),
        }
        gain, offset = app.cal_of(probe)
        if gain == 1.0 and offset != 0:
            self.tabs.set("Quick (one point)")
        self._show_tab(self.tabs.value)

        self.msg = tk.Label(outer, text="", bg=T.BG, fg=T.MUTED, font=F.body, justify="left",
                            wraplength=px(500))
        self.msg.pack(fill="x", pady=(px(10), 0))

        bottom = tk.Frame(outer, bg=T.BG)
        bottom.pack(fill="x", pady=(px(12), 0))
        T.FlatButton(bottom, "Done", self.close, kind="primary").pack(side="right")
        T.FlatButton(bottom, "Remove calibration", self._reset_all, kind="ghost").pack(side="left")

        self.update_live()
        self._tick()
        T.dark_titlebar(self)

    def _show_tab(self, name: str) -> None:
        for n, page in self.pages.items():
            if n == name:
                page.pack(fill="x", before=self.msg if hasattr(self, "msg") else None)
            else:
                page.pack_forget()

    # ---- helpers
    @staticmethod
    def _num(text: str) -> float | None:
        try:
            return float(text.replace(",", ".").strip())
        except ValueError:
            return None

    def _uncal(self) -> float | None:
        """The probe's uncalibrated degC, if live."""
        if self.app._state(self.probe) != "live":
            return None
        return self.probe.value

    def _num_c(self, text: str) -> float | None:
        """A typed temperature (display unit) in degC."""
        return self.app.from_disp(self._num(text))

    def _say(self, text: str, error: bool = False) -> None:
        self.msg.config(text=text, fg=T.ALARM if error else T.MUTED)

    # ---- quick (offset) tab
    def _build_quick(self, parent) -> tk.Frame:
        card = T.Card(parent)
        f = card.body
        tk.Label(f, text="Put the probe next to a reference thermometer, wait until both are steady, "
                         "then enter what the reference shows. Adjusts the offset only.",
                 bg=T.CARD, fg=T.MUTED, font=F.body, justify="left", wraplength=px(480)).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, px(10)))

        tk.Label(f, text=f"Reference reads ({self.app.U})", bg=T.CARD, fg=T.FG, font=F.body).grid(row=1, column=0, sticky="w")
        self.ref_var = tk.StringVar()
        ref = T.entry(f, self.ref_var)
        ref.grid(row=1, column=1, sticky="w", padx=px(8))
        ref.bind("<Return>", lambda _e: self._apply_reference())
        T.FlatButton(f, "Apply", self._apply_reference).grid(row=1, column=2, sticky="w")

        tk.Label(f, text=f"Or set offset ({self.app.U})", bg=T.CARD, fg=T.FG, font=F.body).grid(
            row=2, column=0, sticky="w", pady=(px(8), 0))
        self.off_var = tk.StringVar(value=self._offset_text())
        off = T.entry(f, self.off_var)
        off.grid(row=2, column=1, sticky="w", padx=px(8), pady=(px(8), 0))
        off.bind("<Return>", lambda _e: self._apply_manual())
        T.FlatButton(f, "Set", self._apply_manual).grid(row=2, column=2, sticky="w", pady=(px(8), 0))
        return card

    def _apply_reference(self) -> None:
        u, ref = self._uncal(), self._num_c(self.ref_var.get())
        if ref is None:
            return self._say("Enter the reference temperature as a number.", error=True)
        if u is None:
            return self._say("No probe reading yet: is the probe plugged in?", error=True)
        self.app.set_offset(self.probe, ref - self.app.cal_of(self.probe)[0] * u)
        self.off_var.set(self._offset_text())
        self._say(f"Saved: {self.app.cal_description(self.probe)}")
        self.update_live()

    def _apply_manual(self) -> None:
        v = self._num(self.off_var.get())
        if v is None:
            return self._say("Enter the offset as a number, e.g. +1.0", error=True)
        self.app.set_offset(self.probe, v / 1.8 if self.app.fahrenheit else v)  # a difference: no +32
        self._say(f"Saved: {self.app.cal_description(self.probe)}")
        self.update_live()

    # ---- two-point tab
    def _build_two_point(self, parent) -> tk.Frame:
        card = T.Card(parent)
        f = card.body
        tk.Label(f, text="Corrects both offset and scale. Ice water and boiling water have known "
                         "temperatures, so no reference thermometer is needed. For each point: press the "
                         "preset, put the probe in, wait for “steady”, then Capture.",
                 bg=T.CARD, fg=T.MUTED, font=F.body, justify="left", wraplength=px(480)).grid(
            row=0, column=0, columnspan=5, sticky="w", pady=(0, px(10)))

        T.caps_label(f, "Point").grid(row=1, column=0, sticky="w")
        T.caps_label(f, f"Reference {self.app.U}").grid(row=1, column=1, sticky="w", padx=px(8))
        T.caps_label(f, "Probe captured").grid(row=1, column=4, sticky="w", padx=(px(10), 0))

        self.points: dict[str, float | None] = {"cold": None, "hot": None}
        self.ref_vars: dict[str, tk.StringVar] = {}
        self.cap_lbls: dict[str, tk.Label] = {}
        presets = {"cold": ("Ice water", self.use_ice_water), "hot": ("Boiling", self.use_boiling_water)}
        for row, (key, label) in enumerate((("cold", "1  Cold"), ("hot", "2  Hot")), start=2):
            tk.Label(f, text=label, bg=T.CARD, fg=T.FG, font=F.body_sb).grid(row=row, column=0, sticky="w",
                                                                           pady=px(4))
            var = tk.StringVar(value="")
            self.ref_vars[key] = var
            e = T.entry(f, var)
            e.grid(row=row, column=1, sticky="w", padx=px(8), pady=px(4))
            e.bind("<Return>", lambda _e, k=key: self._capture(k))
            text, fn = presets[key]
            T.FlatButton(f, text, fn, small=True).grid(row=row, column=2, sticky="ew", pady=px(4))
            T.FlatButton(f, "Capture", lambda k=key: self._capture(k), small=True).grid(
                row=row, column=3, sticky="w", padx=(px(6), 0), pady=px(4))
            lbl = tk.Label(f, text="—", bg=T.CARD, fg=T.MUTED, font=F.body_sb, width=16, anchor="w")
            lbl.grid(row=row, column=4, sticky="w", padx=(px(10), 0))
            self.cap_lbls[key] = lbl

        alt = tk.Frame(f, bg=T.CARD)
        alt.grid(row=4, column=0, columnspan=5, sticky="w", pady=(px(8), 0))
        tk.Label(alt, text="Altitude above sea level (m)", bg=T.CARD, fg=T.MUTED, font=F.body).pack(side="left")
        self.alt_var = tk.StringVar(value=f"{self.app.settings.get('altitude_m', 0):g}")
        T.entry(alt, self.alt_var, width=6).pack(side="left", padx=px(8))
        self.boil_lbl = tk.Label(alt, text="", bg=T.CARD, fg=T.MUTED, font=F.body)
        self.boil_lbl.pack(side="left")
        self.alt_var.trace_add("write", lambda *_: self._update_boil_label())
        self._update_boil_label()

        T.FlatButton(f, "Calculate and save", self._apply_two_point, kind="primary").grid(
            row=5, column=0, columnspan=5, sticky="ew", pady=(px(12), 0))
        self.result_lbl = tk.Label(f, text="", bg=T.CARD, fg=T.FG, font=("Consolas", 9), justify="left")
        self.result_lbl.grid(row=6, column=0, columnspan=5, sticky="w", pady=(px(8), 0))

        saved = self.app.cal_points(self.probe)
        gain, offset = self.app.cal_of(self.probe)
        if gain != 1.0 and saved:
            self.result_lbl.config(text=self._describe_fit(gain, offset) +
                                   f"\n(saved {saved[0].get('time', '')[:16].replace('T', ' ')})")
        return card

    def _altitude(self) -> float:
        v = self._num(self.alt_var.get())
        return 0.0 if v is None else max(-500.0, min(v, 9000.0))

    def boiling_point(self) -> float:
        """Boiling point of water at the entered altitude (about -0.33 degC per 100 m)."""
        pressure_ratio = (1 - 2.25577e-5 * self._altitude()) ** 5.25588  # standard atmosphere
        inv_t = 1 / 373.15 - (8.314 / 40660) * math.log(pressure_ratio)  # Clausius-Clapeyron
        return round(1 / inv_t - 273.15, 1)

    def _update_boil_label(self) -> None:
        self.boil_lbl.config(text=f"→ water boils at {self.app.fmt(self.boiling_point())}")

    def use_ice_water(self) -> None:
        self.ref_vars["cold"].set(f"{self.app.disp(0.0):.1f}")
        self._say(f"Reference set to {self.app.fmt(0.0)} (ice water). Put the probe in stirred ice water, "
                  "wait for “steady”, then press Capture.")

    def use_boiling_water(self) -> None:
        bp = self.boiling_point()
        self.ref_vars["hot"].set(f"{self.app.disp(bp):.1f}")
        alt = self._altitude()
        self.app.settings["altitude_m"] = alt
        save_settings(self.app.settings)
        self._say(f"Reference set to {self.app.fmt(bp)} (boiling water at {alt:g} m). Keep it at a rolling boil, "
                  "hold the probe tip in the water without touching the pot, wait for “steady”, "
                  "then press Capture.")

    def _capture(self, key: str) -> None:
        u = self._uncal()
        if u is None:
            return self._say("No probe reading yet: is the probe plugged in?", error=True)
        ref = self._num_c(self.ref_vars[key].get())
        if ref is None:
            return self._say(f"Enter the reference temperature for the {key} point (or use the preset).",
                             error=True)
        stable, _spread = self.app.stability(self.probe)
        self.points[key] = u
        self.cap_lbls[key].config(text=self.app.fmt(u) + ("  ✓" if stable else "  not steady"),
                                  fg=T.GOOD if stable else T.WARN)
        warn = "" if stable else "  The probe was still changing; consider capturing again once it is steady."
        self._say(f"{key.capitalize()} point: probe {self.app.fmt(u)} ↔ reference {self.app.fmt(ref)}.{warn}")

    def _describe_fit(self, gain: float, offset: float) -> str:
        lines = [f"corrected = {gain:.4f} × probe {offset:+.2f}"]
        for t in (0, 60, 100, 200):
            lines.append(f"  probe {t:>3}°C → {gain * t + offset:6.1f}°C  ({(gain - 1) * t + offset:+.1f})")
        return "\n".join(lines)

    def _apply_two_point(self) -> None:
        pc, ph = self.points["cold"], self.points["hot"]
        rc, rh = self._num_c(self.ref_vars["cold"].get()), self._num_c(self.ref_vars["hot"].get())
        if pc is None or ph is None:
            return self._say("Capture both the cold and the hot point first.", error=True)
        if rc is None or rh is None:
            return self._say("Enter both reference temperatures as numbers.", error=True)
        if abs(ph - pc) < MIN_CAL_SPAN_C or abs(rh - rc) < MIN_CAL_SPAN_C:
            return self._say(f"The two points must be at least {self.app.disp_delta(MIN_CAL_SPAN_C):g}{self.app.U} apart for a reliable result.",
                             error=True)
        gain = (rh - rc) / (ph - pc)
        offset = rc - gain * pc
        if not 0.8 <= gain <= 1.25:
            return self._say(f"That gives a scale factor of {gain:.3f}, which is implausible for this probe. "
                             "Check the reference readings and capture again.", error=True)
        now = dt.datetime.now().isoformat(timespec="seconds")
        self.app.set_calibration(self.probe, gain, offset, points=[
            {"name": "cold", "probe": pc, "reference": rc, "time": now},
            {"name": "hot", "probe": ph, "reference": rh, "time": now},
        ])
        self.off_var.set(self._offset_text())
        self.result_lbl.config(text=self._describe_fit(*self.app.cal_of(self.probe)))
        self._say(f"Saved: {self.app.cal_description(self.probe)}")
        self.update_live()

    # ---- shared
    def _reset_all(self) -> None:
        self.app.set_calibration(self.probe, 1.0, 0.0)
        self.off_var.set("+0.0")
        self.result_lbl.config(text="")
        self._say("Calibration removed.")
        self.update_live()

    def update_live(self) -> None:
        if not self.winfo_exists():
            return
        u = self._uncal()
        self.raw_lbl.config(text="--" if u is None else self.app.fmt(u, unit=False))
        c = self.app.current_temp(self.probe) if u is not None else None
        self.cal_lbl.config(text="--" if c is None else self.app.fmt(c, unit=False))
        self.cal_desc.config(text=f"Current calibration: {self.app.cal_description(self.probe)}")

    def _tick(self) -> None:
        if not self.winfo_exists():
            return
        stable, spread = self.app.stability(self.probe)
        if spread is None:
            self.stable_lbl.config(text="waiting…", fg=T.MUTED)
        elif stable:
            self.stable_lbl.config(text="● steady", fg=T.GOOD)
        else:
            self.stable_lbl.config(text=f"● changing {self.app.disp_delta(spread):.1f}°", fg=T.WARN)
        self.after(1000, self._tick)

    def _offset_text(self) -> str:
        return f"{self.app.disp_delta(self.app.cal_of(self.probe)[1]):+.1f}"

    def close(self) -> None:
        self.app.cal_win = None
        self.destroy()
