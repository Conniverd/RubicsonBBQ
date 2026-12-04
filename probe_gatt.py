"""
Read-only exploration of the thermometer's GATT services.

Connects, reads every readable characteristic and descriptor, subscribes to
every notify/indicate characteristic, and re-reads every readable
characteristic periodically to spot changes. Never writes characteristic values
(subscribing only enables notifications, which is standard and reversible).

    .venv\\Scripts\\python probe_gatt.py [--seconds 120]
"""

import argparse
import asyncio
import datetime as dt
import pathlib

from bleak import BleakClient, BleakScanner

RUBICSON = "E0:E5:CF:79:BB:67"
LOG = pathlib.Path(__file__).parent / "logs" / f"gatt-probe-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
LOG.parent.mkdir(exist_ok=True)
fh = LOG.open("w", encoding="utf-8")


def log(msg: str) -> None:
    line = f"[{dt.datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    fh.write(line + "\n")
    fh.flush()


def show(b: bytes) -> str:
    txt = "".join(chr(x) if 32 <= x < 127 else "." for x in b)
    return f"{b.hex(' ')}  |{txt}|  (len {len(b)})"


async def main(seconds: float, address: str, every: float) -> None:
    dev = await BleakScanner.find_device_by_address(address, timeout=20)
    if not dev:
        log("Thermometer not found (is it on? is another app connected to it?)")
        return
    for attempt in range(1, 4):
        try:
            async with BleakClient(dev, timeout=30, winrt=dict(use_cached_services=False)) as c:
                log(f"Connected (attempt {attempt}), MTU {c.mtu_size}")
                for s in c.services:
                    log(f"[Service] {s.uuid}")
                    for ch in s.characteristics:
                        log(f"  [Char] {ch.uuid[4:8]} handle 0x{ch.handle:04X} props={','.join(ch.properties)}")
                        if "read" in ch.properties:
                            try:
                                log(f"         value: {show(bytes(await c.read_gatt_char(ch)))}")
                            except Exception as e:  # noqa: BLE001
                                log(f"         read failed: {e}")
                        for d in ch.descriptors:
                            try:
                                log(f"    [Desc] {d.uuid[4:8]}: {show(bytes(await c.read_gatt_descriptor(d.handle)))}")
                            except Exception as e:  # noqa: BLE001
                                log(f"    [Desc] {d.uuid[4:8]}: read failed: {e}")

                def handler(name):
                    return lambda _ch, data: log(f"NOTIFY {name}: {show(bytes(data))}")

                for s in c.services:
                    for ch in s.characteristics:
                        if {"notify", "indicate"} & set(ch.properties):
                            try:
                                await c.start_notify(ch, handler(ch.uuid[4:8]))
                                log(f"Subscribed to {ch.uuid[4:8]}")
                            except Exception as e:  # noqa: BLE001
                                log(f"Subscribe {ch.uuid[4:8]} failed: {e}")

                last: dict[str, bytes | str] = {}
                end = asyncio.get_running_loop().time() + seconds
                while asyncio.get_running_loop().time() < end and c.is_connected:
                    readable = [ch for s in c.services for ch in s.characteristics if "read" in ch.properties]
                    for ch in readable:
                        u = f"{ch.uuid[4:8]}@{ch.handle:04X}"
                        try:
                            v: bytes | str = bytes(await c.read_gatt_char(ch))
                        except Exception as e:  # noqa: BLE001
                            v = f"error: {e}"
                        if last.get(u) != v:
                            log(f"READ {u}: {show(v) if isinstance(v, bytes) else v}")
                            last[u] = v
                    await asyncio.sleep(every)
                log(f"Done. Still connected: {c.is_connected}")
                return
        except Exception as e:  # noqa: BLE001
            log(f"Attempt {attempt} failed: {type(e).__name__}: {e}")
            await asyncio.sleep(3)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--address", default=RUBICSON)
    ap.add_argument("--every", type=float, default=10, help="seconds between re-reads")
    a = ap.parse_args()
    asyncio.run(main(a.seconds, a.address, a.every))
    print(f"Log: {LOG}")
