# Hardware & protocol research (2026-11-26)

## Who makes it

| Layer | Finding | Source |
|---|---|---|
| Retail brand | Rubicson (Kjell & Company), art. 48421, manual dated 2014-12-19 | ManualsLib 1850282 / 4343290 |
| Product line / app | **THERMSmart** by **Art Fair Enterprise Ltd**, Hong Kong (iOS app id918109562, Android `hk.com.artfair.weather`, now gone from Google Play) | App Store, HKTDC |
| Device firmware ID | Manufacturer "Bough Tech", model BG532 (from the Device Information service) | our GATT probe |
| Chip | TI CC2540/CC2541 (MAC OUI E0:E5:CF = Texas Instruments), FFF0 service from TI's SimpleBLEPeripheral sample | our GATT probe |

Other versions in the same family use the same app:
- the "THERMSmart Bluetooth Kitchen Thermometer" (sold by JimiX, HK)
- the TS-1063H In/Out Thermometer-Hygrometer *Datalogger*
- the Bel-Art DURAC lab thermometer
- closet and splash-proof loggers

The app has two modes. **"High Temp"/Cooking** is the one for this model. The manual says "This model does not use 'Weather'".

## Specifications

The Rubicson manual and the JimiX listing give these:
- Range: −50 to 300 °C.
- Accuracy: ±1 °C at 0–40 °C, ±2 % above 200 °C, ±2 °C elsewhere.
- Resolution: 0.05 °C, from the raw ÷ 20 encoding.
- Bluetooth: 4.0. No pairing is needed. "Multiple connection with more than one phone in **broadcast mode**" means the advertisements we already read.
- Power: 2×AAA. Hold the button 5 s to turn it off. The display shows "LL" when no probe is plugged in.
- Size: sensor Ø65×30 mm, cord 650 mm, probe 175 mm.

## What the official app does

From the manual, pages 3–5, here is where each feature lives:
- **Alarms (high, low, target) and timer:** run **on the phone**. "Activate Bluetooth and alarm functions on your wireless unit". Presets ("USDA", "Tempura oil", custom) are kept in the app.
- **Name, °C/°F and "Reset All Data":** app settings. Nothing suggests the device stores them.
- **"Choose to light the LED on the sensor":** the only command the app sends to the device. It's a find-my-sensor blink.

So this model has no alarm, logging or settings feature on the device that our app is missing. The one extra is **LED blink**.

## Command protocol (from github.com/heggenu/ble-THERMSmart-Sensor, 2016)

That project is an unofficial Node.js client for THERMSmart sensors. It picks characteristics by index from the FFF0 service. Matched against our GATT probe, which lists them in handle order:

- `[2]` = **FFF3** (read, write) → commands, written without response
- `[3]` = **FFF4** (notify) → responses

This explains why FFF4 stayed silent in our read-only probe: the device only notifies after it receives a command.

| Bytes → FFF3 | Author's description | Status |
|---|---|---|
| `D5` | "Blink the LED" | used in their test code |
| `D2` | "Gets the current temperature and humidity (incl min/max)" → reply on FFF4 | used in their test code |
| `D1 01` | "Gets the current time from the unit" | defined, never used |
| `D3 00` | "Gets the current min/max and from yesterday" | defined, never used |
| `D4 00` | "Gets the last 24 hours? temp" | defined, never used |
| `D1 00` | "Set time" | defined, never used (**changes state**) |
| `D1 FF` | "Reset time" | defined, never used (**changes state**) |

- **The `D1`/`D3`/`D4` commands (clock, history):** these match the *datalogger* models, such as the TS-1063H with "30 days downloadable data, hourly records for the last 7 days". The BBQ model may not support them.
- **Decoding the `D2` reply:** six temperatures, u16 LE, at byte offsets 3, 5, 7, 12, 14, 16. Formula: °C = (raw − 0x3000)/20, which is `((hi-48)<<8 | lo)/20`.
- **Calibration check:** that's the same scale as our advertisement decoder. The offset differs: theirs is 12288, ours is 12302 (fitted to the LCD), a difference of 0.7 °C. That's worth checking against the 49 calibration samples.

## Still unknown

- Whether `D3`/`D4` return anything on this model.
- What each of the six `D2` temperatures means.
- The meaning of advertisement byte 7 (`0x24`).
- The Android APK would answer all of these. It can only be found on third-party APK mirrors, so it wasn't downloaded.

## Advertisement timing (measured 2026-11-26, passive 60 s capture)

- **Packet rate:** about one advertisement every 1–2 s. Windows' scanner delivers them in bursts with gaps of up to about 4 s. Each packet arrives twice, as the advert plus its scan response.
- **Changing temperature:** in the boiling-water test, new values arrived 1–3 s apart.
- **First packet:** arrived about 13 s after the scan started (scanner warm-up).

## TODO (do when someone is at the thermometer)

- [ ] Send `D5` (LED blink) to FFF3. If it works, add a "Find thermometer" button.
- [ ] Send `D2` and decode the six temperatures in the FFF4 reply.
- [ ] Time how fast repeated `D2` polls return new values, compared with the advertisement rate above.
- [ ] Check whether the device stops advertising while connected. In TI's sample firmware it does, which would cut off other phones.
- [ ] Send `D3 00` and `D4 00` to see whether this model stores any history.
- [ ] Check the 12288 vs 12302 offset against `calibration.csv`.

## Safe test order, if we choose to test

Each of these is a single write to FFF3, with FFF4 watched for replies:
1. `D5`: blink the LED (the app's own feature).
2. `D2`: read-type request.
3. `D3 00` and `D4 00`: read-type requests.

Never send `D1 00` or `D1 FF`, which change state, and never send arbitrary bytes.
