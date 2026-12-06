package no.bbqtherm.phone

import java.util.Locale
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.compose.ui.platform.LocalContext
import no.bbqtherm.core.AlarmSound
import no.bbqtherm.core.AlarmTone
import no.bbqtherm.core.Calibration
import no.bbqtherm.core.LinkStatus
import no.bbqtherm.core.ProbeId
import no.bbqtherm.core.Status
import no.bbqtherm.core.ThermRepository
import no.bbqtherm.core.ThermState
import kotlin.math.roundToInt

// Same palette as the Windows app (theme.py).
object C {
    val Bg = Color(0xFF0F1013)
    val Card = Color(0xFF17191D)
    val CardHi = Color(0xFF20232A)
    val Border = Color(0xFF262A31)
    val Fg = Color(0xFFF1F2F4)
    val Muted = Color(0xFF8B909A)
    val Faint = Color(0xFF5A5F69)
    val Accent = Color(0xFFFF7A2F)
    val Good = Color(0xFF3ECF8E)
    val Warn = Color(0xFFF5A524)
    val Alarm = Color(0xFFFF4D5E)
    val Grid = Color(0xFF1F2227)
}

val PRESETS = listOf(
    "Fish / salmon" to 52.0, "Beef rare" to 52.0, "Beef medium-rare" to 55.0, "Beef medium" to 60.0,
    "Lamb" to 60.0, "Pork" to 63.0, "Chicken / turkey" to 74.0, "Pulled pork" to 93.0, "Brisket" to 95.0,
    "Sourdough bread" to 96.0,
)

@Composable
fun PhoneApp(
    permissionsDenied: Boolean,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onOpenBluetoothSettings: () -> Unit,
    onOpenAppSettings: () -> Unit,
    onExportCalibration: () -> Unit,
    onImportCalibration: () -> Unit,
) {
    val s by ThermRepository.state.collectAsStateWithLifecycle()
    var calFor by remember { mutableStateOf<ProbeId?>(null) }
    var showSettings by remember { mutableStateOf(false) }
    MaterialTheme(colorScheme = darkColorScheme(primary = C.Accent, background = C.Bg, surface = C.Card)) {
        Column(
            Modifier.fillMaxSize().background(C.Bg).safeDrawingPadding()
                .verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Header(s) { showSettings = true }
            when {
                s.visible.isEmpty() -> Notice("No thermometer is turned on.", "Settings") { showSettings = true }
                permissionsDenied -> Notice("Bluetooth permission is needed to hear the thermometer.",
                    "Open settings", onOpenAppSettings)
                s.error == "Bluetooth is off" -> Notice("Bluetooth is off.", "Bluetooth settings", onOpenBluetoothSettings)
                s.error != null -> Notice(s.error!!, "Retry", onStart)
            }
            if (s.alarmActive) AlarmBanner(s)
            if (s.visible.size >= 2) ProbeCards(s)
            Hero(s)
            TargetCard(s)
            val rub = s.selected == ProbeId.RUB
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Tile("Session max", s.fmt(s.calSessionMax),
                    if (rub) "Since power-on: ${s.fmt(s.deviceMax)}" else null,
                    highlight = rub && beyond(s.deviceMax, s.calSessionMax, up = true), modifier = Modifier.weight(1f))
                Tile("Session min", s.fmt(s.calSessionMin),
                    if (rub) "Since power-on: ${s.fmt(s.deviceMin)}" else null,
                    highlight = rub && beyond(s.deviceMin, s.calSessionMin, up = false), modifier = Modifier.weight(1f))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Tile("Rate", s.ratePerMin?.let { String.format(Locale.ROOT, "%+.1f°/min", Math.round(s.dispDelta(it) * 10) / 10.0 + 0.0) } ?: "—", null,
                    modifier = Modifier.weight(1f))
                Tile("ETA", s.etaMinutes?.let { eta(it) } ?: if (s.target != null && (s.current ?: -999.0) >= s.target!!) "Done" else "—",
                    null, modifier = Modifier.weight(1f))
            }
            GraphCard(s)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(onClick = { calFor = s.selected }) { Text("Calibrate") }
                OutlinedButton(onClick = ThermRepository::resetSession) { Text("Reset min/max") }
                Spacer(Modifier.weight(1f))
                if (s.running) TextButton(onClick = onStop) { Text("Stop", color = C.Muted) }
                else Button(onClick = onStart) { Text("Start") }
            }
            Text("${s.selected.label}: ${calText(s, s.selected)}", color = C.Faint, fontSize = 12.sp)
        }
        calFor?.let { id -> CalibrationDialog(s, id) { calFor = null } }
        if (showSettings) SettingsDialog(s, onCalibrate = { calFor = it }, onExport = onExportCalibration,
            onImport = onImportCalibration) { showSettings = false }
    }
}

