package no.bbqtherm.core

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattDescriptor
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.os.Build
import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.util.UUID

/**
 * iDigit A550 / Clas Ohlson A550 two-probe thermometer (Bluetooth name "GS_xxxx").
 *
 * Unlike the Rubicson it doesn't broadcast readings: we connect, log in and ask. Commands go
 * to characteristic 6303, replies arrive as notifications on 6302, and every packet ends with an
 * XOR of its other bytes. Same protocol as idigit.py in the Windows app, from
 * github.com/1v4r/home-assistant (A550), confirmed against our unit.
 *
 * Only the log-in and read commands are ever sent (A0 A1 AC AA A4, enforced in [IDigitClient.send]).
 * Never A9, which starts/pauses/stops the device's own cook.
 */
object IDigitProtocol {
    const val NAME_PREFIX = "GS_"
    /** 16-bit service id in its advertisement. */
    val ADVERTISED_SERVICE: UUID = UUID.fromString("00006301-0000-1000-8000-00805f9b34fb")
    val SERVICE: UUID = UUID.fromString("00006301-0000-0041-4c50-574953450000")
    val DATA: UUID = UUID.fromString("00006302-0000-0041-4c50-574953450000")
    val CTRL: UUID = UUID.fromString("00006303-0000-0041-4c50-574953450000")
    val CCCD: UUID = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb")
    val ALLOWED = setOf(0xA0, 0xA1, 0xAC, 0xAA, 0xA4)

    fun xor(b: ByteArray, end: Int = b.size): Int {
        var v = 0
        for (i in 0 until end) v = v xor (b[i].toInt() and 0xFF)
        return v
    }

    fun packet(vararg body: Int): ByteArray {
        val b = ByteArray(body.size + 1)
        body.forEachIndexed { i, x -> b[i] = x.toByte() }
        b[body.size] = xor(b, body.size).toByte()
        return b
    }

    fun checksumOk(p: ByteArray) = p.size >= 2 && xor(p, p.size - 1) == (p.last().toInt() and 0xFF)

    fun u(p: ByteArray, i: Int) = p[i].toInt() and 0xFF

    fun requestState() = packet(0xA0, 0x04, 0x0F)
    fun requestToken(nonce: Int) = packet(0xA1, 0x04, nonce)
    fun verifyToken(t: ByteArray, nonce: Int) = packet(
        0xAC, 0x0A, u(t, 4), u(t, 3), u(t, 0), u(t, 5), u(t, 1), u(t, 2), nonce)
    fun setClock(epochSeconds: Long, nonce: Int) = packet(
        0xAA, 0x08, (epochSeconds shr 24).toInt() and 0xFF, (epochSeconds shr 16).toInt() and 0xFF,
        (epochSeconds shr 8).toInt() and 0xFF, epochSeconds.toInt() and 0xFF, nonce)
    fun readProbe(probe: Int, nonce: Int) = packet(0xA4, 0x05, probe, nonce)

    data class ProbeReading(val probe: Int, val tempC: Double?, val battery: Int?)

    /** Decode an 84 (live status) or FF (no probe) reply. Temperatures arrive as whole °F. */
    fun parseReading(p: ByteArray): ProbeReading? {
        if (!checksumOk(p)) return null
        if (u(p, 0) == 0x84 && p.size >= 12) {
            val raw = ((u(p, 9) shl 2) or (u(p, 8) and 0x03)) - 100
            val temp = if (raw <= -50) null else Math.round((raw - 32) * 5.0 / 9.0 * 10) / 10.0 + 0.0
            return ProbeReading((u(p, 3) shr 4) and 0x0F, temp, u(p, 2) and 0x7F)
        }
        if (u(p, 0) == 0xFF && p.size >= 7) return ProbeReading((u(p, 5) and 0xF0) shr 4, null, null)
        return null
    }
}

/**
 * Keeps one connection to the iDigit and polls both probes every [POLL_MS]. It beeps on every
 * connect, so we stay connected rather than reconnecting per reading. Reconnects on loss.
 */
