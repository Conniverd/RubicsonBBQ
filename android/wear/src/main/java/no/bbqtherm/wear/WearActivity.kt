package no.bbqtherm.wear

import java.util.Locale
import android.content.pm.PackageManager
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.wear.compose.foundation.lazy.ScalingLazyColumn
import androidx.wear.compose.foundation.lazy.rememberScalingLazyListState
import androidx.wear.compose.material.Button
import androidx.wear.compose.material.ButtonDefaults
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CircularProgressIndicator
import androidx.wear.compose.material.Colors
import androidx.wear.compose.material.CompactButton
import androidx.wear.compose.material.MaterialTheme
import androidx.wear.compose.material.Scaffold
import androidx.wear.compose.material.Text
import androidx.wear.compose.material.TimeText
import androidx.compose.ui.platform.LocalContext
import no.bbqtherm.core.AlarmSound
import no.bbqtherm.core.Status
import no.bbqtherm.core.ThermRepository
import no.bbqtherm.core.ThermScanner
import no.bbqtherm.core.ThermService
import no.bbqtherm.core.ThermState
import kotlin.math.roundToInt

private val Accent = Color(0xFFFF7A2F)
private val Good = Color(0xFF3ECF8E)
private val Warn = Color(0xFFF5A524)
private val Alarm = Color(0xFFFF4D5E)
private val Muted = Color(0xFF8B909A)
private val Track = Color(0xFF20232A)

class WearActivity : ComponentActivity() {
    private var denied by mutableStateOf(false)

    private val ask = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (ThermScanner.hasScanPermission(this)) start() else denied = true
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ThermRepository.init(this)
        setContent { WearApp(denied, ::requestAndStart) { ThermService.stop(this, WearThermService::class.java) } }
        if (!ThermRepository.state.value.running) requestAndStart()
    }

    private fun requestAndStart() {
        val missing = ThermScanner.requiredPermissions().filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) start() else ask.launch(missing.toTypedArray())
    }

    private fun start() {
        denied = false
        ThermService.start(this, WearThermService::class.java)
    }
}

@Composable
fun WearApp(denied: Boolean, onStart: () -> Unit, onStop: () -> Unit) {
    val s by ThermRepository.state.collectAsStateWithLifecycle()
    val listState = rememberScalingLazyListState()
    MaterialTheme(colors = Colors(primary = Accent, onPrimary = Color(0xFF1A0F08))) {
        Scaffold(timeText = { TimeText() }) {
            ScalingLazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                item { Hero(s) }
                if (denied) item { Message("Allow Bluetooth access to hear the thermometer") }
                else s.error?.let { e -> item { Message(e) } }
                if (s.alarmActive) item {
                    Chip(
                        onClick = ThermRepository::silence,
                        label = { Text("Silence alarm") },
                        colors = ChipDefaults.chipColors(backgroundColor = Alarm),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                item { TargetRow(s) }
                item {
                    val context = LocalContext.current
                    Chip(
                        onClick = {
                            val tone = s.alarmTone.next()
                            ThermRepository.setAlarmTone(tone)
                            AlarmSound.preview(context, tone)
                        },
                        label = { Text("Sound") },
                        secondaryLabel = { Text(s.alarmTone.label) },
                        colors = ChipDefaults.secondaryChipColors(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                item {
                    Text(
                        "Max ${s.fmt(s.calSessionMax)}   Min ${s.fmt(s.calSessionMin)}",
                        color = Muted, fontSize = 12.sp,
                    )
                }
                s.last?.let { r -> item { Text("Battery ${r.battery}%  ·  ${r.rssi} dBm", color = Muted, fontSize = 11.sp) } }
                item {
                    Chip(
                        onClick = ThermRepository::resetSession,
                        label = { Text("Reset min/max") },
                        colors = ChipDefaults.secondaryChipColors(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                item {
                    Chip(
                        onClick = if (s.running) onStop else onStart,
                        label = { Text(if (s.running) "Stop monitoring" else "Start monitoring") },
                        colors = if (s.running) ChipDefaults.secondaryChipColors() else ChipDefaults.primaryChipColors(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
    }
}

@Composable
private fun Hero(s: ThermState) {
    val cur = s.current
    val t = s.target
    val progress = if (cur != null && t != null && t > 0) (cur / t).coerceIn(0.0, 1.0).toFloat() else 0f
    val color = when {
        s.alarmActive -> Alarm
        cur != null && t != null && cur >= t - 5 -> Warn
        else -> Accent
    }
    Box(Modifier.size(150.dp).padding(top = 18.dp), contentAlignment = Alignment.Center) {
        CircularProgressIndicator(
            progress = progress,
            modifier = Modifier.fillMaxSize(),
            startAngle = 135f,
            endAngle = 45f,
            indicatorColor = color,
            trackColor = Track,
            strokeWidth = 8.dp,
        )
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                if (s.status == Status.LIVE && cur != null) s.fmt(cur, withUnit = false) else "—",
                fontSize = 38.sp, fontWeight = FontWeight.SemiBold,
            )
            Text(subtitle(s), color = statusColor(s), fontSize = 12.sp, textAlign = TextAlign.Center)
        }
    }
}

private fun subtitle(s: ThermState): String = when (s.status) {
    Status.LIVE -> s.etaMinutes?.let { "ETA ${it.roundToInt()} min" }
        ?: s.ratePerMin?.let { String.format(Locale.ROOT, "%+.1f°/min", Math.round(s.dispDelta(it) * 10) / 10.0 + 0.0) } ?: "Live"
    Status.SEARCHING -> "Searching…"
    Status.NO_PROBE -> "No probe"
    Status.STALE -> "Signal lost"
    Status.STOPPED -> "Stopped"
    Status.OFF -> "Turned off"
}

private fun statusColor(s: ThermState) = when (s.status) {
    Status.LIVE -> Good
    Status.STALE -> Alarm
    Status.STOPPED -> Muted
    else -> Warn
}

@Composable
private fun TargetRow(s: ThermState) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.Center) {
        CompactButton(onClick = { ThermRepository.setTarget(stepTarget(s, -1)) },
            colors = ButtonDefaults.secondaryButtonColors()) { Text("−") }
        Spacer(Modifier.width(8.dp))
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text("TARGET", color = Muted, fontSize = 9.sp)
            Text(s.target?.let { "${s.targetText(it)}${s.unit}" } ?: "Off", fontSize = 18.sp, fontWeight = FontWeight.SemiBold)
        }
        Spacer(Modifier.width(8.dp))
        CompactButton(onClick = { ThermRepository.setTarget(stepTarget(s, 1)) },
            colors = ButtonDefaults.secondaryButtonColors()) { Text("+") }
    }
}

/** One degree up or down in the display unit; returns degC. */
private fun stepTarget(s: ThermState, delta: Int): Double {
    val shown = s.disp(s.target ?: 60.0)!!.roundToInt() + delta
    return s.fromDisp(shown.toDouble()).coerceIn(0.0, 300.0)
}

@Composable
private fun Message(text: String) =
    Text(text, color = Warn, fontSize = 12.sp, textAlign = TextAlign.Center, modifier = Modifier.padding(horizontal = 12.dp))
