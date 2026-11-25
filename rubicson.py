"""
Protocol decoder + listener for the Rubicson Smart BBQ Thermometer (Art. 48421),
advertising as "THERMSmart-Sensor".

No connection is needed: the device broadcasts its readings in the BLE
advertisement's manufacturer data (company id 0x4842), 14 bytes:

    offset  size  meaning
    0       6     device MAC address, reversed
    6       1     battery level in % (assumed: dropped 71 -> 70 during testing)
    7       1     unknown, constant 0x24 so far
    8       2     probe temperature, current   (uint16 little-endian)
    10      2     probe temperature, max since power-on (uint16 LE)
    12      2     probe temperature, min since power-on (uint16 LE)

    0xE100 in current (and min) means no probe is plugged in. Min stays 0xE100
    after re-plugging until power-cycled; power-cycling resets max and min.

Temperature encoding (fitted from 48 display readings, 6-98 C, error < 0.5 C):

    degC = (raw - 12302) / 20

Run directly for a simple console readout:
    .venv\\Scripts\\python rubicson.py
"""

from __future__ import annotations

import asyncio
import datetime as dt
from dataclasses import dataclass
from typing import Callable

from bleak import BleakScanner

COMPANY_ID = 0x4842
DEVICE_NAME_HINT = "thermsmart"
RAW_ZERO_C = 12302
RAW_PER_C = 20.0
RAW_NO_PROBE = 0xE100  # sent in current/min when the probe is unplugged


def raw_to_celsius(raw: int) -> float | None:
    if raw == RAW_NO_PROBE:
        return None
    t = (raw - RAW_ZERO_C) / RAW_PER_C
    # Outside the probe's physical range: treat as no/invalid probe.
    if t < -60 or t > 400:
        return None
    return round(t, 1)


@dataclass
class Reading:
    address: str
    time: dt.datetime
    rssi: int
    battery: int
    flags: int
    probe_connected: bool
    current: float | None
    maximum: float | None
    minimum: float | None
    raw: bytes


def decode(address: str, rssi: int, data: bytes) -> Reading | None:
    if len(data) < 14:
        return None
    u16 = lambda i: int.from_bytes(data[i:i + 2], "little")  # noqa: E731
    return Reading(
        address=address,
        time=dt.datetime.now(),
        rssi=rssi,
        battery=data[6],
        flags=data[7],
        probe_connected=u16(8) != RAW_NO_PROBE,
        current=raw_to_celsius(u16(8)),
        maximum=raw_to_celsius(u16(10)),
        minimum=raw_to_celsius(u16(12)),
        raw=data,
    )


async def listen(on_reading: Callable[[Reading], None], address: str | None = None,
                 stop: asyncio.Event | None = None) -> None:
    """Scan continuously and call on_reading for every advertisement from the thermometer."""

    def cb(dev, adv):
        if address:
            if dev.address.lower() != address.lower():
                return
        else:
            name = (adv.local_name or dev.name or "").lower()
            if DEVICE_NAME_HINT not in name and COMPANY_ID not in adv.manufacturer_data:
                return
        data = adv.manufacturer_data.get(COMPANY_ID)
        if data is None:
            return
        r = decode(dev.address, adv.rssi, bytes(data))
        if r:
            on_reading(r)

    stop = stop or asyncio.Event()
    async with BleakScanner(cb):
        await stop.wait()


if __name__ == "__main__":
    last = {}

    def show(r: Reading) -> None:
        key = (r.current, r.maximum, r.minimum, r.battery)
        if last.get(r.address) == key:
            return
        last[r.address] = key
        fmt = lambda v: "  --  " if v is None else f"{v:5.1f}C"  # noqa: E731
        probe = fmt(r.current) if r.probe_connected else "NO PROBE"
        print(f"[{r.time:%H:%M:%S}] {r.address}  probe {probe}  "
              f"max {fmt(r.maximum)}  min {fmt(r.minimum)}  battery {r.battery}%  rssi {r.rssi}")

    print("Listening for THERMSmart-Sensor (Ctrl+C to stop)...")
    try:
        asyncio.run(listen(show))
    except KeyboardInterrupt:
        pass
