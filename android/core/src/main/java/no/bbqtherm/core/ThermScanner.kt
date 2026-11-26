package no.bbqtherm.core

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat

/** Listens to the thermometer's advertisements. No connection, nothing is ever written. */
class ThermScanner(private val context: Context, private val onReading: (Reading) -> Unit) {
    private val adapter get() = context.getSystemService(BluetoothManager::class.java)?.adapter
    private var callback: ScanCallback? = null

    companion object {
        /** Runtime permissions needed for scanning on this Android version. */
        fun requiredPermissions(): Array<String> = buildList {
            if (Build.VERSION.SDK_INT >= 31) add(Manifest.permission.BLUETOOTH_SCAN)
            else add(Manifest.permission.ACCESS_FINE_LOCATION)
            if (Build.VERSION.SDK_INT >= 33) add(Manifest.permission.POST_NOTIFICATIONS)
        }.toTypedArray()

        fun hasScanPermission(context: Context): Boolean {
            val needed = if (Build.VERSION.SDK_INT >= 31) Manifest.permission.BLUETOOTH_SCAN
            else Manifest.permission.ACCESS_FINE_LOCATION
            return ContextCompat.checkSelfPermission(context, needed) == PackageManager.PERMISSION_GRANTED
        }
    }

    /** Returns null on success, or a user-readable reason it could not start. */
    @SuppressLint("MissingPermission")
    fun start(lowPower: Boolean = false): String? {
        val a = adapter ?: return "This device has no Bluetooth"
        if (!a.isEnabled) return "Bluetooth is off"
        if (!hasScanPermission(context)) return "Bluetooth permission not granted"
        val scanner = a.bluetoothLeScanner ?: return "Bluetooth is off"
        stop()
        val filters = listOf(
            ScanFilter.Builder().setManufacturerData(Thermo.COMPANY_ID, ByteArray(0)).build(),
            ScanFilter.Builder().setDeviceName("THERMSmart-Sensor").build(),
        )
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

    private fun handle(result: ScanResult) {
        val data = result.scanRecord?.getManufacturerSpecificData(Thermo.COMPANY_ID) ?: return
        Thermo.decode(result.device.address, result.rssi, data)?.let(onReading)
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
