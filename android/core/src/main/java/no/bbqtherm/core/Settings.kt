package no.bbqtherm.core

import android.content.Context

/** Small persisted settings (target, alarm, calibration). */
class Settings(context: Context) {
    private val p = context.applicationContext.getSharedPreferences("bbqtherm", Context.MODE_PRIVATE)

    var targetC: Double?
        get() = if (p.contains("target_c")) p.getFloat("target_c", 0f).toDouble() else null
        set(v) = p.edit().apply { if (v == null) remove("target_c") else putFloat("target_c", v.toFloat()) }.apply()

    var alarmEnabled: Boolean
        get() = p.getBoolean("alarm_enabled", true)
        set(v) = p.edit().putBoolean("alarm_enabled", v).apply()

    var alarmTone: AlarmTone
        get() = AlarmTone.fromName(p.getString("alarm_tone", null))
        set(v) = p.edit().putString("alarm_tone", v.name).apply()

    var calibration: Calibration
        get() = Calibration(p.getFloat("gain", 1f).toDouble(), p.getFloat("offset_c", 0f).toDouble())
        set(v) = p.edit().putFloat("gain", v.gain.toFloat()).putFloat("offset_c", v.offset.toFloat()).apply()

    /** Remember the thermometer we've seen so other THERMSmart devices nearby don't interfere. */
    var deviceAddress: String?
        get() = p.getString("device_address", null)
        set(v) = p.edit().putString("device_address", v).apply()
}
