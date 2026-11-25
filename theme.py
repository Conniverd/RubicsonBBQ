"""Colours, fonts and small custom Tk widgets for a modern dark look."""

from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from typing import Callable

# ---------------------------------------------------------------- palette
BG = "#0f1013"         # window
CARD = "#17191d"       # cards
CARD_HI = "#20232a"    # inputs, hover, selected segment
BORDER = "#262a31"
FG = "#f1f2f4"
MUTED = "#8b909a"
FAINT = "#5a5f69"
ACCENT = "#ff7a2f"     # ember orange
ACCENT_HI = "#ff9455"
ACCENT_DIM = "#2e1d14"  # area under the graph line
GOOD = "#3ecf8e"
WARN = "#f5a524"
ALARM = "#ff4d5e"
GRID = "#1f2227"

# ---------------------------------------------------------------- scaling + fonts
SCALE = 1.0


def px(n: float) -> int:
    """Scale a pixel size for the screen's DPI."""
    return max(1, round(n * SCALE))


def enable_dpi_awareness() -> None:
    """Sharp text on high-DPI screens (call before creating the Tk root)."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001  - not Windows / older Windows
        pass


class Fonts:
    pass


F = Fonts()


def init(root: tk.Tk) -> None:
    global SCALE
    SCALE = root.winfo_fpixels("1i") / 96.0
    fams = set(tkfont.families(root))

    def pick(*names: str) -> str:
        return next((n for n in names if n in fams), "TkDefaultFont")

    display = pick("Segoe UI Variable Display", "Segoe UI")
    display_sb = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI")
    text = pick("Segoe UI Variable Text", "Segoe UI")
    text_sb = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI")

    F.hero = (display_sb, 50)
    F.hero_unit = (display, 20)
    F.title = (text_sb, 13)
    F.h2 = (text_sb, 11)
    F.value = (display_sb, 19)
    F.body = (text, 10)
    F.body_sb = (text_sb, 10)
    F.small = (text, 9)
    F.caps = (text_sb, 8)
    F.input = (display_sb, 16)
    F.tray = display_sb


# ---------------------------------------------------------------- widgets
class Card(tk.Frame):
    """Bordered panel. Put content in .body."""

    def __init__(self, parent, pad: int = 16, **kw):
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER, bd=0, **kw)
        self.body = tk.Frame(self, bg=CARD)
        self.body.pack(fill="both", expand=True, padx=px(pad), pady=px(pad))


def caps_label(parent, text: str, bg: str = CARD) -> tk.Label:
    return tk.Label(parent, text=text.upper(), bg=bg, fg=MUTED, font=F.caps)


class FlatButton(tk.Label):
    STYLES = {
        "primary": (ACCENT, "#1a0f08", ACCENT_HI),
        "secondary": (CARD_HI, FG, "#2a2e36"),
        "ghost": (CARD, MUTED, CARD_HI),
        "danger": (ALARM, "#ffffff", "#ff6b79"),
    }

    def __init__(self, parent, text: str, command: Callable[[], None] | None = None,
                 kind: str = "secondary", small: bool = False, **kw):
        bg, fg, hover = self.STYLES[kind]
        if kind == "ghost":
            bg = parent.cget("bg")
        super().__init__(parent, text=text, bg=bg, fg=fg, font=F.body_sb if not small else F.small,
                         padx=px(12 if not small else 9), pady=px(6 if not small else 3), cursor="hand2", **kw)
        self._bg, self._hover, self.command = bg, hover, command
        self.bind("<Enter>", lambda _e: self.config(bg=self._hover))
        self.bind("<Leave>", lambda _e: self.config(bg=self._bg))
        self.bind("<ButtonRelease-1>", self._click)

    def _click(self, e) -> None:
        w = e.widget
        if 0 <= e.x <= w.winfo_width() and 0 <= e.y <= w.winfo_height() and self.command:
            self.command()

    def set_kind(self, kind: str) -> None:
        bg, fg, hover = self.STYLES[kind]
        self._bg, self._hover = bg, hover
        self.config(bg=bg, fg=fg)


class Segmented(tk.Frame):
    """A row of mutually exclusive options (like a tab bar)."""

    def __init__(self, parent, options: list[str], value: str, command: Callable[[str], None] | None = None):
        super().__init__(parent, bg=CARD_HI, padx=px(2), pady=px(2))
        self.command = command
        self.value = value
        self.items: dict[str, tk.Label] = {}
        for opt in options:
            lbl = tk.Label(self, text=opt, font=F.small, padx=px(10), pady=px(3), cursor="hand2")
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda _e, o=opt: self.set(o, fire=True))
            self.items[opt] = lbl
        self.set(value)

    def set(self, value: str, fire: bool = False) -> None:
        self.value = value
        for opt, lbl in self.items.items():
            sel = opt == value
            lbl.config(bg=CARD if sel else CARD_HI, fg=FG if sel else MUTED)
        if fire and self.command:
            self.command(value)


def entry(parent, var: tk.StringVar, width: int = 7, font=None, justify: str = "left") -> tk.Entry:
    return tk.Entry(parent, textvariable=var, width=width, bg=CARD_HI, fg=FG, insertbackground=FG,
                    relief="flat", font=font or F.body, justify=justify, highlightthickness=1,
                    highlightbackground=BORDER, highlightcolor=ACCENT, bd=px(4))


def rounded_rect(c: tk.Canvas, x0, y0, x1, y1, r, **kw) -> int:
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
           x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return c.create_polygon(pts, smooth=True, **kw)


def dark_titlebar(win: tk.Misc) -> None:
    """Ask Windows 10/11 for a dark title bar on this window."""
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        value = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (newer, older builds)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                         ctypes.sizeof(value)) == 0:
                break
    except Exception:  # noqa: BLE001
        pass
