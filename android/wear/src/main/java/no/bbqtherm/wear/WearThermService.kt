package no.bbqtherm.wear

import androidx.core.app.NotificationCompat
import androidx.wear.ongoing.OngoingActivity
import androidx.wear.ongoing.Status
import no.bbqtherm.core.R
import no.bbqtherm.core.ThermService
import no.bbqtherm.core.ThermState

/** Adds an Ongoing Activity so the temperature shows on the watch face and in the recents/launcher. */
class WearThermService : ThermService() {
    // The thermometer advertises every 1-2 s; a balanced scan still catches it every few seconds
    // and is much kinder to the watch battery.
    override val lowPowerScan = true

    // The iDigit allows one connection (and beeps on each); leave it to the phone.
    override val useIDigit = false

    override fun decorate(builder: NotificationCompat.Builder, state: ThermState) {
        val touch = openApp() ?: return
        OngoingActivity.Builder(applicationContext, LIVE_NOTIFICATION_ID, builder)
            .setStaticIcon(R.drawable.ic_stat_thermo)
            .setTouchIntent(touch)
            .setStatus(Status.Builder().addTemplate(statusText(state)).build())
            .build()
            .apply(applicationContext)
    }
}
