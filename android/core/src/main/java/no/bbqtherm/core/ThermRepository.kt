package no.bbqtherm.core

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

enum class Status { STOPPED, SEARCHING, LIVE, NO_PROBE, STALE }

/** The three probes: the Rubicson's one, and the iDigit A550's two. Colours match the Windows app. */
enum class ProbeId(val label: String, val short: String, val argb: Long) {
    RUB("Rubicson", "Rub", 0xFFFF7A2F),
    ID1("iDigit 1", "iD1", 0xFF4DA3FF),
    ID2("iDigit 2", "iD2", 0xFFB98CFF);

    val isIDigit get() = this != RUB
}

/** Connection to the iDigit (the Rubicson needs none: it broadcasts). */
enum class LinkStatus { OFF, SEARCHING, CONNECTING, CONNECTED, LOST }

/** A history point: uncalibrated probe temperature. */
data class Sample(val timeMillis: Long, val c: Double)

/** One probe's readings, session min/max, target and alarm. Values are uncalibrated. */
data class ProbeData(
    val value: Double? = null,          // latest reading; null = no probe plugged in
    val lastMillis: Long? = null,       // when anything was last heard for this probe
    val history: List<Sample> = emptyList(),
    val sessionMin: Double? = null,
    val sessionMax: Double? = null,
    val target: Double? = null,
    val alarmActive: Boolean = false,
    val silenced: Boolean = false,
) {
    fun add(t: Long, v: Double?): ProbeData {
        if (v == null) return copy(value = null, lastMillis = t)
        val hist = if (history.isEmpty() || t - history.last().timeMillis >= 1000)
            (history + Sample(t, v)).dropWhile { t - it.timeMillis > ThermState.HISTORY_MS } else history
        return copy(value = v, lastMillis = t, history = hist,
            sessionMin = sessionMin?.let { minOf(it, v) } ?: v, sessionMax = sessionMax?.let { maxOf(it, v) } ?: v)
    }
}

