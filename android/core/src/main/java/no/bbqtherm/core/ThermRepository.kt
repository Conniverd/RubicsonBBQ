package no.bbqtherm.core

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

enum class Status { STOPPED, SEARCHING, LIVE, NO_PROBE, STALE }

/** A history point: uncalibrated probe temperature. */
data class Sample(val timeMillis: Long, val c: Double)

data class ThermState(
    val running: Boolean = false,
    val nowMillis: Long = System.currentTimeMillis(),
    val last: Reading? = null,
    val history: List<Sample> = emptyList(),
    val sessionMin: Double? = null,
    val sessionMax: Double? = null,
    val target: Double? = null,
    val alarmEnabled: Boolean = true,
    val alarmTone: AlarmTone = AlarmTone.DEFAULT,
    val alarmActive: Boolean = false,
    val silenced: Boolean = false,
    val calibration: Calibration = Calibration(),
    val error: String? = null,
) {
    val status: Status
        get() = when {
            !running -> Status.STOPPED
            last == null -> Status.SEARCHING
            nowMillis - last.timeMillis > STALE_MS -> Status.STALE
            !last.probeConnected -> Status.NO_PROBE
            else -> Status.LIVE
        }

    /** Calibrated current temperature, or null if unknown / stale. */
    val current: Double? get() = if (status == Status.LIVE) calibration.apply(last?.current) else null
    val deviceMax: Double? get() = calibration.apply(last?.maximum)
    val deviceMin: Double? get() = calibration.apply(last?.minimum)
    val calSessionMax: Double? get() = calibration.apply(sessionMax)
    val calSessionMin: Double? get() = calibration.apply(sessionMin)

    /** Calibrated degrees per minute from a least-squares fit over the last 3 minutes. */
    val ratePerMin: Double?
        get() {
            val pts = history.filter { nowMillis - it.timeMillis <= RATE_WINDOW_MS }
            if (pts.size < 3) return null
            val span = pts.last().timeMillis - pts.first().timeMillis
            if (span < 30_000) return null
            val xs = pts.map { (it.timeMillis - pts.first().timeMillis) / 60_000.0 }
            val ys = pts.map { calibration.gain * it.c + calibration.offset }
            val mx = xs.average(); val my = ys.average()
            val sxx = xs.sumOf { (it - mx) * (it - mx) }
            if (sxx == 0.0) return null
            return xs.indices.sumOf { (xs[it] - mx) * (ys[it] - my) } / sxx
        }

    /** Minutes until target at the current rate, if heating towards it. */
    val etaMinutes: Double?
        get() {
            val cur = current ?: return null
            val t = target ?: return null
            val r = ratePerMin ?: return null
            if (cur >= t || r < 0.05) return null
            return (t - cur) / r
        }

    companion object {
        const val STALE_MS = 30_000L
        const val RATE_WINDOW_MS = 180_000L
        const val HISTORY_MS = 6 * 3600_000L
    }
}

/** Process-wide state shared by the service and the UI. */
object ThermRepository {
    private val _state = MutableStateFlow(ThermState())
    val state: StateFlow<ThermState> = _state.asStateFlow()
    private var settings: Settings? = null

    fun init(context: Context) {
        if (settings != null) return
        val s = Settings(context).also { settings = it }
        _state.update {
            it.copy(target = s.targetC, alarmEnabled = s.alarmEnabled, alarmTone = s.alarmTone, calibration = s.calibration)
        }
    }

    fun setRunning(running: Boolean, error: String? = null) =
        _state.update { it.copy(running = running, error = error, nowMillis = System.currentTimeMillis()) }

    fun onReading(r: Reading) {
        val s = settings
        val pinned = s?.deviceAddress
        if (pinned == null) s?.deviceAddress = r.address else if (pinned != r.address) return
        _state.update { st ->
            var hist = st.history
            var mn = st.sessionMin
            var mx = st.sessionMax
            val c = r.current
            if (c != null) {
                if (hist.isEmpty() || r.timeMillis - hist.last().timeMillis >= 1000) {
                    hist = (hist + Sample(r.timeMillis, c)).dropWhile { r.timeMillis - it.timeMillis > ThermState.HISTORY_MS }
                }
                mn = if (mn == null) c else minOf(mn, c)
                mx = if (mx == null) c else maxOf(mx, c)
            }
            evaluateAlarm(st.copy(last = r, history = hist, sessionMin = mn, sessionMax = mx, nowMillis = r.timeMillis))
        }
    }

    /** Called about once a second so staleness and alarms update without new packets. */
    fun tick() = _state.update { evaluateAlarm(it.copy(nowMillis = System.currentTimeMillis())) }

    private fun evaluateAlarm(st: ThermState): ThermState {
        val cur = st.current
        val t = st.target
        if (t == null || cur == null || !st.alarmEnabled) return st.copy(alarmActive = false)
        // Re-arm after silencing once the temperature has dropped clearly below target.
        val silenced = st.silenced && cur >= t - REARM_BELOW_C
        return st.copy(alarmActive = cur >= t && !silenced, silenced = silenced)
    }

    fun setTarget(c: Double?) {
        settings?.targetC = c
        _state.update { evaluateAlarm(it.copy(target = c, silenced = false)) }
    }

    fun setAlarmTone(tone: AlarmTone) {
        settings?.alarmTone = tone
        _state.update { it.copy(alarmTone = tone) }
    }

    fun setAlarmEnabled(on: Boolean) {
        settings?.alarmEnabled = on
        _state.update { evaluateAlarm(it.copy(alarmEnabled = on, silenced = false)) }
    }

    fun silence() = _state.update { it.copy(alarmActive = false, silenced = true) }

    fun setCalibration(cal: Calibration) {
        settings?.calibration = cal
        _state.update { evaluateAlarm(it.copy(calibration = cal)) }
    }

    fun resetSession() = _state.update { st ->
        val c = st.last?.current
        st.copy(sessionMin = c, sessionMax = c, history = emptyList())
    }

    fun forgetDevice() {
        settings?.deviceAddress = null
        _state.update { it.copy(last = null, history = emptyList(), sessionMin = null, sessionMax = null) }
    }

    private const val REARM_BELOW_C = 2.0
}