private fun beyond(dev: Double?, sess: Double?, up: Boolean) =
    dev != null && sess != null && if (up) dev > sess + 0.2 else dev < sess - 0.2

private fun eta(min: Double): String = if (min >= 60) "${(min / 60).toInt()} h ${(min % 60).roundToInt()} min"
else "${min.roundToInt()} min"

@Composable
private fun Card(modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    Box(
        modifier.clip(RoundedCornerShape(14.dp)).background(C.Card)
            .border(1.dp, C.Border, RoundedCornerShape(14.dp)).padding(16.dp)
    ) { content() }
}

@Composable
private fun Caps(text: String) =
    Text(text.uppercase(), color = C.Muted, fontSize = 11.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 1.sp)

private fun linkText(s: ThermState): String? = when (s.idigit) {
    LinkStatus.CONNECTING -> "connecting to iDigit…"
    LinkStatus.LOST -> "iDigit lost, reconnecting…"
    LinkStatus.SEARCHING, LinkStatus.OFF -> if (s.running) "looking for iDigit…" else null
    LinkStatus.CONNECTED -> null
}

@Composable
private fun Header(s: ThermState, onSettings: () -> Unit) {
    val (label, color) = when (s.status) {
        Status.LIVE -> "Live" to C.Good
        Status.SEARCHING -> "Searching" to C.Warn
        Status.NO_PROBE -> "No probe" to C.Warn
        Status.STALE -> "Signal lost" to C.Alarm
        Status.STOPPED -> "Stopped" to C.Faint
        Status.OFF -> "Off" to C.Faint
    }
    val devices = buildList {
        if (s.rubicsonEnabled) add(if (s.last != null) "Rubicson" else "Rubicson (searching)")
        if (s.idigitEnabled) add(if (s.idigit == LinkStatus.CONNECTED) "iDigit" else "iDigit (${s.idigit.name.lowercase()})")
    }.joinToString(" · ").ifEmpty { "No thermometer turned on" }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text("BBQ Thermometer", color = C.Fg, fontSize = 20.sp, fontWeight = FontWeight.SemiBold)
            Text(devices, color = C.Faint, fontSize = 12.sp)
        }
        s.battery(s.selected)?.let {
            val rssi = if (s.selected == ProbeId.RUB) s.last?.rssi?.let { r -> "  ·  $r dBm" } ?: "" else ""
            Text("$it%$rssi", color = C.Muted, fontSize = 12.sp)
            Spacer(Modifier.width(10.dp))
        }
        Row(
            Modifier.clip(RoundedCornerShape(50)).background(C.CardHi).padding(horizontal = 10.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(8.dp).clip(CircleShape).background(color))
            Spacer(Modifier.width(6.dp))
            Text(label, color = C.Fg, fontSize = 12.sp)
        }
        Spacer(Modifier.width(4.dp))
        TextButton(onClick = onSettings) { Text("⚙", color = C.Muted, fontSize = 22.sp) }
    }
}

@Composable
private fun Notice(text: String, action: String, onAction: () -> Unit) = Card(Modifier.fillMaxWidth()) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(text, color = C.Warn, modifier = Modifier.weight(1f))
        TextButton(onClick = onAction) { Text(action) }
    }
}

@Composable
private fun AlarmBanner(s: ThermState) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(C.Alarm).padding(16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("Target reached — " + s.ringing.joinToString(", ") { "${it.label} ${s.fmt(s.current(it))}" },
            color = Color.White, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
        Button(onClick = ThermRepository::silence,
            colors = ButtonDefaults.buttonColors(containerColor = Color.White, contentColor = C.Alarm)) { Text("Silence") }
    }
}

private fun ProbeId.color() = Color(argb)

@Composable
private fun AccentSwitch(checked: Boolean, onChange: (Boolean) -> Unit) =
    Switch(checked = checked, onCheckedChange = onChange,
        colors = SwitchDefaults.colors(checkedTrackColor = C.Accent, checkedThumbColor = Color.White,
            uncheckedThumbColor = C.Muted, uncheckedTrackColor = C.CardHi, uncheckedBorderColor = C.Border))

