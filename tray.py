"""Notification-area (system tray) icon that shows the current temperature."""

from __future__ import annotations

import threading
from typing import Callable

from PIL import Image, ImageDraw, ImageFont

try:
    import pystray
except Exception:  # noqa: BLE001
    pystray = None

STATES = {
    # state: (background, text colour)
    "normal": ((26, 28, 32, 255), (255, 255, 255, 255)),
    "near": ((255, 122, 47, 255), (26, 15, 8, 255)),      # within a few degrees of target
    "alarm": ((255, 77, 94, 255), (255, 255, 255, 255)),
    "idle": ((70, 74, 82, 255), (220, 222, 226, 255)),      # no probe / no signal
}

_FONT_FILES = ("segoeuib.ttf", "seguisb.ttf", "arialbd.ttf", "arial.ttf")


def _font(size: int) -> ImageFont.ImageFont:
    for name in _FONT_FILES:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def render(text: str, state: str, size: int = 64) -> Image.Image:
    """A square icon with the number as large as it fits."""
    bg, fg = STATES.get(state, STATES["normal"])
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 8, fill=bg)
    fs = size
    while fs > 10:
        f = _font(fs)
        l, t, r, b = d.textbbox((0, 0), text, font=f)
        if r - l <= size - 2 and b - t <= size - 6:
            break
        fs -= 2
    l, t, r, b = d.textbbox((0, 0), text, font=f)
    d.text(((size - (r - l)) / 2 - l, (size - (b - t)) / 2 - t), text, font=f, fill=fg)
    return img


class Tray:
    """Callbacks run on the tray thread; marshal them to the UI thread yourself."""

    def __init__(self, on_show: Callable[[], None], on_silence: Callable[[], None],
                 on_toggle: Callable[[], None], on_exit: Callable[[], None]):
        self.available = pystray is not None
        self.alarm = False
        self.monitoring = True
        self._key: tuple | None = None
        if not self.available:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Show window", lambda *_: on_show(), default=True),
            pystray.MenuItem("Silence alarm", lambda *_: on_silence(), visible=lambda _i: self.alarm),
            pystray.MenuItem(lambda _i: "Stop monitoring" if self.monitoring else "Start monitoring",
                             lambda *_: on_toggle()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", lambda *_: on_exit()),
        )
        self.icon = pystray.Icon("bbq_thermometer", render("--", "idle"), "BBQ Thermometer", menu)
        threading.Thread(target=self.icon.run, daemon=True).start()

    def update(self, text: str, state: str, tooltip: str) -> None:
        if not self.available:
            return
        key = (text, state)
        if key != self._key:
            self._key = key
            self.icon.icon = render(text, state)
        if self.icon.title != tooltip:
            self.icon.title = tooltip[:120]
        if self.alarm != (state == "alarm"):
            self.alarm = state == "alarm"
            self.icon.update_menu()

    def set_monitoring(self, monitoring: bool) -> None:
        self.monitoring = monitoring
        if self.available:
            self.icon.update_menu()

    def notify(self, title: str, message: str) -> None:
        if self.available:
            try:
                self.icon.notify(message, title)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        if self.available:
            try:
                self.icon.stop()
            except Exception:  # noqa: BLE001
                pass


def promote_in_taskbar(exe_path: str) -> bool | None:
    r"""Make Windows 11 always show this program's tray icon (not hidden under "^").

    Windows records every program that shows a tray icon under
    HKCU\Control Panel\NotifyIconSettings\<id> (ExecutablePath, IsPromoted).
    Setting IsPromoted=1 is the same as switching it on in Settings > Personalization >
    Taskbar > Other system tray icons. Returns True if set, False if already on,
    None if Windows hasn't recorded the icon yet (try again a bit later).
    """
    try:
        import winreg
    except ImportError:
        return None
    base = r"Control Panel\NotifyIconSettings"
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base)
    except OSError:
        return None
    target = exe_path.lower()
    with root:
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                return None
            i += 1
            try:
                with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                    path, _ = winreg.QueryValueEx(k, "ExecutablePath")
                    if str(path).lower() != target:
                        continue
                    try:
                        promoted, _ = winreg.QueryValueEx(k, "IsPromoted")
                    except OSError:
                        promoted = 0
                    if promoted == 1:
                        return False
                    winreg.SetValueEx(k, "IsPromoted", 0, winreg.REG_DWORD, 1)
                    return True
            except OSError:
                continue
