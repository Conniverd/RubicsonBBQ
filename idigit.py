"""
iDigit A550 / Clas Ohlson A550 two-probe Bluetooth thermometer (Bluetooth name "GS_xxxx").

Unlike the Rubicson (which broadcasts its readings), this one must be connected to and
asked: commands go to characteristic 6303, replies arrive as notifications on 6302, and
every packet ends with an XOR of its other bytes. Protocol from
https://github.com/1v4r/home-assistant/tree/main/A550, confirmed against our unit.

Log-in: A0 (state, gives a session number) -> A1 (token) -> AC (token echoed back,
reordered) -> AA (set clock). Then A4 <probe> returns 84 (live reading) or FF (no probe).

Only those five commands are ever sent (enforced in _send). Never A9, which starts,
pauses or stops the device's own cook. The device beeps when something connects, so the
worker keeps one connection open and polls, instead of reconnecting for every reading.
"""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

from bleak import BleakClient, BleakScanner

NAME_PREFIX = "GS_"
SERVICE = "00006301-0000-0041-4c50-574953450000"
DATA = "00006302-0000-0041-4c50-574953450000"
CTRL = "00006303-0000-0041-4c50-574953450000"
ALLOWED_COMMANDS = {0xA0, 0xA1, 0xAC, 0xAA, 0xA4}
PROBES = 2


@dataclass
class ProbeReading:
    probe: int               # 0 or 1
    temp_c: float | None     # None when no probe is plugged in
    battery: int | None
    time: float              # time.time()


def xor(data: bytes) -> int:
    v = 0
    for b in data:
        v ^= b
    return v


def packet(*body: int) -> bytes:
    b = bytes(x & 0xFF for x in body)
    return b + bytes([xor(b)])


def checksum_ok(p: bytes) -> bool:
    return len(p) >= 2 and xor(p[:-1]) == p[-1]


def parse_reading(p: bytes) -> ProbeReading | None:
    """Decode an 84 (live status) or FF (probe missing) reply."""
    if not checksum_ok(p):
        return None
    if p[0] == 0x84 and len(p) >= 12:
        battery = p[2] & 0x7F
        probe = (p[3] >> 4) & 0x0F
        raw = ((p[9] << 2) | (p[8] & 0x03)) - 100  # whole degrees Fahrenheit
        temp = None if raw <= -50 else round((raw - 32) * 5 / 9, 1) + 0.0
        return ProbeReading(probe, temp, battery, time.time())
    if p[0] == 0xFF and len(p) >= 7:
        return ProbeReading((p[5] & 0xF0) >> 4, None, None, time.time())
    return None


