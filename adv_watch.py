"""
Passively watch the thermometer's BLE advertisements (no connection needed).

The device puts 14 bytes of manufacturer data (company id 0x4842) in every
advertisement: 6 bytes MAC (reversed) + 8 bytes that appear to carry the
probe readings. This logs every change so the format can be decoded.

Usage:
    .venv\\Scripts\\python adv_watch.py [--seconds 120] [--address E0:E5:CF:79:BB:67]
"""

import argparse
import asyncio
import datetime as dt
import pathlib

from bleak import BleakScanner

LOG_DIR = pathlib.Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--address", default=None)
    ap.add_argument("--all", action="store_true", help="Log every advert, not just changes")
    args = ap.parse_args()

    log_path = LOG_DIR / f"adv-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
    fh = log_path.open("w", encoding="utf-8")
    last: dict[str, bytes] = {}
    print(f"Logging to {log_path}")

    def cb(dev, adv):
        name = adv.local_name or dev.name or ""
        if args.address:
            if dev.address.lower() != args.address.lower():
                return
        elif "thermsmart" not in name.lower():
            return
        for cid, data in adv.manufacturer_data.items():
            key = f"{dev.address}/{cid:04X}"
            data = bytes(data)
            if not args.all and last.get(key) == data:
                continue
            last[key] = data
            payload = data[6:]
            words = [int.from_bytes(payload[i:i + 2], "little") for i in range(0, len(payload) - 1, 2)]
            line = (f"[{dt.datetime.now():%H:%M:%S}] rssi={adv.rssi:4d} cid=0x{cid:04X} "
                    f"payload={payload.hex(' ')}  u16le={[f'0x{w:04X}' for w in words]}")
            print(line)
            fh.write(line + "\n")
            fh.flush()

    async with BleakScanner(cb):
        await asyncio.sleep(args.seconds)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