private fun calText(s: ThermState, id: ProbeId): String {
    val c = s.calOf(id)
    return when {
        c.isIdentity -> "not calibrated"
        c.gain == 1.0 -> String.format(Locale.ROOT, "offset %+.1f%s", s.dispDelta(c.offset), s.unit)
        else -> String.format(Locale.ROOT, "×%.4f %+.2f°C", c.gain, c.offset)
    }
}

/** Thermometers on/off, °C/°F, and calibration per probe (with import/export, shared with the Windows app). */
@Composable
private fun SettingsDialog(
    s: ThermState, onCalibrate: (ProbeId) -> Unit, onExport: () -> Unit, onImport: () -> Unit, onDismiss: () -> Unit,
) = AlertDialog(
    onDismissRequest = onDismiss,
    containerColor = C.Card,
    title = { Text("Settings", color = C.Fg) },
    text = {
        Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Caps("Thermometers")
            DeviceRow("Rubicson Smart BBQ", "One probe", s.rubicsonEnabled, ThermRepository::setRubicsonEnabled)
            DeviceRow("iDigit A550", "Two probes. One connection at a time: turn off to let another phone or the PC use it",
                s.idigitEnabled, ThermRepository::setIDigitEnabled)
            if (s.visible.isEmpty()) Text("Both are off: nothing will be shown.", color = C.Warn, fontSize = 12.sp)
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Caps("Temperature unit")
                Spacer(Modifier.weight(1f))
                listOf(false to "°C", true to "°F").forEach { (f, label) ->
                    Text(label, color = if (s.fahrenheit == f) C.Fg else C.Muted, fontSize = 15.sp,
                        modifier = Modifier.clip(RoundedCornerShape(8.dp))
                            .background(if (s.fahrenheit == f) C.CardHi else Color.Transparent)
                            .clickable { ThermRepository.setFahrenheit(f) }.padding(horizontal = 14.dp, vertical = 6.dp))
                }
            }
            Spacer(Modifier.height(4.dp))
            Caps("Calibration (per probe)")
            ProbeId.entries.forEach { id ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(id.label, color = id.color(), fontSize = 14.sp, fontWeight = FontWeight.SemiBold)
                        Text(calText(s, id), color = C.Muted, fontSize = 12.sp)
                    }
                    TextButton(onClick = { onCalibrate(id) }) { Text("Calibrate") }
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = onExport) { Text("Export") }
                OutlinedButton(onClick = onImport) { Text("Import") }
            }
            Text("The file works with the Windows app too.", color = C.Faint, fontSize = 12.sp)
        }
    },
    confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } },
)

@Composable
private fun DeviceRow(name: String, note: String, on: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(name, color = C.Fg, fontSize = 14.sp)
            Text(note, color = C.Muted, fontSize = 12.sp)
        }
        Spacer(Modifier.width(8.dp))
        AccentSwitch(on, onChange)
    }
}

/** One small card per probe; tap to show that probe in the ring, tiles and target box. */
@Composable
private fun ProbeCards(s: ThermState) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        s.visible.forEach { id ->
            val p = s.probe(id)
            val sel = id == s.selected
            val cur = s.current(id)
            val sub = when {
                p.alarmActive -> "ALARM"
                s.status(id) == Status.OFF -> "turned off"
                id.isIDigit && s.idigit != LinkStatus.CONNECTED && cur == null -> linkText(s) ?: "stopped"
                s.status(id) == Status.NO_PROBE -> "no probe"
                s.status(id) == Status.STALE -> "signal lost"
                s.status(id) == Status.SEARCHING -> if (s.running) "searching…" else "stopped"
                p.target != null -> {
                    val t = s.targetText(p.target)
                    s.etaMinutes(id)?.let { "→ $t° · ${eta(it)}" } ?: "→ $t°"
                }
                else -> "no target"
            }
            Column(
                Modifier.weight(1f).clip(RoundedCornerShape(12.dp)).background(C.Card)
                    .border(if (sel) 2.dp else 1.dp, if (sel) id.color() else C.Border, RoundedCornerShape(12.dp))
                    .clickable { ThermRepository.select(id) }.padding(horizontal = 10.dp, vertical = 8.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(id.color()))
                    Spacer(Modifier.width(5.dp))
                    Text(id.label.uppercase(), color = C.Muted, fontSize = 10.sp, fontWeight = FontWeight.SemiBold,
                        maxLines = 1)
                }
                Text(cur?.let { s.fmt(it, withUnit = false) } ?: "—",
                    color = if (cur == null) C.Faint else if (p.alarmActive) C.Alarm else C.Fg,
                    fontSize = 22.sp, fontWeight = FontWeight.SemiBold)
                Text(sub, color = if (p.alarmActive) C.Alarm else C.Muted, fontSize = 11.sp, maxLines = 1)
            }
        }
    }
}