class IDigitWorker(threading.Thread):
    """Keeps a connection to the iDigit and polls both probes.

    Puts on the queue:
      ("idigit", "status", text, address_or_None)  -- "searching", "connecting", "connected", "lost"
      ("idigit", "reading", ProbeReading)
    """

    POLL_S = 2.0
    RETRY_S = 5.0
    REPLY_TIMEOUT_S = 3.0
    SILENT_LIMIT_S = 30.0   # no reply this long: drop the connection and start over

    def __init__(self, out: queue.Queue, address: str | None = None,
                 log: Callable[[str], None] | None = None):
        super().__init__(daemon=True)
        self.out = out
        self.address = address          # pinned after the first successful connection
        self.enabled = True
        self._quit = False
        self._log = log or (lambda _m: None)
        self.loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._last_ok = time.monotonic()
        self._misses = 0                 # searches in a row that didn't find it (logged once, not every time)
        self._missing_since: float | None = None

    # ---------------------------------------------------------------- control (any thread)
    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self._poke()

    def stop(self) -> None:
        self._quit = True
        self._poke()

    def _poke(self) -> None:
        if self.loop and self._wake:
            self.loop.call_soon_threadsafe(self._wake.set)

    # ---------------------------------------------------------------- worker thread
    def run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._wake = asyncio.Event()
        self.loop.run_until_complete(self._main())

    async def _sleep(self, seconds: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    def _status(self, text: str) -> None:
        self.out.put(("idigit", "status", text, self.address))

    async def _main(self) -> None:
        while not self._quit:
            if not self.enabled:
                await self._sleep(3600)
                continue
            self._last_ok = time.monotonic()
            task = asyncio.ensure_future(self._session())
            # Watchdog: a hung connect/disconnect in the Windows stack must never block us.
            while not task.done() and self.enabled and not self._quit:
                await self._sleep(1)
                if time.monotonic() - self._last_ok > self.SILENT_LIMIT_S + 15:
                    self._log("idigit: no progress, abandoning the connection")
                    break
            if not task.done():
                if not self.enabled:
                    self._log("idigit: turned off, letting go of the thermometer")
                task.cancel()
                await asyncio.wait({task}, timeout=5)
            try:
                if task.done() and not task.cancelled():
                    task.result()
            except Exception as e:  # noqa: BLE001
                self._log(f"idigit: {type(e).__name__}: {e}")
            if self.enabled and not self._quit:
                self._status("lost" if self.address else "searching")
                await self._sleep(self.RETRY_S)

    async def _find(self):
        if self.address:
            dev = await BleakScanner.find_device_by_address(self.address, timeout=15)
        else:
            dev = await BleakScanner.find_device_by_filter(
                lambda d, a: (a.local_name or d.name or "").startswith(NAME_PREFIX), timeout=15)
        if dev is None:
            self._misses += 1
            if self._misses == 1:
                self._missing_since = time.monotonic()
                self._log(f"idigit: not found ({self.address or 'no GS_ device'} isn't advertising: "
                          "off, asleep, out of range, or connected to something else)")
            elif self._misses % 60 == 0:  # roughly every 20 minutes
                self._log(f"idigit: still not found after {self._minutes_missing()} min")
        elif self._misses:
            self._log(f"idigit: found again after {self._minutes_missing()} min ({self._misses} searches)")
            self._misses = 0
        return dev

    def _minutes_missing(self) -> int:
        return round((time.monotonic() - (self._missing_since or time.monotonic())) / 60)

    async def _session(self) -> None:
        self._status("searching" if not self.address else "connecting")
        dev = await self._find()
        if dev is None:
            return
        self._status("connecting")
        q: asyncio.Queue[bytes] = asyncio.Queue()
        async with BleakClient(dev, timeout=20) as c:
            await c.start_notify(DATA, lambda _ch, d: q.put_nowait(bytes(d)))
            nonce = await self._log_in(c, q)
            self.address = dev.address
            self._last_ok = time.monotonic()
            self._log(f"idigit: connected to {dev.address} ({dev.name})")
            self._status("connected")
            since = time.monotonic()
            while self.enabled and not self._quit and c.is_connected:
                for probe in range(PROBES):
                    await self._send(c, packet(0xA4, 0x05, probe, nonce))
                    r = await self._reply(q, lambda p: p[0] in (0x84, 0xFF))
                    if r is not None:
                        reading = parse_reading(r)
                        if reading is not None:
                            self._last_ok = time.monotonic()
                            self.out.put(("idigit", "reading", reading))
                if time.monotonic() - self._last_ok > self.SILENT_LIMIT_S:
                    self._log("idigit: no replies, reconnecting")
                    return
                await self._sleep(self.POLL_S)
            held = f"after {(time.monotonic() - since) / 60:.0f} min"
            if not c.is_connected:
                self._log(f"idigit: connection lost {held} (the thermometer dropped it)")
            else:
                self._log(f"idigit: disconnecting {held} ({'turned off' if not self.enabled else 'app closing'})")

    async def _log_in(self, c: BleakClient, q: asyncio.Queue) -> int:
        await self._send(c, packet(0xA0, 0x04, 0x0F))
        st = await self._reply(q, lambda p: p[0] == 0x80 and len(p) >= 6, required=True)
        nonce = st[4]
        await self._send(c, packet(0xA1, 0x04, nonce))
        tk = await self._reply(q, lambda p: p[0] == 0x81 and len(p) >= 10, required=True)
        t = tk[2:8]
        await self._send(c, packet(0xAC, 0x0A, t[4], t[3], t[0], t[5], t[1], t[2], nonce))
        await self._reply(q, lambda p: p[0] == 0x8C, required=True)
        now = int(time.time()).to_bytes(4, "big")
        await self._send(c, packet(0xAA, 0x08, *now, nonce))
        await self._reply(q, lambda p: p[0] == 0x8A)
        return nonce

    @staticmethod
    async def _send(c: BleakClient, p: bytes) -> None:
        if p[0] not in ALLOWED_COMMANDS:
            raise ValueError(f"refusing to send command {p[0]:02X}")
        await c.write_gatt_char(CTRL, p, response=True)

    async def _reply(self, q: asyncio.Queue, match, required: bool = False) -> bytes | None:
        end = time.monotonic() + self.REPLY_TIMEOUT_S
        while (left := end - time.monotonic()) > 0:
            try:
                p = await asyncio.wait_for(q.get(), left)
            except asyncio.TimeoutError:
                break
            if p and checksum_ok(p) and match(p):
                return p
        if required:
            raise TimeoutError("no reply from the thermometer during log-in")
        return None
