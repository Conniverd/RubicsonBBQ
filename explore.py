"""
BLE explorer for the Rubicson Smart BBQ Thermometer (Art. No. 48421),
which advertises as "THERMSmart-senor".

The protocol is undocumented, so this script:
  1. Scans for the device (by name, or by --address).
  2. Prints advertisement data (manufacturer / service data can hold temps).
  3. Connects and dumps every GATT service, characteristic and descriptor.
  4. Reads every readable characteristic.
  5. Optionally tries known BBQ-thermometer handshakes (iBBQ etc).
  6. Subscribes to every notify/indicate characteristic and logs raw bytes,
     so we can work out the packet format by heating/cooling a probe.

Everything is also written to logs/explore-<timestamp>.log.

Usage:
    .venv\\Scripts\\python explore.py                 # scan + explore
    .venv\\Scripts\\python explore.py --scan-only     # just list nearby devices
    .venv\\Scripts\\python explore.py --listen 300    # listen 5 min for notifications
    .venv\\Scripts\\python explore.py --address AA:BB:CC:DD:EE:FF
"""

import argparse
import asyncio
import datetime as dt
import pathlib
import sys

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic

NAME_HINTS = ("thermsmart", "senor", "sensor", "bbq", "grill")

LOG_DIR = pathlib.Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = LOG_DIR / f"explore-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
_log_fh = LOG_FILE.open("w", encoding="utf-8")


def log(msg: str = "") -> None:
    line = f"[{dt.datetime.now():%H:%M:%S.%f}"[:-3] + f"] {msg}" if msg else ""
    print(line)
    _log_fh.write(line + "\n")
    _log_fh.flush()


def hexdump(data: bytes) -> str:
    hx = data.hex(" ")
    asc = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    return f"{hx}  |{asc}|  (len={len(data)})"


def guess_temps(data: bytes) -> str:
    """Show a few common interpretations to speed up decoding."""
    out = []
    if len(data) >= 2:
        le = [int.from_bytes(data[i:i + 2], "little", signed=True) for i in range(0, len(data) - 1, 2)]
        be = [int.from_bytes(data[i:i + 2], "big", signed=True) for i in range(0, len(data) - 1, 2)]
        out.append("u16le/10=" + ",".join(f"{v / 10:.1f}" for v in le))
        out.append("u16be/10=" + ",".join(f"{v / 10:.1f}" for v in be))
    return "  ".join(out)


# --- Known handshakes from similar Chinese BBQ thermometers --------------------
# iBBQ protocol (Inkbird / many white-label units): service 0xFFF0
IBBQ_LOGIN_CHAR = "0000fff2-0000-1000-8000-00805f9b34fb"
IBBQ_SETTINGS_CHAR = "0000fff5-0000-1000-8000-00805f9b34fb"
IBBQ_LOGIN_KEY = bytes([0x21, 0x07, 0x06, 0x05, 0x04, 0x03, 0x02, 0x01,
                        0xB8, 0x22, 0x00, 0x00, 0x00, 0x00, 0x00])
IBBQ_ENABLE_REALTIME = bytes([0x0B, 0x01, 0x00, 0x00, 0x00, 0x00])
IBBQ_UNIT_CELSIUS = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x00])


async def scan(timeout: float):
    log(f"Scanning for {timeout:.0f}s ...")
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    rows = sorted(found.values(), key=lambda t: t[1].rssi, reverse=True)
    for dev, adv in rows:
        name = adv.local_name or dev.name or ""
        log(f"  {dev.address}  rssi={adv.rssi:4d}  name={name!r}")
    return found


def describe_adv(dev, adv) -> None:
    log(f"Device: {dev.address}  name={adv.local_name or dev.name!r}  rssi={adv.rssi}")
    if adv.service_uuids:
        log(f"  advertised services: {adv.service_uuids}")
    for cid, data in adv.manufacturer_data.items():
        log(f"  manufacturer 0x{cid:04X}: {hexdump(data)}")
    for uuid, data in adv.service_data.items():
        log(f"  service data {uuid}: {hexdump(data)}")
    if adv.tx_power is not None:
        log(f"  tx power: {adv.tx_power}")


async def find_target(address: str | None, timeout: float):
    found = await scan(timeout)
    for dev, adv in found.values():
        name = (adv.local_name or dev.name or "").lower()
        if address and dev.address.lower() == address.lower():
            return dev, adv
        if not address and any(h in name for h in NAME_HINTS):
            return dev, adv
    return None, None


