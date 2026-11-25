"""
Calibration helper: pairs what the thermometer's display shows with the raw
value it broadcasts, so the raw -> degC formula can be fitted.

Run it, then whenever you read the display, type the temperature and press
Enter (e.g. "87" or "87.5"). Type "q" to finish. Pairs go to calibration.csv.

Tip: put probe 1 in a mug of just-boiled water and let it cool. Enter a
reading every few degrees for a good spread of points.

Usage:
    .venv\\Scripts\\python calibrate.py [--address E0:E5:CF:79:BB:67]
"""

import argparse
import asyncio
import csv
import datetime as dt
import pathlib
import threading

from bleak import BleakScanner

CSV_PATH = pathlib.Path(__file__).parent / "calibration.csv"


def parse(data: bytes) -> dict:
    p = data[6:]
    w = [int.from_bytes(p[i:i + 2], "little") for i in range(2, 8, 2)]
    return {"b0": p[0], "b1": p[1], "slot1": w[0], "slot2": w[1], "slot3": w[2]}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", default="E0:E5:CF:79:BB:67")
    args = ap.parse_args()

    latest: dict = {}
    loop = asyncio.get_running_loop()
    done = asyncio.Event()
    entries: asyncio.Queue[str] = asyncio.Queue()

    def cb(dev, adv):
        if dev.address.lower() != args.address.lower():
            return
        data = adv.manufacturer_data.get(0x4842)
        if data and len(data) >= 14:
            new = parse(bytes(data))
            if new != latest:
                latest.clear()
                latest.update(new, t=dt.datetime.now())
                print(f"  raw slot1=0x{new['slot1']:04X} ({new['slot1']})  "
                      f"slot2=0x{new['slot2']:04X}  slot3=0x{new['slot3']:04X}  b0={new['b0']}")

    def reader():
        while True:
            try:
                line = input()
            except EOFError:
                line = "q"
            loop.call_soon_threadsafe(entries.put_nowait, line.strip())
            if line.strip().lower() == "q":
                return

    new_file = not CSV_PATH.exists()
    with CSV_PATH.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new_file:
            w.writerow(["time", "display_c", "slot1_raw", "slot2_raw", "slot3_raw", "b0", "b1"])
        print("Type the display temperature + Enter whenever you read it. 'q' to quit.\n")
        threading.Thread(target=reader, daemon=True).start()
        async with BleakScanner(cb):
            while not done.is_set():
                line = await entries.get()
                if line.lower() == "q":
                    break
                try:
                    temp = float(line.replace(",", "."))
                except ValueError:
                    print("  (enter a number, or q)")
                    continue
                if not latest:
                    print("  no data from the thermometer yet, try again in a moment")
                    continue
                age = (dt.datetime.now() - latest["t"]).total_seconds()
                w.writerow([dt.datetime.now().isoformat(timespec="seconds"), temp,
                            latest["slot1"], latest["slot2"], latest["slot3"], latest["b0"], latest["b1"]])
                fh.flush()
                print(f"  saved: {temp} C <-> raw {latest['slot1']} (0x{latest['slot1']:04X}, {age:.0f}s old)")
    print(f"Saved to {CSV_PATH}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
