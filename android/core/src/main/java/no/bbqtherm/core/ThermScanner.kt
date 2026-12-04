package no.bbqtherm.core

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.os.ParcelUuid
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat

/**
 * Listens to advertisements: the Rubicson's carry its readings (nothing is ever written to it);
 * an iDigit's just announce it, and [onIDigit] is told so the client can connect.
 */
class ThermScanner(
    private val context: Context,
    private val onReading: (Reading) -> Unit,
    private val onIDigit: ((BluetoothDevice) -> Unit)? = null,
) {
    private val adapter get() = context.getSystemService(BluetoothManager::class.java)?.adapter
    private var callback: ScanCallback? = null

    companion object {
        /** Runtime permissions needed for scanning on this Android version. */
        fun requiredPermissions(): Array<String> = buildList {
            if (Build.VERSION.SDK_INT >= 31) {
                add(Manifest.permission.BLUETOOTH_SCAN)
                add(Manifest.permission.BLUETOOTH_CONNECT)  // the iDigit must be connected to
            } else add(Manifest.permission.ACCESS_FINE_LOCATION)
            if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
        }.toTypedArray()

        fun hasScanPermission(context: Context): Boolean {
            val needed = if (Build.VERSION.SDK_INT >= 31) Manifest.permission.BLUETOOTH_SCAN
            else Manifest.permission.ACCESS_FINE_LOCATION
            return ContextCompat.checkSelfPermission(context, needed) == PackageManager.PERMISSION_GRANTED
        }

        fun hasConnectPermission(context: Context): Boolean = Build.VERSION.SDK_INT < 31 ||
            ContextCompat.checkSelfPermission(context, Manifest.permission.BLUETOOTH_CONNECT) ==
            PackageManager.PERMISSION_GRANTED
    }

    /** Returns null on success, or a user-readable reason it could not start. */
    @SuppressLint("MissingPermission")
    fun start(lowPower: Boolean = false): String? {
        val a = adapter ?: return "This device has no Bluetooth"
        if (!a.isEnabled) return "Bluetooth is off"
        if (!hasScanPermission(context)) return "Bluetooth permission not granted"
        val scanner = a.bluetoothLeScanner ?: return "Bluetooth is off"
        stop()
        val filters = buildList {
            add(ScanFilter.Builder().setManufacturerData(Thermo.COMPANY_ID, ByteArray(0)).build())
            add(ScanFilter.Builder().setDeviceName("THERMSmart-Sensor").build())
            if (onIDigit != null) add(ScanFilter.Builder()
                .setServiceUuid(ParcelUuid(IDigitProtocol.ADVERTISED_SERVICE)).build())
        }
        val settings = ScanSettings.Builder()
            .setScanMode(if (lowPower) ScanSettings.SCAN_MODE_BALANCED else ScanSettings.SCAN_MODE_LOW_LATENCY)
            .setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES)
            .setReportDelay(0)
            .build()
        val cb = object : ScanCallback() {
            override fun onScanResult(callbackType: Int, result: ScanResult) = handle(result)
            override fun onBatchScanResults(results: MutableList<ScanResult>) = results.forEach(::handle)
            override fun onScanFailed(errorCode: Int) {
                ThermRepository.setRunning(true, "Bluetooth scan failed (code $errorCode)")
            }
        }
        return try {
            scanner.startScan(filters, settings, cb)
            callback = cb
            null
        } catch (e: SecurityException) {
            "Bluetooth permission not granted"
        }
    }

    @SuppressLint("MissingPermission")
    private fun handle(result: ScanResult) {
        val rec = result.scanRecord
        val data = rec?.getManufacturerSpecificData(Thermo.COMPANY_ID)
        if (data != null) {
            Thermo.decode(result.device.address, result.rssi, data)?.let(onReading)
            return
        }
        val name = rec?.deviceName ?: runCatching { result.device.name }.getOrNull()
        val isIDigit = name?.startsWith(IDigitProtocol.NAME_PREFIX) == true ||
            rec?.serviceUuids?.contains(ParcelUuid(IDigitProtocol.ADVERTISED_SERVICE)) == true
        if (isIDigit) onIDigit?.invoke(result.device)
    }

    @SuppressLint("MissingPermission")
    fun stop() {
        val cb = callback ?: return
        callback = null
        try {
            adapter?.bluetoothLeScanner?.stopScan(cb)
        } catch (_: Exception) {
        }
    }
}
