@echo off
rem Builds dist\BBQThermometer.exe (single file, no console window).
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python -m pip install -q -r requirements.txt pyinstaller || exit /b 1
if not exist icon.ico .venv\Scripts\python make_icon.py
.venv\Scripts\pyinstaller --noconfirm --clean --onefile --windowed --name BBQThermometer --icon icon.ico ^
  --add-data "icon.ico;." --add-data "sounds;sounds" ^
  --collect-submodules bleak --collect-submodules winrt --collect-all winrt ^
  --collect-submodules pystray --hidden-import pystray._win32 ^
  monitor.py || exit /b 1
echo.
echo Built: %~dp0dist\BBQThermometer.exe