@Composable
private fun Hero(s: ThermState) = Card(Modifier.fillMaxWidth()) {
    Box(Modifier.fillMaxWidth().height(215.dp).padding(top = 4.dp), contentAlignment = Alignment.TopCenter) {
        val cur = s.current
        val t = s.target
        val frac = if (cur != null && t != null && t > 0) (cur / t).coerceIn(0.0, 1.0).toFloat() else 0f
        val ringColor = when {
            s.probe(s.selected).alarmActive -> C.Alarm
            cur != null && t != null && cur >= t - 5 -> C.Warn
            else -> s.selected.color()
        }
        Canvas(Modifier.size(230.dp)) {
            val w = 16.dp.toPx()
            val inset = w / 2
            val arcSize = Size(size.width - w, size.height - w)
            drawArc(C.CardHi, 135f, 270f, false, Offset(inset, inset), arcSize, style = Stroke(w, cap = StrokeCap.Round))
            if (frac > 0f) drawArc(ringColor, 135f, 270f * frac, false, Offset(inset, inset), arcSize,
                style = Stroke(w, cap = StrokeCap.Round))
        }
        Column(Modifier.padding(top = 34.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Text(s.selected.label.uppercase(), color = s.selected.color(), fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold, letterSpacing = 1.sp)
            Text(
                when (s.status) {
                    Status.LIVE -> s.disp(cur)?.let { String.format(Locale.ROOT, "%.1f", it) } ?: "—"
                    else -> "—"
                },
                color = C.Fg, fontSize = 60.sp, fontWeight = FontWeight.SemiBold,
            )
            Text(s.unit, color = C.Muted, fontSize = 18.sp)
            Spacer(Modifier.height(6.dp))
            Text(
                when (s.status) {
                    Status.LIVE -> t?.let { "Target ${s.targetText(it)}${s.unit}" } ?: "No target set"
                    Status.SEARCHING -> if (s.selected.isIDigit) (linkText(s) ?: "Waiting for the iDigit…") else "Searching for thermometer…"
                    Status.NO_PROBE -> "Plug in the probe"
                    Status.STALE -> "Signal lost — move closer"
                    Status.STOPPED -> "Monitoring stopped"
                    Status.OFF -> "Turned off in Settings (⚙)"
                },
                color = C.Muted, fontSize = 13.sp,
            )
        }
    }
}

@Composable
private fun TargetCard(s: ThermState) = Card(Modifier.fillMaxWidth()) {
    var menu by remember { mutableStateOf(false) }
    Column {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Caps("Target · ${s.selected.label}")
            Spacer(Modifier.weight(1f))
            Text("Alarm", color = C.Muted, fontSize = 13.sp)
            Spacer(Modifier.width(8.dp))
            Switch(checked = s.alarmEnabled, onCheckedChange = ThermRepository::setAlarmEnabled,
                colors = SwitchDefaults.colors(checkedTrackColor = C.Accent, checkedThumbColor = Color.White, uncheckedThumbColor = C.Muted, uncheckedTrackColor = C.CardHi, uncheckedBorderColor = C.Border))
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            StepButton("−") { ThermRepository.setTarget(stepTarget(s, -1)) }
            Text(s.target?.let { "${s.targetText(it)}${s.unit}" } ?: "Off", color = C.Fg, fontSize = 30.sp,
                fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(horizontal = 16.dp))
            StepButton("+") { ThermRepository.setTarget(stepTarget(s, 1)) }
            Spacer(Modifier.weight(1f))
            Box {
                OutlinedButton(onClick = { menu = true }) { Text("Presets") }
                DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                    PRESETS.forEach { (name, c) ->
                        DropdownMenuItem(text = { Text("$name  ${s.targetText(c)}${s.unit}") },
                            onClick = { ThermRepository.setTarget(c); menu = false })
                    }
                    DropdownMenuItem(text = { Text("Clear target") }, onClick = { ThermRepository.setTarget(null); menu = false })
                }
            }
        }
        SoundRow(s)
    }
}

