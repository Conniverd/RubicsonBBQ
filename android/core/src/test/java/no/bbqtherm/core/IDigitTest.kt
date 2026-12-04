package no.bbqtherm.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Packets captured from our iDigit A550 (logs/idigit-test-20261204-235743.log). */
class IDigitTest {
    private fun hex(s: String) = s.split(" ").map { it.toInt(16).toByte() }.toByteArray()

    @Test fun builtPacketsMatchTheCapture() {
        assertArrayEquals(hex("a0 04 0f ab"), IDigitProtocol.requestState())
        assertArrayEquals(hex("a1 04 f0 55"), IDigitProtocol.requestToken(0xF0))
        // token reply 81 0a d1 1f c0 3e 52 ab f0 b2 -> verify ac 0a 52 3e d1 ab 1f c0 f0 9f
        val token = hex("d1 1f c0 3e 52 ab")
        assertArrayEquals(hex("ac 0a 52 3e d1 ab 1f c0 f0 9f"), IDigitProtocol.verifyToken(token, 0xF0))
        assertArrayEquals(hex("aa 08 6b 13 45 71 f0 1e"), IDigitProtocol.setClock(0x6b134571, 0xF0))
        assertArrayEquals(hex("a4 05 00 f0 51"), IDigitProtocol.readProbe(0, 0xF0))
        assertArrayEquals(hex("a4 05 01 f0 50"), IDigitProtocol.readProbe(1, 0xF0))
    }

    @Test fun onlyLogInAndReadCommandsAreAllowed() {
        assertTrue(0xA9 !in IDigitProtocol.ALLOWED)  // start/pause/stop the device's cook
        assertEquals(setOf(0xA0, 0xA1, 0xAC, 0xAA, 0xA4), IDigitProtocol.ALLOWED)
    }

    @Test fun liveReadingIsFahrenheitConvertedToCelsius() {
        // 84 0c 64 02 ... 02 2b f0 37 -> probe 0, battery 100 %, 74 °F (LCD showed 23 °C)
        val r = IDigitProtocol.parseReading(hex("84 0c 64 02 00 00 00 00 02 2b f0 37"))!!
        assertEquals(0, r.probe)
        assertEquals(100, r.battery)
        assertEquals(23.3, r.tempC!!, 0.001)
        val r1 = IDigitProtocol.parseReading(hex("84 0c 64 12 00 00 00 00 02 2b f0 27"))!!
        assertEquals(1, r1.probe)
    }

    @Test fun badChecksumIsIgnored() {
        assertNull(IDigitProtocol.parseReading(hex("84 0c 64 02 00 00 00 00 02 2b f0 38")))
    }
}
