package no.bbqtherm.core

import java.util.Locale

/**
 * Decoder for the Rubicson Smart BBQ Thermometer (art. 48421) / THERMSmart-Sensor.
 * Mirrors rubicson.py in the repo root.
 *
 * The device broadcasts its readings in the BLE advertisement's manufacturer data
 * (company id 0x4842). Android's ScanRecord gives the 14 bytes after the company id:
 *
 *   0..5   MAC address, reversed
 *   6      battery %
 *   7      unknown (0x24 so far)
 *   8..9   current probe temperature  (uint16 LE)
 *   10..11 max since power-on          (uint16 LE)
 *   12..13 min since power-on          (uint16 LE)
 *
 * degC = (raw - 12302) / 20; 0xE100 = no probe plugged in.
 */
object Thermo {
    const val COMPANY_ID = 0x4842
    const val NAME_HINT = "thermsmart"
    const val RAW_ZERO_C = 12302
    const val RAW_PER_C = 20.0
    const val RAW_NO_PROBE = 0xE100

    fun rawToCelsius(raw: Int): Double? {
        if (raw == RAW_NO_PROBE) return null
        val t = (raw - RAW_ZERO_C) / RAW_PER_C
        if (t < -60 || t > 400) return null
        return Math.round(t * 10) / 10.0
    }

    fun decode(address: String, rssi: Int, data: ByteArray, timeMillis: Long = System.currentTimeMillis()): Reading? {
        if (data.size < 14) return null
        fun u16(i: Int) = (data[i].toInt() and 0xFF) or ((data[i + 1].toInt() and 0xFF) shl 8)
        return Reading(
            address = address,
            timeMillis = timeMillis,
            rssi = rssi,
            battery = data[6].toInt() and 0xFF,
            flags = data[7].toInt() and 0xFF,
            probeConnected = u16(8) != RAW_NO_PROBE,
            current = rawToCelsius(u16(8)),
            maximum = rawToCelsius(u16(10)),
            minimum = rawToCelsius(u16(12)),
        )
    }
}

/** One advertisement. Temperatures are uncalibrated probe values in degrees C. */
data class Reading(
    val address: String,
    val timeMillis: Long,
    val rssi: Int,
    val battery: Int,
    val flags: Int,
    val probeConnected: Boolean,
    val current: Double?,
    val maximum: Double?,
    val minimum: Double?,
)

/** corrected = gain * probe + offset, in degC (same model as the Windows app). */
data class Calibration(val gain: Double = 1.0, val offset: Double = 0.0) {
    fun apply(c: Double?): Double? = c?.let { Math.round((gain * it + offset) * 100) / 100.0 + 0.0 }
    val isIdentity get() = gain == 1.0 && offset == 0.0

    companion object {
        val GAIN_RANGE = 0.8..1.25
        const val OFFSET_LIMIT_C = 25.0
    }
}

fun formatTemp(c: Double?, unit: String = "°C"): String = if (c == null) "—" else String.format(Locale.ROOT, "%.1f%s", c, unit)