@SuppressLint("MissingPermission")  // callers check BLUETOOTH_CONNECT first
class IDigitClient(private val context: Context, private val scope: CoroutineScope) {
    private var gatt: BluetoothGatt? = null
    private var job: Job? = null
    private var notifications = Channel<ByteArray>(Channel.UNLIMITED)
    private var opDone: CompletableDeferred<Int>? = null
    private var connected: CompletableDeferred<Boolean>? = null
    private var servicesFound: CompletableDeferred<Boolean>? = null
    private var stopped = false
    private var lastAttempt = 0L

    val busy get() = job?.isActive == true

    /** Called by the scanner when an iDigit advertises. Starts a session if we're idle. */
    fun onSeen(device: BluetoothDevice) {
        val pinned = ThermRepository.state.value.idigitAddress
        if (stopped || busy || (pinned != null && pinned != device.address)) return
        val now = System.currentTimeMillis()
        if (now - lastAttempt < RETRY_MS) return  // the scanner reports it every second; don't hammer it
        lastAttempt = now
        job = scope.launch {
            try {
                session(device)
            } catch (e: Exception) {
                Log.w(TAG, "iDigit session ended: $e")
            } finally {
                // stop() has already closed this session's connection; don't touch a newer one
                if (job === coroutineContext[Job]) {
                    closeGatt()
                    if (!stopped) ThermRepository.setIDigitStatus(LinkStatus.LOST)
                }
            }
        }
    }

    fun stop() {
        stopped = true
        job?.cancel()
        closeGatt()
    }

    /** On: connect when the iDigit is next seen. Off: disconnect now and leave it alone. */
    fun setEnabled(on: Boolean) {
        if (on) {
            stopped = false
            lastAttempt = 0L
        } else {
            stop()
        }
    }

    private fun closeGatt() {
        gatt?.let { g -> runCatching { g.disconnect() }; runCatching { g.close() } }
        gatt = null
    }

    private suspend fun session(device: BluetoothDevice) {
        ThermRepository.setIDigitStatus(LinkStatus.CONNECTING)
        notifications = Channel(Channel.UNLIMITED)
        connected = CompletableDeferred()
        servicesFound = CompletableDeferred()
        gatt = device.connectGatt(context, false, callback, BluetoothDevice.TRANSPORT_LE)
        if (withTimeoutOrNull(20_000) { connected!!.await() } != true) error("connect timed out")
        val g = gatt ?: error("closed")
        g.discoverServices()
        if (withTimeoutOrNull(15_000) { servicesFound!!.await() } != true) error("service discovery failed")
        val svc = g.getService(IDigitProtocol.SERVICE) ?: error("not an iDigit")
        val data = svc.getCharacteristic(IDigitProtocol.DATA) ?: error("no data characteristic")
        val ctrl = svc.getCharacteristic(IDigitProtocol.CTRL) ?: error("no control characteristic")
        g.setCharacteristicNotification(data, true)
        writeDescriptor(g, data.getDescriptor(IDigitProtocol.CCCD), BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE)

        // log in
        send(g, ctrl, IDigitProtocol.requestState())
        val st = reply { it[0].toInt() and 0xFF == 0x80 && it.size >= 6 } ?: error("no state reply")
        val nonce = st[4].toInt() and 0xFF
        send(g, ctrl, IDigitProtocol.requestToken(nonce))
        val tk = reply { it[0].toInt() and 0xFF == 0x81 && it.size >= 10 } ?: error("no token reply")
        send(g, ctrl, IDigitProtocol.verifyToken(tk.copyOfRange(2, 8), nonce))
        reply { it[0].toInt() and 0xFF == 0x8C } ?: error("log-in refused")
        send(g, ctrl, IDigitProtocol.setClock(System.currentTimeMillis() / 1000, nonce))
        reply { it[0].toInt() and 0xFF == 0x8A }

        ThermRepository.setIDigitStatus(LinkStatus.CONNECTED, device.address)
        var lastOk = System.currentTimeMillis()
        while (scope.isActive && !stopped) {
            for (probe in 0..1) {
                send(g, ctrl, IDigitProtocol.readProbe(probe, nonce))
                val r = reply { val c = it[0].toInt() and 0xFF; c == 0x84 || c == 0xFF }
                    ?.let(IDigitProtocol::parseReading)
                if (r != null) {
                    lastOk = System.currentTimeMillis()
                    ThermRepository.onIDigitReading(r.probe, r.tempC, r.battery, lastOk)
                }
            }
            if (System.currentTimeMillis() - lastOk > SILENT_LIMIT_MS) error("no replies for ${SILENT_LIMIT_MS / 1000}s")
            delay(POLL_MS)
        }
    }