@Composable
private fun SoundRow(s: ThermState) {
    val context = LocalContext.current
    var open by remember { mutableStateOf(false) }
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 10.dp)) {
        Text("Sound", color = C.Muted, fontSize = 13.sp)
        Spacer(Modifier.width(4.dp))
        Box {
            TextButton(onClick = { open = true }) { Text("${s.alarmTone.label}  ▾", color = C.Fg) }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                AlarmTone.entries.forEach { tone ->
                    DropdownMenuItem(
                        text = { Text((if (tone == s.alarmTone) "✓  " else "     ") + tone.label) },
                        onClick = {
                            ThermRepository.setAlarmTone(tone)
                            AlarmSound.preview(context, tone)
                            open = false
                        })
                }
            }
        }
        Spacer(Modifier.weight(1f))
        TextButton(onClick = { AlarmSound.preview(context, s.alarmTone) }) { Text("▶ Test", color = C.Accent) }
    }
}

@Composable
private fun StepButton(label: String, onClick: () -> Unit) {
    Box(
        Modifier.size(44.dp).clip(CircleShape).background(C.CardHi).clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) { Text(label, color = C.Fg, fontSize = 22.sp) }
}

@Composable
private fun Tile(title: String, value: String, sub: String?, modifier: Modifier = Modifier, highlight: Boolean = false) =
    Card(modifier) {
        Column {
            Caps(title)
            Spacer(Modifier.height(4.dp))
            Text(value, color = C.Fg, fontSize = 22.sp, fontWeight = FontWeight.SemiBold)
            if (sub != null) Text(sub, color = if (highlight) C.Accent else C.Muted, fontSize = 12.sp)
        }
    }

@Composable
private fun GraphCard(s: ThermState) = Card(Modifier.fillMaxWidth()) {
    val ranges = listOf("15 min" to 15, "1 h" to 60, "All" to 0)
    var range by remember { mutableStateOf(15) }
    Column {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Caps("History")
            Spacer(Modifier.weight(1f))
            ranges.forEach { (label, m) ->
                Text(label, color = if (range == m) C.Fg else C.Muted, fontSize = 12.sp,
                    modifier = Modifier.clip(RoundedCornerShape(6.dp))
                        .background(if (range == m) C.CardHi else Color.Transparent)
                        .clickable { range = m }.padding(horizontal = 10.dp, vertical = 4.dp))
            }
        }
        Spacer(Modifier.height(8.dp))
        // One series per probe with data; the selected probe is drawn last (on top) with a fill.
        val series = s.visible.mapNotNull { id ->
            val pts = s.probe(id).history.filter { range == 0 || s.nowMillis - it.timeMillis <= range * 60_000L }
                .map { it.timeMillis to (s.disp(s.cal(id, it.c)) ?: it.c) }
            if (pts.size >= 2) id to pts else null
        }.sortedBy { it.first == s.selected }
        if (series.size > 1) Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            series.sortedBy { it.first.ordinal }.forEach { (id, _) ->
                Text("● ${id.label}", color = id.color(), fontSize = 11.sp)
            }
        }
        if (series.isEmpty()) {
            Box(Modifier.fillMaxWidth().height(160.dp), contentAlignment = Alignment.Center) {
                Text("Collecting data…", color = C.Faint)
            }
        } else {
            val target = s.disp(s.target)
            val all = series.flatMap { it.second }
            var lo = all.minOf { it.second }
            var hi = all.maxOf { it.second }
            if (target != null && target - hi < 15) hi = maxOf(hi, target)
            if (hi - lo < 4) { lo -= 2; hi += 2 }
            val t0 = if (range == 0) all.minOf { it.first } else s.nowMillis - range * 60_000L
            val t1 = s.nowMillis
            Row {
                Column(Modifier.height(160.dp), verticalArrangement = Arrangement.SpaceBetween) {
                    Text("${hi.roundToInt()}°", color = C.Faint, fontSize = 10.sp)
                    Text("${lo.roundToInt()}°", color = C.Faint, fontSize = 10.sp)
                }
                Spacer(Modifier.width(6.dp))
                Canvas(Modifier.fillMaxWidth().height(160.dp)) {
                    fun x(t: Long) = ((t - t0).toFloat() / (t1 - t0).coerceAtLeast(1)) * size.width
                    fun y(c: Double) = size.height - ((c - lo) / (hi - lo)).toFloat() * size.height
                    for (i in 0..3) {
                        val gy = size.height * i / 3f
                        drawLine(C.Grid, Offset(0f, gy), Offset(size.width, gy), 1.dp.toPx())
                    }
                    if (target != null && target in lo..hi) drawLine(C.Good.copy(alpha = 0.7f),
                        Offset(0f, y(target)), Offset(size.width, y(target)), 1.5.dp.toPx(),
                        pathEffect = PathEffect.dashPathEffect(floatArrayOf(12f, 10f)))
                    val paths = series.map { (id, pts) ->
                        val line = Path()
                        pts.forEachIndexed { i, (t, c) -> if (i == 0) line.moveTo(x(t), y(c)) else line.lineTo(x(t), y(c)) }
                        Triple(id, pts, line)
                    }
                    // fill of the selected probe first, so it never hides another probe's line
                    paths.lastOrNull()?.takeIf { it.first == s.selected }?.let { (id, pts, line) ->
                        val area = Path().apply {
                            addPath(line); lineTo(x(pts.last().first), size.height); lineTo(x(pts.first().first), size.height); close()
                        }
                        drawPath(area, id.color().copy(alpha = 0.12f))
                    }
                    paths.forEach { (id, _, line) ->
                        val top = id == s.selected
                        drawPath(line, id.color(), style = Stroke((if (top) 2.5 else 1.6).dp.toPx(), cap = StrokeCap.Round))
                    }
                }
            }
        }
    }
}

