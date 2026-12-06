package no.bbqtherm.core

import android.content.Context

/** Small persisted settings (targets, alarm, calibration, pinned devices). */
class Settings(context: Context) {
    private val p = context.applicationContext.getSharedPreferences("bbqtherm", Context.MODE_PRIVATE)

    /** Per-probe target. The Rubicson keeps the key used before iDigit support ("target_c"). */
    private fun targetKey(id: ProbeId) = if (id == ProbeId.RUB) "target_c" else "target_${id.name.lowercase()}"

    fun target(id: ProbeId): Double? {
        val k = targetKey(id)
        return if (p.contains(k)) p.getFloat(k, 0f).toDouble() else null
    }

    fun setTarget(id: ProbeId, v: Double?) {
        val k = targetKey(id)
        p.edit().apply { if (v == null) remove(k) else putFloat(k, v.toFloat()) }.apply()
    }

    var selected: ProbeId
        get() = ProbeId.entries.firstOrNull { it.name == p.getString("selected_probe", null) } ?: ProbeId.RUB
        set(v) = p.edit().putString("selected_probe", v.name).apply()

    var alarmEnabled: Boolean
        get() = p.getBoolean("alarm_enabled", true)
        set(v) = p.edit().putBoolean("alarm_enabled", v).apply()

    var alarmTone: AlarmTone
        get() = AlarmTone.fromName(p.getString("alarm_tone", null))
        set(v) = p.edit().putString("alarm_tone", v.name).apply()

    /** Per-probe calibration. The Rubicson keeps the keys used before ("gain", "offset_c"). */
    private fun calSuffix(id: ProbeId) = if (id == ProbeId.RUB) "" else "_${id.name.lowercase()}"

    fun calibration(id: ProbeId): Calibration = Calibration(
        p.getFloat("gain" + calSuffix(id), 1f).toDouble(), p.getFloat("offset_c" + calSuffix(id), 0f).toDouble())

    fun setCalibration(id: ProbeId, v: Calibration) = p.edit()
        .putFloat("gain" + calSuffix(id), v.gain.toFloat()).putFloat("offset_c" + calSuffix(id), v.offset.toFloat()).apply()

    var fahrenheit: Boolean
        get() = p.getString("unit", "C") == "F"
        set(v) = p.edit().putString("unit", if (v) "F" else "C").apply()

    /** Listen to the Rubicson at all (off: it is hidden). */
    var rubicsonEnabled: Boolean
        get() = p.getBoolean("rubicson_enabled", true)
        set(v) = p.edit().putBoolean("rubicson_enabled", v).apply()

    /** Remember the Rubicson we've seen so other THERMSmart devices nearby don't interfere. */
    var deviceAddress: String?
        get() = p.getString("device_address", null)
        set(v) = p.edit().putString("device_address", v).apply()

    /** Connect to the iDigit at all. It takes one connection: turn off to leave it to another device. */
    var idigitEnabled: Boolean
        get() = p.getBoolean("idigit_enabled", true)
        set(v) = p.edit().putBoolean("idigit_enabled", v).apply()

    /** The iDigit we connected to first; only that one is used from then on. */
    var idigitAddress: String?
        get() = p.getString("idigit_address", null)
        set(v) = p.edit().putString("idigit_address", v).apply()
}
