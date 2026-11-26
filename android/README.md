# BBQ Thermometer for Android and Pixel Watch

These are native Kotlin and Jetpack Compose apps for the Rubicson 48421 / THERMSmart-Sensor.
They work like the Windows app: they listen to the thermometer's Bluetooth broadcasts, with no pairing and no connection. Nothing is ever written to the device.

| Module | What it is |
|---|---|
| `core/` | Decoder (same as `rubicson.py`), settings, shared state, BLE scanner, background service with notifications and the alarm |
| `phone/` | Phone app: big temperature ring, target and presets, alarm, session and since-power-on max/min, rate/ETA, graph, calibration |
| `wear/` | Standalone Pixel Watch app. The watch listens to the thermometer itself and works without the phone. Shows the temperature ring, target −/+, alarm buzz and max/min, and adds an Ongoing Activity so the temperature appears on the watch face |

Both apps keep running in the background as a foreground service with a "live temperature" notification. When the target is reached they buzz and ring every 15 s until you press **Silence**. Stop monitoring from the app or from the notification's **Stop** button.

## Build

You need JDK 17 and the Android SDK, both already installed on this PC. `local.properties` points at the SDK.

```
cd android
gradlew assembleDebug          # phone\build\outputs\apk\debug\phone-debug.apk
                               # wear\build\outputs\apk\debug\wear-debug.apk
gradlew :core:testDebugUnitTest
```

## Install on the phone

1. Turn on developer mode: Settings → About phone → tap **Build number** 7 times.
2. Turn on **USB debugging**: Settings → System → Developer options.
3. Connect the phone by USB and accept the prompt on the phone.
4. Install:
   ```
   %LOCALAPPDATA%\Android\Sdk\platform-tools\adb install -r phone\build\outputs\apk\debug\phone-debug.apk
   ```

## Install on the Pixel Watch

The watch has no USB, so install over Wi-Fi. The watch and the PC must be on the same network.

1. On the watch, turn on developer mode: Settings → System → About → Versions → tap **Build number** 7 times.
2. Settings → Developer options: turn on **ADB debugging** and **Wireless debugging**.
3. In Wireless debugging, tap **Pair new device**. Note the IP:port and the 6-digit code, then:
   ```
   adb pair <ip>:<pair-port> <code>
   adb connect <ip>:<port shown on the Wireless debugging screen>
   adb -s <ip>:<port> install -r wear\build\outputs\apk\debug\wear-debug.apk
   ```
4. Open **BBQ Thermo** on the watch and allow Nearby devices and Notifications.

## Notes

- **Permissions:** both apps ask for Nearby devices and Notifications. On Android 12 and newer, Bluetooth scanning is declared as never used for location, so no Location permission is needed. Android 11 and older also ask for Location, because those versions require it for any Bluetooth scan.
- **Which thermometer:** the first thermometer heard is remembered, so a neighbour's THERMSmart won't mix in.
- **Calibration:** use the Windows app's two-point ice/boiling calibration, then copy its gain and offset into the phone's **Calibrate** dialog. The dialog also has a one-point "match a reference thermometer" option.
- **Watch battery:** the watch scans in a balanced, lower-power mode and still gets a reading every few seconds. Stop monitoring when you're done.
- **Signing:** release builds are currently signed with the debug key, which is fine for side-loading. Publishing to Google Play would need a real key.
