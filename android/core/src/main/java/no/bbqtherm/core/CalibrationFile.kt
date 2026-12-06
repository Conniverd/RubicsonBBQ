package no.bbqtherm.core

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import org.json.JSONException
import org.json.JSONObject

/**
 * Calibration export/import, the same JSON the Windows app writes (settings_dialog.py):
 *
 *   {"format": "bbq-thermometer-calibration", "version": 1, "exported": "...",
 *    "probes": {"rub": {"gain": 1.0, "offset_c": -0.4}, "id1": {...}, "id2": {...}}}
 *
 * Offsets are degC. A probe missing from the file is left as it is.
 */
object CalibrationFile {
    const val FORMAT = "bbq-thermometer-calibration"

    private val ProbeId.key get() = name.lowercase()

    fun write(cals: Map<ProbeId, Calibration>): String {
        val probes = JSONObject()
        ProbeId.entries.forEach { id ->
            val c = cals[id] ?: Calibration()
            probes.put(id.key, JSONObject().put("gain", c.gain).put("offset_c", c.offset))
        }
        return JSONObject()
            .put("format", FORMAT)
            .put("version", 1)
            .put("exported", SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss", Locale.ROOT).format(Date()))
            .put("probes", probes)
            .toString(2)
    }

    fun read(text: String): Map<ProbeId, Calibration> {
        val root = try {
            JSONObject(text)
        } catch (e: JSONException) {
            throw IllegalArgumentException("The file could not be read as a calibration file.")
        }
        require(root.optString("format") == FORMAT) { "This is not a BBQ Thermometer calibration file." }
        val probes = root.optJSONObject("probes") ?: throw IllegalArgumentException("The file has no probe calibrations.")
        val out = linkedMapOf<ProbeId, Calibration>()
        for (id in ProbeId.entries) {
            val c = probes.optJSONObject(id.key) ?: continue
            val gain = c.optDouble("gain", 1.0)
            val offset = c.optDouble("offset_c", 0.0)
            require(!gain.isNaN() && !offset.isNaN()) { "The calibration for ${id.label} is not readable." }
            require(gain in Calibration.GAIN_RANGE && kotlin.math.abs(offset) <= Calibration.OFFSET_LIMIT_C) {
                "The calibration for ${id.label} is out of range."
            }
            out[id] = Calibration(gain, offset)
        }
        require(out.isNotEmpty()) { "The file has no calibrations for these probes." }
        return out
    }
}
