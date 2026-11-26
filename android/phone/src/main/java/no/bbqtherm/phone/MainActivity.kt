package no.bbqtherm.phone

import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.provider.Settings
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
