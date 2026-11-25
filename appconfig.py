"""Where the app keeps its data, plus settings load/save."""

from __future__ import annotations

import json
import pathlib
import sys

# When packaged as an exe (PyInstaller), keep data next to the .exe instead of
# in the temporary unpack folder; otherwise next to the scripts.
APP_DIR = (pathlib.Path(sys.executable).parent if getattr(sys, "frozen", False)
           else pathlib.Path(__file__).parent)
LOG_DIR = APP_DIR / "logs"
SETTINGS_PATH = APP_DIR / "settings.json"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(settings: dict) -> None:
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")
