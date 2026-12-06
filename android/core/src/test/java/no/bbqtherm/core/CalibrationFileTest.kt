package no.bbqtherm.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CalibrationFileTest {
    @Test
    fun roundTrip() {
        val cals = mapOf(ProbeId.RUB to Calibration(1.0, -0.5), ProbeId.ID1 to Calibration(1.0123, 0.31),
            ProbeId.ID2 to Calibration())
        assertEquals(cals, CalibrationFile.read(CalibrationFile.write(cals)))
    }

    /** A file as written by the Windows app (settings_dialog.export_calibration), with points and no id2. */
    @Test
    fun readsWindowsExport() {
        val text = """{"format": "bbq-thermometer-calibration", "version": 1, "exported": "2026-12-05T15:12:00",
            "probes": {"rub": {"gain": 1.0, "offset_c": -0.5},
                       "id1": {"gain": 1.01705, "offset_c": -0.23, "points": [{"name": "cold", "probe": 0.2}]},
                       "xyz": {"gain": 1.0, "offset_c": 3}}}"""
        val cals = CalibrationFile.read(text)
        assertEquals(setOf(ProbeId.RUB, ProbeId.ID1), cals.keys)
        assertEquals(Calibration(1.01705, -0.23), cals[ProbeId.ID1])
    }

    @Test
    fun rejectsBadFiles() {
        for (bad in listOf("not json", """{"format": "other"}""",
            """{"format": "bbq-thermometer-calibration", "probes": {"rub": {"gain": 3.0}}}""",
            """{"format": "bbq-thermometer-calibration", "probes": {}}""")) {
            val r = runCatching { CalibrationFile.read(bad) }
            assertTrue(bad, r.exceptionOrNull() is IllegalArgumentException)
            assertFalse(r.exceptionOrNull()!!.message.isNullOrBlank())
        }
    }
}