    /** Wait for a notification matching [match]; others are dropped. */
    private suspend fun reply(match: (ByteArray) -> Boolean): ByteArray? = withTimeoutOrNull(REPLY_TIMEOUT_MS) {
        var p: ByteArray
        do {
            p = notifications.receive()
        } while (!(IDigitProtocol.checksumOk(p) && match(p)))
        p
    }

    @Suppress("DEPRECATION")
    private suspend fun send(g: BluetoothGatt, ch: BluetoothGattCharacteristic, p: ByteArray) {
        require((p[0].toInt() and 0xFF) in IDigitProtocol.ALLOWED) { "refusing to send command ${p[0].toInt() and 0xFF}" }
        val done = CompletableDeferred<Int>().also { opDone = it }
        val ok = if (Build.VERSION.SDK_INT >= 33) {
            g.writeCharacteristic(ch, p, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT) == 0
        } else {
            ch.writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
            ch.value = p
            g.writeCharacteristic(ch)
        }
        if (!ok) error("write not accepted")
        if (withTimeoutOrNull(REPLY_TIMEOUT_MS) { done.await() } != BluetoothGatt.GATT_SUCCESS) error("write failed")
    }

    @Suppress("DEPRECATION")
    private suspend fun writeDescriptor(g: BluetoothGatt, d: BluetoothGattDescriptor?, value: ByteArray) {
        d ?: error("no notification descriptor")
        val done = CompletableDeferred<Int>().also { opDone = it }
        val ok = if (Build.VERSION.SDK_INT >= 33) g.writeDescriptor(d, value) == 0
        else { d.value = value; g.writeDescriptor(d) }
        if (!ok) error("descriptor write not accepted")
        if (withTimeoutOrNull(REPLY_TIMEOUT_MS) { done.await() } != BluetoothGatt.GATT_SUCCESS) error("subscribe failed")
    }

    private val callback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                connected?.complete(true)
            } else {
                connected?.complete(false)
                servicesFound?.complete(false)
                opDone?.complete(-1)
                job?.cancel()
            }
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
            servicesFound?.complete(status == BluetoothGatt.GATT_SUCCESS)
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, ch: BluetoothGattCharacteristic, status: Int) {
            opDone?.complete(status)
        }

        override fun onDescriptorWrite(g: BluetoothGatt, d: BluetoothGattDescriptor, status: Int) {
            opDone?.complete(status)
        }

        override fun onCharacteristicChanged(g: BluetoothGatt, ch: BluetoothGattCharacteristic, value: ByteArray) {
            if (ch.uuid == IDigitProtocol.DATA) notifications.trySend(value.copyOf())
        }

        @Deprecated("Deprecated in Java")
        @Suppress("DEPRECATION")
        override fun onCharacteristicChanged(g: BluetoothGatt, ch: BluetoothGattCharacteristic) {
            if (Build.VERSION.SDK_INT < 33 && ch.uuid == IDigitProtocol.DATA) notifications.trySend(ch.value.copyOf())
        }
    }

    companion object {
        private const val TAG = "IDigit"
        const val POLL_MS = 2_000L
        const val REPLY_TIMEOUT_MS = 3_000L
        const val SILENT_LIMIT_MS = 30_000L
        const val RETRY_MS = 5_000L

        fun bluetoothOn(context: Context) =
            context.getSystemService(BluetoothManager::class.java)?.adapter?.isEnabled == true
    }
}