/** One degree up or down in the display unit; returns degC. */
private fun stepTarget(s: ThermState, delta: Int): Double {
    val shown = (s.disp(s.target ?: 60.0) ?: 60.0).roundToInt() + delta
    return s.fromDisp(shown.toDouble()).coerceIn(0.0, 300.0)
}

/** Calibration of one probe. Reference and offset are entered in the display unit, kept in degC. */
@Composable
private fun CalibrationDialog(s: ThermState, id: ProbeId, onDismiss: () -> Unit) {
    val cal = s.calOf(id)
    val raw = if (s.status(id) == Status.LIVE) s.probe(id).value else null
    var ref by remember { mutableStateOf("") }
    var gain by remember(id) { mutableStateOf(String.format(Locale.ROOT, "%.5f", cal.gain)) }
    var offset by remember(id) { mutableStateOf(String.format(Locale.ROOT, "%.2f", s.dispDelta(cal.offset))) }
    var msg by remember { mutableStateOf<String?>(null) }
    fun num(t: String) = t.replace(',', '.').trim().toDoubleOrNull()
    fun offsetC(v: Double) = if (s.fahrenheit) v / 1.8 else v   // a difference: no +32
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = C.Card,
        title = { Text("Calibrate ${id.label}", color = id.color()) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(if (raw == null) "No live reading from ${id.label} right now."
                    else "Probe reads ${s.fmt(raw)} uncalibrated, ${s.fmt(cal.apply(raw))} calibrated.",
                    color = C.Muted, fontSize = 13.sp)
                Caps("Quick: match a reference thermometer")
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(ref, { ref = it }, label = { Text("Reference ${s.unit}") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
                    Spacer(Modifier.width(8.dp))
                    Button(onClick = {
                        val r = num(ref)
                        if (r == null || raw == null) msg = "Need a live probe reading and a reference value."
                        else {
                            val c = Calibration(cal.gain, s.fromDisp(r) - cal.gain * raw)
                            ThermRepository.setCalibration(id, c)
                            offset = String.format(Locale.ROOT, "%.2f", s.dispDelta(c.offset))
                            msg = "Offset set to $offset${s.unit}."
                        }
                    }) { Text("Apply") }
                }
                Caps("Manual")
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(gain, { gain = it }, label = { Text("Gain") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
                    OutlinedTextField(offset, { offset = it }, label = { Text("Offset ${s.unit}") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal), modifier = Modifier.weight(1f))
                }
                Text("Tip: the Windows app's two-point (ice + boiling) calibration can be exported there and imported in Settings.",
                    color = C.Faint, fontSize = 12.sp)
                msg?.let { Text(it, color = C.Accent, fontSize = 13.sp) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val g = num(gain); val o = num(offset)
                if (g == null || o == null || g !in Calibration.GAIN_RANGE) msg = "Gain must be 0.8–1.25 and both must be numbers."
                else { ThermRepository.setCalibration(id, Calibration(g, offsetC(o))); onDismiss() }
            }) { Text("Save") }
        },
        dismissButton = {
            Row {
                TextButton(onClick = { ThermRepository.setCalibration(id, Calibration()); onDismiss() }) {
                    Text("Reset", color = C.Muted)
                }
                TextButton(onClick = onDismiss) { Text("Close", color = C.Muted) }
            }
        },
    )
}
