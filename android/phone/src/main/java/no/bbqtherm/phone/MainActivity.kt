package no.bbqtherm.phone

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import no.bbqtherm.core.ThermRepository
import no.bbqtherm.core.ThermScanner
import no.bbqtherm.core.ThermService

class MainActivity : ComponentActivity() {
    private var permissionsDenied by mutableStateOf(false)

    private val askPermissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        if (ThermScanner.hasScanPermission(this)) startMonitoring() else permissionsDenied = true
    }

    /** Calibration export/import: a JSON file the Windows app reads and writes too. */
    private val exportCal = registerForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { uri ->
        if (uri == null) return@registerForActivityResult
        val ok = runCatching {
            contentResolver.openOutputStream(uri, "wt")!!.use { it.write(ThermRepository.exportCalibration().toByteArray()) }
        }.isSuccess
        toast(if (ok) "Calibration exported" else "Could not save the file")
    }

    private val importCal = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) return@registerForActivityResult
        val msg = try {
            val text = contentResolver.openInputStream(uri)!!.use { it.readBytes().toString(Charsets.UTF_8) }
            "Imported calibration for " + ThermRepository.importCalibration(text).joinToString(", ") { it.label }
        } catch (e: IllegalArgumentException) {
            e.message ?: "Not a calibration file"
        } catch (e: Exception) {
            "Could not read the file"
        }
        toast(msg)
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ThermRepository.init(this)
        setContent {
            PhoneApp(
                permissionsDenied = permissionsDenied,
                onStart = ::requestAndStart,
                onStop = { ThermService.stop(this, PhoneThermService::class.java) },
                onOpenBluetoothSettings = { startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS)) },
                onOpenAppSettings = {
                    startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                        .setData(android.net.Uri.fromParts("package", packageName, null)))
                },
                onExportCalibration = {
                    exportCal.launch("bbq-calibration-" +
                        java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.ROOT).format(java.util.Date()) + ".json")
                },
                onImportCalibration = { importCal.launch(arrayOf("application/json", "text/plain", "application/octet-stream")) },
            )
        }
        if (!ThermRepository.state.value.running) requestAndStart()
    }

    private fun requestAndStart() {
        val missing = ThermScanner.requiredPermissions().filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isEmpty()) startMonitoring() else askPermissions.launch(missing.toTypedArray())
    }

    private fun startMonitoring() {
        permissionsDenied = false
        ThermService.start(this, PhoneThermService::class.java)
    }
}