data class ThermState(
    val running: Boolean = false,
    val nowMillis: Long = System.currentTimeMillis(),
    val last: Reading? = null,                       // latest Rubicson advertisement
    val probes: Map<ProbeId, ProbeData> = ProbeId.entries.associateWith { ProbeData() },
    val selected: ProbeId = ProbeId.RUB,
    val alarmEnabled: Boolean = true,
    val alarmTone: AlarmTone = AlarmTone.DEFAULT,
    val calibration: Calibration = Calibration(),    // Rubicson only
    val error: String? = null,
    val idigit: LinkStatus = LinkStatus.OFF,
    val idigitBattery: Int? = null,
    val idigitAddress: String? = null,
) {
    fun probe(id: ProbeId): ProbeData = probes.getValue(id)

    fun status(id: ProbeId): Status {
        val p = probe(id)
        return when {
            !running -> Status.STOPPED
            p.lastMillis == null -> Status.SEARCHING
            nowMillis - p.lastMillis > STALE_MS -> Status.STALE
            p.value == null -> Status.NO_PROBE
            else -> Status.LIVE
        }
    }

    /** Display value: Rubicson calibration applied, iDigit as-is. */
    fun cal(id: ProbeId, v: Double?): Double? =
        if (id == ProbeId.RUB) calibration.apply(v) else v?.let { Math.round(it * 10) / 10.0 + 0.0 }

    /** Current display temperature, or null if unknown / stale. */
    fun current(id: ProbeId): Double? = if (status(id) == Status.LIVE) cal(id, probe(id).value) else null
    fun calSessionMax(id: ProbeId) = cal(id, probe(id).sessionMax)
    fun calSessionMin(id: ProbeId) = cal(id, probe(id).sessionMin)

    /** Degrees per minute from a least-squares fit over the last 3 minutes. */
    fun ratePerMin(id: ProbeId): Double? {
        val pts = probe(id).history.filter { nowMillis - it.timeMillis <= RATE_WINDOW_MS }
        if (pts.size < 3) return null
        val span = pts.last().timeMillis - pts.first().timeMillis
        if (span < 30_000) return null
        val gain = if (id == ProbeId.RUB) calibration.gain else 1.0
        val xs = pts.map { (it.timeMillis - pts.first().timeMillis) / 60_000.0 }
        val ys = pts.map { gain * it.c }
        val mx = xs.average(); val my = ys.average()
        val sxx = xs.sumOf { (it - mx) * (it - mx) }
        if (sxx == 0.0) return null
        return xs.indices.sumOf { (xs[it] - mx) * (ys[it] - my) } / sxx
    }

    /** Minutes until target at the current rate, if heating towards it. */
    fun etaMinutes(id: ProbeId): Double? {
        val cur = current(id) ?: return null
        val t = probe(id).target ?: return null
        val r = ratePerMin(id) ?: return null
        if (cur >= t || r < 0.05) return null
        return (t - cur) / r
    }

    fun battery(id: ProbeId): Int? = if (id == ProbeId.RUB) last?.battery else idigitBattery

    // ---- the selected probe (what the big ring, tiles and target box show)
    val status: Status get() = status(selected)
    val current: Double? get() = current(selected)
    val target: Double? get() = probe(selected).target
    val history: List<Sample> get() = probe(selected).history
    val ratePerMin: Double? get() = ratePerMin(selected)
    val etaMinutes: Double? get() = etaMinutes(selected)
    val calSessionMax: Double? get() = calSessionMax(selected)
    val calSessionMin: Double? get() = calSessionMin(selected)

    /** The Rubicson's own max/min since power-on. */
    val deviceMax: Double? get() = calibration.apply(last?.maximum)
    val deviceMin: Double? get() = calibration.apply(last?.minimum)

    /** Any probe ringing. */
    val alarmActive: Boolean get() = probes.values.any { it.alarmActive }
    val ringing: List<ProbeId> get() = ProbeId.entries.filter { probe(it).alarmActive }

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
        _state.update { st ->
            st.copy(
                probes = st.probes.mapValues { (id, p) -> p.copy(target = s.target(id)) },
                selected = s.selected,
                alarmEnabled = s.alarmEnabled, alarmTone = s.alarmTone, calibration = s.calibration,
                idigitAddress = s.idigitAddress,
            )
        }
    }

    fun setRunning(running: Boolean, error: String? = null) = _state.update {
        val st = it.copy(running = running, error = error, nowMillis = System.currentTimeMillis())
        if (running) st else st.copy(idigit = LinkStatus.OFF)
    }

    private fun MutableMap<ProbeId, ProbeData>.edit(id: ProbeId, f: (ProbeData) -> ProbeData) {
        this[id] = f(getValue(id))
    }

    private fun ThermState.withProbe(id: ProbeId, f: (ProbeData) -> ProbeData) =
        copy(probes = probes.toMutableMap().apply { edit(id, f) })

    fun onReading(r: Reading) {
        val s = settings
        val pinned = s?.deviceAddress
        if (pinned == null) s?.deviceAddress = r.address else if (pinned != r.address) return
        _state.update { st ->
            evaluateAlarms(st.copy(last = r, nowMillis = r.timeMillis)
                .withProbe(ProbeId.RUB) { it.add(r.timeMillis, if (r.probeConnected) r.current else null) })
        }
    }

    /** A reading from iDigit probe 0 or 1 (temp null = no probe plugged in). */
    fun onIDigitReading(probe: Int, tempC: Double?, battery: Int?, timeMillis: Long) {
        val id = if (probe == 0) ProbeId.ID1 else ProbeId.ID2
        _state.update { st ->
            evaluateAlarms(st.copy(nowMillis = timeMillis, idigitBattery = battery ?: st.idigitBattery)
                .withProbe(id) { it.add(timeMillis, tempC) })
        }
    }

    fun setIDigitStatus(status: LinkStatus, address: String? = null) {
        if (address != null && address != settings?.idigitAddress) settings?.idigitAddress = address
        _state.update { it.copy(idigit = status, idigitAddress = address ?: it.idigitAddress) }
    }

    /** Called about once a second so staleness and alarms update without new packets. */
    fun tick() = _state.update { evaluateAlarms(it.copy(nowMillis = System.currentTimeMillis())) }

    private fun evaluateAlarms(st: ThermState): ThermState = st.copy(probes = st.probes.mapValues { (id, p) ->
        val cur = st.current(id)
        val t = p.target
        if (t == null || cur == null || !st.alarmEnabled) p.copy(alarmActive = false)
        else {
            // Re-arm after silencing once the temperature has dropped clearly below target.
            val silenced = p.silenced && cur >= t - REARM_BELOW_C
            p.copy(alarmActive = cur >= t && !silenced, silenced = silenced)
        }
    })

    fun select(id: ProbeId) {
        settings?.selected = id
        _state.update { it.copy(selected = id) }
    }

    /** Sets the selected probe's target. */
    fun setTarget(c: Double?) {
        val id = _state.value.selected
        settings?.setTarget(id, c)
        _state.update { evaluateAlarms(it.withProbe(id) { p -> p.copy(target = c, silenced = false) }) }
    }

    fun setAlarmTone(tone: AlarmTone) {
        settings?.alarmTone = tone
        _state.update { it.copy(alarmTone = tone) }
    }

    fun setAlarmEnabled(on: Boolean) {
        settings?.alarmEnabled = on
        _state.update { st ->
            evaluateAlarms(st.copy(alarmEnabled = on, probes = st.probes.mapValues { it.value.copy(silenced = false) }))
        }
    }

    /** Silence every probe that is ringing. */
    fun silence() = _state.update { st ->
        st.copy(probes = st.probes.mapValues { (_, p) -> if (p.alarmActive) p.copy(alarmActive = false, silenced = true) else p })
    }

    fun setCalibration(cal: Calibration) {
        settings?.calibration = cal
        _state.update { evaluateAlarms(it.copy(calibration = cal)) }
    }

    fun resetSession() = _state.update { st ->
        st.copy(probes = st.probes.mapValues { (_, p) ->
            p.copy(sessionMin = p.value, sessionMax = p.value, history = emptyList())
        })
    }

    fun forgetDevice() {
        settings?.deviceAddress = null
        _state.update { st -> st.copy(last = null).withProbe(ProbeId.RUB) { it.copy(value = null, lastMillis = null, history = emptyList(), sessionMin = null, sessionMax = null) } }
    }

    private const val REARM_BELOW_C = 2.0
}
