package no.bbqtherm.core

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer

/** The same six alarm sounds as the Windows app (sounds/ in the repo root). */
enum class AlarmTone(val label: String, val resId: Int) {
    BRIGHT_CHIMES("Bright chimes", R.raw.alarm_bright_chimes),
    THREE_TONES("Three tones", R.raw.alarm_three_tones),
    SINGLE_BELL("Single bell", R.raw.alarm_single_bell),
    SOFT_SWELL("Soft swell", R.raw.alarm_soft_swell),
    LOW_PULSES("Low pulses", R.raw.alarm_low_pulses),
    HIGH_SHIMMER("High shimmer (quiet)", R.raw.alarm_high_shimmer);

    fun next(): AlarmTone = entries[(ordinal + 1) % entries.size]

    companion object {
        val DEFAULT = BRIGHT_CHIMES
        fun fromName(name: String?): AlarmTone = entries.firstOrNull { it.name == name } ?: DEFAULT
    }
}

/**
 * Plays alarm sounds on the alarm stream, so they are heard even when the phone is on silent
 * (the same as a clock alarm). One player for the whole app, so a preview and the ringing
 * alarm never overlap.
 */
object AlarmSound {
    private var player: MediaPlayer? = null
    private var looping = false

    /** True while the looping alarm is playing. */
    val isRinging get() = looping && player != null

    /** Start the looping alarm (or switch it to another tone). */
    fun ring(context: Context, tone: AlarmTone) = play(context, tone, loop = true)

    /** Play a tone once, unless the alarm is ringing. */
    fun preview(context: Context, tone: AlarmTone) {
        if (!isRinging) play(context, tone, loop = false)
    }

    fun stop() {
        player?.runCatching { stop(); release() }
        player = null
        looping = false
    }

    private fun play(context: Context, tone: AlarmTone, loop: Boolean) {
        stop()
        val attrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ALARM)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()
        val ctx = context.applicationContext
        val session = ctx.getSystemService(AudioManager::class.java).generateAudioSessionId()
        val mp = MediaPlayer.create(ctx, tone.resId, attrs, session) ?: return
        mp.isLooping = loop
        if (!loop) mp.setOnCompletionListener { if (player === it) stop() }
        player = mp
        looping = loop
        mp.start()
    }
}