async def try_known_handshakes(client: BleakClient) -> None:
    uuids = {c.uuid.lower() for s in client.services for c in s.characteristics}
    if IBBQ_LOGIN_CHAR in uuids:
        log("Found iBBQ-style FFF2 characteristic: trying iBBQ login + realtime enable")
        try:
            await client.write_gatt_char(IBBQ_LOGIN_CHAR, IBBQ_LOGIN_KEY, response=True)
            log("  login key written")
        except Exception as e:  # noqa: BLE001
            log(f"  login write failed: {e!r}")
        if IBBQ_SETTINGS_CHAR in uuids:
            for label, payload in (("celsius", IBBQ_UNIT_CELSIUS), ("realtime on", IBBQ_ENABLE_REALTIME)):
                try:
                    await client.write_gatt_char(IBBQ_SETTINGS_CHAR, payload, response=False)
                    log(f"  wrote {label}: {payload.hex(' ')}")
                except Exception as e:  # noqa: BLE001
                    log(f"  {label} write failed: {e!r}")
    else:
        log("No known handshake characteristic found (that's fine: notifications may just work).")


async def explore(dev, listen_seconds: float, handshake: bool, connect_timeout: float = 40.0) -> None:
    log(f"Connecting to {dev.address} ...")
    async with BleakClient(dev, timeout=connect_timeout) as client:
        log(f"Connected: {client.is_connected}")
        log("")
        log("=" * 70)
        log("GATT TABLE")
        log("=" * 70)

        notify_chars: list[BleakGATTCharacteristic] = []
        for service in client.services:
            log(f"[Service] {service.uuid}  ({service.description})")
            for char in service.characteristics:
                props = ",".join(char.properties)
                log(f"  [Char] {char.uuid}  handle=0x{char.handle:04X}  props={props}  ({char.description})")
                if "read" in char.properties:
                    try:
                        val = await client.read_gatt_char(char)
                        log(f"         value: {hexdump(bytes(val))}")
                    except Exception as e:  # noqa: BLE001
                        log(f"         read failed: {e!r}")
                if "notify" in char.properties or "indicate" in char.properties:
                    notify_chars.append(char)
                for desc in char.descriptors:
                    try:
                        dval = await client.read_gatt_descriptor(desc.handle)
                        log(f"    [Desc] {desc.uuid}  value: {hexdump(bytes(dval))}")
                    except Exception as e:  # noqa: BLE001
                        log(f"    [Desc] {desc.uuid}  read failed: {e!r}")
        log("")

        def make_handler(char: BleakGATTCharacteristic):
            short = char.uuid[4:8]

            def handler(_c, data: bytearray) -> None:
                b = bytes(data)
                log(f"NOTIFY {short}: {hexdump(b)}")
                log(f"            {guess_temps(b)}")

            return handler

        for char in notify_chars:
            try:
                await client.start_notify(char, make_handler(char))
                log(f"Subscribed to {char.uuid}")
            except Exception as e:  # noqa: BLE001
                log(f"Subscribe to {char.uuid} failed: {e!r}")

        if handshake:
            await try_known_handshakes(client)

        log("")
        log(f"Listening for notifications for {listen_seconds:.0f}s "
            "(warm a probe in your hand / hot water to see values change; Ctrl+C to stop)")
        try:
            await asyncio.sleep(listen_seconds)
        except asyncio.CancelledError:
            pass
        log("Done.")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--address", help="Connect to this MAC address instead of matching by name")
    ap.add_argument("--scan-time", type=float, default=10.0)
    ap.add_argument("--listen", type=float, default=120.0, help="Seconds to listen for notifications")
    ap.add_argument("--scan-only", action="store_true")
    ap.add_argument("--connect-timeout", type=float, default=40.0)
    ap.add_argument("--no-handshake", action="store_true", help="Don't try known iBBQ-style handshakes")
    args = ap.parse_args()

    log(f"Logging to {LOG_FILE}")
    if args.scan_only:
        await scan(args.scan_time)
        return 0

    dev, adv = await find_target(args.address, args.scan_time)
    if dev is None:
        log("Thermometer not found. Make sure it's switched on, not connected to the phone app, and close by.")
        log("Tip: run with --scan-only to see all devices, then use --address.")
        return 1

    log("")
    describe_adv(dev, adv)
    log("")
    await explore(dev, args.listen, handshake=not args.no_handshake, connect_timeout=args.connect_timeout)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        log("Interrupted.")
