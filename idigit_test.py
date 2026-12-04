"""
Test the iDigit A550 / Clas Ohlson A550 ("GS_xxxx") protocol: log in and poll both probes.

Protocol from https://github.com/1v4r/home-assistant/tree/main/A550. Commands go to 6303,
replies come as notifications on 6302; every packet ends with an XOR checksum.

Only these commands are ever sent (enforced in send()):
  A0 request state, A1 request token, AC verify token, AA set clock to now, A4 request probe reading.
Never A9 (start/pause/stop the device's cook).

    .venv\\Scripts\\python idigit_test.py [--address C0:D1:AB:3E:52:1F] [--seconds 60]
"""

import argparse
import asyncio
import datetime as dt
import pathlib
import time

from bleak import BleakClient, BleakScanner

DATA = "00006302-0000-0041-4c50-574953450000"
CTRL = "00006303-0000-0041-4c50-574953450000"
ALLOWED = {0xA0, 0xA1, 0xAC, 0xAA, 0xA4}

LOG = pathlib.Path(__file__).parent / "logs" / f"idigit-test-{dt.datetime.now():%Y%m%d-%H%M%S}.log"
LOG.parent.mkdir(exist_ok=True)
fh = LOG.open("w", encoding="utf-8")


def log(msg: str) -> None:
    line = f"[{dt.datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    fh.write(line + "\n")
    fh.flush()


def xor(data: bytes) -> int:
    v = 0
    for b in data:
        v ^= b
    return v


def pkt(*body: int) -> bytes:
    b = bytes(x & 0xFF for x in body)
    return b + bytes([xor(b)])


def decode_live(p: bytes) -> str:
    battery = p[2] & 0x7F
    probe = (p[3] >> 4) & 0x0F
    status = p[3] & 0x0F
    elapsed = ((p[8] & 0x1C) << 14) | (p[5] << 8) | p[4]
    remaining = ((p[8] & 0xE0) << 11) | (p[7] << 8) | p[6]
    raw = ((p[9] << 2) | (p[8] & 0x03)) - 100
    if raw <= -50:
        temp = "no probe"
    else:
        temp = f"raw {raw}  = {(raw - 32) * 5 / 9:.1f} °C if °F  /  {raw} °C if °C"
    return (f"probe {probe}: {temp}  | battery {battery}%  status {status}  "
            f"elapsed {elapsed}s  remaining {remaining}s")


async def main(address: str, seconds: float) -> None:
    q: asyncio.Queue[bytes] = asyncio.Queue()

    def on_notify(_c, data: bytearray) -> None:
        b = bytes(data)
        ok = len(b) >= 2 and xor(b[:-1]) == b[-1]
        log(f"  <- {b.hex(' ')}{'' if ok else '  (bad checksum)'}")
        q.put_nowait(b)

    async def send(c: BleakClient, p: bytes, what: str) -> None:
        assert p[0] in ALLOWED, f"refusing to send command {p[0]:02X}"
        log(f"-> {p.hex(' ')}   ({what})")
        await c.write_gatt_char(CTRL, p, response=True)

    async def wait_for(cmd: int, timeout: float = 4.0) -> bytes | None:
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                b = await asyncio.wait_for(q.get(), left)
            except asyncio.TimeoutError:
                break
            if b and b[0] == cmd:
                return b
        log(f"  (no {cmd:02X} reply within {timeout}s)")
        return None

    dev = await BleakScanner.find_device_by_address(address, timeout=20)
    if not dev:
        log("Thermometer not found (on? connected to another phone?)")
        return
    async with BleakClient(dev, timeout=30) as c:
        log(f"Connected to {address}")
        await c.start_notify(DATA, on_notify)

        await send(c, pkt(0xA0, 0x04, 0x0F), "request state")
        st = await wait_for(0x80)
        if not st:
            return
        nonce = st[4]
        log(f"  session number {nonce:02X}")

        await send(c, pkt(0xA1, 0x04, nonce), "request token")
        tk = await wait_for(0x81)
        if not tk:
            return
        t = tk[2:8]
        await send(c, pkt(0xAC, 0x0A, t[4], t[3], t[0], t[5], t[1], t[2], nonce), "verify token")
        if not await wait_for(0x8C):
            return

        now = int(time.time()).to_bytes(4, "big")
        await send(c, pkt(0xAA, 0x08, *now, nonce), "set clock to now")
        await wait_for(0x8A)

        end = time.monotonic() + seconds
        while time.monotonic() < end and c.is_connected:
            for probe in (0, 1):
                await send(c, pkt(0xA4, 0x05, probe, nonce), f"read probe {probe}")
                r = await wait_for(0x84, 2.0)
                if r and len(r) >= 12:
                    log("  " + decode_live(r))
            await asyncio.sleep(3)
        log("Done")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--address", default="C0:D1:AB:3E:52:1F")
    ap.add_argument("--seconds", type=float, default=60)
    a = ap.parse_args()
    asyncio.run(main(a.address, a.seconds))
    print(f"Log: {LOG}")
