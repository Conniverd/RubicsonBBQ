# Rubicson Smart BBQ Thermometer: PC client

PC software for the Rubicson Smart BBQ Thermometer (Art. No. 48421), which shows
up over Bluetooth LE as **`THERMSmart-Sensor`**. It doesn't need pairing or a connection: the
thermometer broadcasts its readings, and this software just listens.

## Setup

```powershell
cd $HOME\Documents\RubicsonBBQ
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Use

```powershell
.venv\Scripts\python monitor.py     # desktop app: live temp, min/max, graph, target alarm
.venv\Scripts\python rubicson.py    # simple console readout
```

### Windows exe

Run `build.bat` to produce `dist\BBQThermometer.exe`, a single file with no Python
needed. Copy it anywhere. It keeps `settings.json` (calibration) and `logs\` in the
folder it runs from, so put it somewhere you can write to (not Program Files).

The monitor logs every change to `logs/session-<timestamp>.csv`.

- **Main window**: a progress ring towards the target, plus session max/min, rate of rise
  (°/min over the last 3 minutes), estimated time to target, and a graph with
  10m/30m/1h/3h/All ranges. Hover the graph to read values.
- **Tray icon**: the current temperature is shown next to the clock. It turns orange within 5 °C of
  the target and red when it's reached; the tooltip has the details. Closing the window keeps the app
  running in the tray (right-click the icon → **Exit** to quit). Windows hides new tray
  icons under **^**, so on its first run the exe switches its own icon to "always show"
  (`IsPromoted` under `HKCU\Control Panel\NotifyIconSettings`). It only does this once,
  so if you hide it again in *Settings → Personalization → Taskbar → Other system tray
  icons*, that choice is kept. If you move the exe, Windows treats it as a new program
  and the app switches it on once more. When run as a script, it doesn't do this.
- **Min / Max**: tracked by the app for the session (since it started, or since
  you pressed **Reset min/max**), with calibration applied.
- **Calibrate...** has two tabs. The calibration is saved in `settings.json` and
  applied to the displayed temperature, min/max, graph, alarm and log. The log keeps the
  uncalibrated value too.
  - **Quick (one point)**: type what a reference thermometer shows and the app sets an
    offset. You can also type the offset directly.
  - **Two-point (cold + hot)**: capture the probe in ice water and in hot water,
    each with the reference reading. The app fits `corrected = gain × probe + offset`,
    which fixes errors that grow with temperature. A "stable" indicator shows
    when the probe has settled (moved less than 0.2 °C in 20 s).
    **Ice water (0 °C)** and **Boiling water** buttons fill in the known reference
    temperature. Boiling uses your altitude (saved), e.g. 100.0 °C at sea level and
    99.0 °C at 300 m, so you don't need a reference thermometer.

## Protocol (reverse-engineered)

Each BLE advertisement carries 14 bytes of manufacturer data under company ID `0x4842`:

| Offset | Size | Meaning |
|---|---|---|
| 0 | 6 | Device MAC address, reversed |
| 6 | 1 | Battery % (assumed; dropped 71 → 70 during testing) |
| 7 | 1 | Unknown (constant `0x24`) |
| 8 | 2 | Probe temperature, **current** (uint16 LE) |
| 10 | 2 | Probe temperature, **max** since power-on (uint16 LE) |
| 12 | 2 | Probe temperature, **min** since power-on (uint16 LE) |

`0xE100` in current/min means **no probe plugged in** (max keeps its last value; min stays `0xE100` after re-plugging until the next power cycle). Turning the thermometer off and on resets max and min to the current temperature.

Temperature: **°C = (raw − 12302) / 20** (0.05 °C resolution). Fitted from 48
display readings between 6 and 98 °C, typical error < 0.5 °C (`calibration.csv`).

## Hardware identification

Read from the device's GATT Device Information service (connecting works, but it
isn't needed for temperatures):

| Field | Value |
|---|---|
| Manufacturer Name | `Bough Tech` |
| Model Number | `BG532` |
| Firmware Revision | `14120201` (looks like a 2014-12-02 build) |
| Hardware Revision | `A133210A` |
| Software Revision | `532:0140` |
| Serial Number | `00000001` |
| System ID | MAC with `42 48` ("BH") inserted, the same bytes as the advert company ID |
| Regulatory Cert. Data | `fe 00 "experimental"` (TI sample-code default) |
| Battery Service | Battery Level 71 % (matches advert byte 6) |

- The MAC prefix `E0:E5:CF` is registered to Texas Instruments.
- Vendor service `0xFFF0` with `FFF1`–`FFF5` matches TI's *SimpleBLEPeripheral*
  sample profile exactly (FFF5 = read with authentication).
- GAP still has *Peripheral Privacy Flag* and *Reconnection Address*, which only
  old BLE 4.0 stacks have.

So it is a TI CC2540/CC2541 (BLE-Stack 1.x) running lightly modified TI sample
firmware. The original product is the "THERMSmart Bluetooth Thermo Sensor" (iOS app
*ThermSmart* by Art Fair Enterprise Ltd, 2014–2015), also sold under other brands.

## Tools used for decoding

- `explore.py`: scans, dumps advertisement data, tries a GATT connection and dump.
- `adv_watch.py`: logs every change in the advertisement payload.
- `calibrate.py`: pairs typed display readings with raw values → `calibration.csv`.

## License

MIT, see [LICENSE](LICENSE). This covers the code and the alarm sounds (`sounds/` and
`android/core/src/main/res/raw/`), which are AI-generated.
