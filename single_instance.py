"""Only one copy of the app at a time.

Two copies would both try to hold the iDigit (which takes one connection) and both write the
logs. Starting the app again instead brings the running copy's window to the front.
Uses a named Windows mutex and event; elsewhere it always lets the app start.
"""

from __future__ import annotations

import sys
import threading
from typing import Callable

_NAME = "Local\\BBQThermometer"
_ERROR_ALREADY_EXISTS = 183
_INFINITE = 0xFFFFFFFF
_handles = []  # kept open for the life of the process


def claim(on_show: Callable[[], None]) -> bool:
    """True if this is the only copy. Otherwise asks the running copy to show itself and returns False.

    In the copy that starts first, on_show is called (from a background thread) whenever
    another copy is started.
    """
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateEventW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD

    show = k.CreateEventW(None, False, False, _NAME + ".show")  # auto-reset
    mutex = k.CreateMutexW(None, False, _NAME + ".running")
    if not show or not mutex:
        return True  # can't tell: better to start than to refuse
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        k.SetEvent(show)
        return False
    _handles.extend([show, mutex])

    def wait() -> None:
        while k.WaitForSingleObject(show, _INFINITE) == 0:
            try:
                on_show()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=wait, daemon=True, name="single-instance").start()
    return True
