package no.bbqtherm.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ThermoTest {
    private fun hex(s: String) = s.chunked(2).map { it.toInt(16).toByte() }.toByteArray()

    @Test
    fun decodesRealPacketFromSessionLog() {
        // logs/session-20261125-182034.csv: probe 12.6, device max 24.2, device min 12.3, battery 70
        val r = Thermo.decode("E0:E5:CF:79:BB:67", -72, hex("67bb79cfe5e046240a31f2310431"))!!
        assertEquals(12.6, r.current!!, 1e-9)
        assertEquals(24.2, r.maximum!!, 1e-9)
        assertEquals(12.3, r.minimum!!, 1e-9)
        assertEquals(70, r.battery)
        assertTrue(r.probeConnected)
    }

    @Test
    fun boilingPacket() {
        val r = Thermo.decode("x", -70, hex("67bb79cfe5e0462494379b370431"))!!
        assertEquals(96.3, r.current!!, 1e-9)
        assertEquals(96.7, r.maximum!!, 1e-9)
    }

    @Test
    fun noProbe() {
        val r = Thermo.decode("x", -70, hex("67bb79cfe5e0462400e19b3700e1"))!!
        assertFalse(r.probeConnected)
        assertNull(r.current)
        assertNull(r.minimum)
    }

    @Test
    fun calibrationMatchesWindowsApp() {
        // gain 1.01705, offset -0.23: raw 75.2 -> 76.3 (session CSV row 18:24:34)
        assertEquals(76.25, Calibration(1.01705, -0.23).apply(75.2)!!, 1e-9)  // shown as 76.3
    }

    @Test
    fun shortPacketIgnored() = assertNull(Thermo.decode("x", 0, ByteArray(8)))
}
