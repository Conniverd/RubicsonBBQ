package no.bbqtherm.core

import java.util.Locale
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Foreground service: keeps scanning while the app is in the background, shows the live
 * temperature in an ongoing notification and raises the target alarm.
 *
 * Each app declares its own subclass in its manifest (the watch adds an Ongoing Activity).
 */
abstract class ThermService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private lateinit var scanner: ThermScanner
    private val nm by lazy { getSystemService(NotificationManager::class.java) }

    /** Watch uses a lower-power scan mode. */
    protected open val lowPowerScan = false

    /** Connect to an iDigit A550 if one is around. Off on the watch: the iDigit takes only one
     *  connection (and beeps on each), so the phone should own it. */
    protected open val useIDigit = true
    private var idigit: IDigitClient? = null

    /** Hook for the watch to attach an Ongoing Activity to the notification. */
    protected open fun decorate(builder: NotificationCompat.Builder, state: ThermState) {}

    private val btReceiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            when (i.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1)) {
                BluetoothAdapter.STATE_ON -> startScan()
                BluetoothAdapter.STATE_OFF -> {
                    scanner.stop(); ThermRepository.setRunning(true, "Bluetooth is off")
                }
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ThermRepository.init(this)
        createChannels()
        if (useIDigit && ThermScanner.hasConnectPermission(this)) idigit = IDigitClient(this, scope)
        scanner = ThermScanner(this, ThermRepository::onReading, idigit?.let { c -> { d -> c.onSeen(d) } })
        ContextCompat.registerReceiver(this, btReceiver, IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED),
            ContextCompat.RECEIVER_NOT_EXPORTED)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopSelf(); return START_NOT_STICKY
            }
            ACTION_SILENCE -> {
                ThermRepository.silence(); return START_STICKY
            }
        }
        val type = if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0
        ServiceCompat.startForeground(this, LIVE_NOTIFICATION_ID, buildLive(ThermRepository.state.value), type)
        if (!running) {
            running = true
            startScan()
            scope.launch { while (isActive) { ThermRepository.tick(); delay(1000) } }
            scope.launch {
                // Update the ongoing notification only when what it shows changes.
                ThermRepository.state.map { st -> statusText(st) to st.battery(st.selected) }
                    .distinctUntilChanged()
                    .collectLatest { nm.notify(LIVE_NOTIFICATION_ID, buildLive(ThermRepository.state.value)) }
            }
            idigit?.let { client ->
                scope.launch {
                    // Follow the "iDigit" switch: off disconnects at once and leaves it for another device.
                    ThermRepository.state.map { it.idigitEnabled }.distinctUntilChanged().collect { on ->
                        client.setEnabled(on)
                        ThermRepository.setIDigitStatus(if (on) LinkStatus.SEARCHING else LinkStatus.OFF)
                    }
                }
            }
            scope.launch {
                // The chosen alarm sound loops on the alarm stream until silenced.
                ThermRepository.state.map { it.alarmActive to it.alarmTone }.distinctUntilChanged()
                    .collect { (active, tone) ->
                        if (active) AlarmSound.ring(this@ThermService, tone)
                        else if (AlarmSound.isRinging) AlarmSound.stop()
                    }
            }
            scope.launch {
                ThermRepository.state.map { it.alarmActive }.distinctUntilChanged().collectLatest { active ->
                    // Re-post while active so phone and watch keep buzzing until silenced.
                    while (active && isActive) {
                        nm.notify(NOTIF_ALARM, buildAlarm(ThermRepository.state.value))
                        delay(ALARM_REPEAT_MS)
                    }
                    if (!active) nm.cancel(NOTIF_ALARM)
                }
            }
        }
        return START_STICKY
    }

    private var running = false

    private fun startScan() {
        val err = scanner.start(lowPowerScan)
        ThermRepository.setRunning(true, err)
    }

    override fun onDestroy() {
        scanner.stop()
        idigit?.stop()
        unregisterReceiver(btReceiver)
        scope.cancel()
        AlarmSound.stop()
        nm.cancel(NOTIF_ALARM)
        ThermRepository.setRunning(false)
        running = false
        super.onDestroy()
    }

    private fun createChannels() {
        nm.createNotificationChannel(
            NotificationChannel(CH_LIVE, "Live temperature", NotificationManager.IMPORTANCE_LOW).apply {
                setShowBadge(false)
            })
        // The old channel played the system alarm sound; the app now plays its own (AlarmSound),
        // and a channel's sound can't be changed after creation, so it's replaced.
        nm.deleteNotificationChannel("alarm")
        nm.createNotificationChannel(
            NotificationChannel(CH_ALARM, "Target reached", NotificationManager.IMPORTANCE_HIGH).apply {
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 600, 300, 600, 300, 600)
                setSound(null, null)
            })
    }

    protected fun openApp(): PendingIntent? = packageManager.getLaunchIntentForPackage(packageName)?.let {
        PendingIntent.getActivity(this, 0, it, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    private fun selfAction(action: String, code: Int) = PendingIntent.getService(
        this, code, Intent(this, javaClass).setAction(action),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

    /** Every live probe, e.g. "Rub 96.1° → 96 · iD1 54.0° · iD2 61.7°"; else the selected probe's status. */
    protected fun statusText(s: ThermState): String {
        val live = ProbeId.entries.mapNotNull { id ->
            s.current(id)?.let { c ->
                val short = if (s.probes.count { (pid, _) -> s.current(pid) != null } == 1) id.label else id.short
                short + " " + s.fmt(c, withUnit = false) +
                    (s.probe(id).target?.let { t -> " → ${s.targetText(t)}" } ?: "")
            }
        }
        if (live.isNotEmpty()) return live.joinToString(" · ")
        return when (s.status) {
            Status.LIVE -> s.fmt(s.current)
            Status.SEARCHING -> s.error ?: "Searching for thermometers…"
            Status.NO_PROBE -> "No probe plugged in"
            Status.STALE -> "Signal lost"
            Status.STOPPED -> "Stopped"
            Status.OFF -> if (s.visible.isEmpty()) "No thermometer turned on" else "Turned off"
        }
    }

    private fun buildLive(s: ThermState): Notification {
        val detail = buildList {
            s.etaMinutes?.let { add("${s.selected.label} ETA ${it.toInt()} min") }
            s.ratePerMin?.let { add(String.format(Locale.ROOT, "%+.1f°/min", Math.round(s.dispDelta(it) * 10) / 10.0 + 0.0)) }
            s.battery(s.selected)?.let { add("battery $it%") }
        }.joinToString(" · ")
        val b = NotificationCompat.Builder(this, CH_LIVE)
            .setSmallIcon(R.drawable.ic_stat_thermo)
            .setContentTitle(statusText(s))
            .setContentText(detail.ifEmpty { "BBQ Thermometer" })
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_STATUS)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setContentIntent(openApp())
            .addAction(0, "Stop", selfAction(ACTION_STOP, 1))
        decorate(b, s)
        return b.build()
    }

    private fun buildAlarm(s: ThermState): Notification =
        NotificationCompat.Builder(this, CH_ALARM)
            .setSmallIcon(R.drawable.ic_stat_thermo)
            .setContentTitle("Target reached: " + s.ringing.joinToString(", ") { "${it.label} ${s.fmt(s.current(it))}" })
            .setContentText(s.ringing.joinToString(", ") { "${it.label} target ${s.targetText(s.probe(it).target)}${s.unit}" })
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setContentIntent(openApp())
            .setDeleteIntent(selfAction(ACTION_SILENCE, 2))
            .addAction(0, "Silence", selfAction(ACTION_SILENCE, 3))
            .setAutoCancel(true)
            .build()

    companion object {
        const val ACTION_STOP = "no.bbqtherm.STOP"
        const val ACTION_SILENCE = "no.bbqtherm.SILENCE"
        private const val CH_LIVE = "live"
        private const val CH_ALARM = "alarm_v2"
        const val LIVE_NOTIFICATION_ID = 1
        private const val NOTIF_ALARM = 2
        private const val ALARM_REPEAT_MS = 15_000L

        fun start(context: Context, cls: Class<out ThermService>) =
            ContextCompat.startForegroundService(context, Intent(context, cls))

        fun stop(context: Context, cls: Class<out ThermService>) =
            context.startService(Intent(context, cls).setAction(ACTION_STOP))
    }
}
