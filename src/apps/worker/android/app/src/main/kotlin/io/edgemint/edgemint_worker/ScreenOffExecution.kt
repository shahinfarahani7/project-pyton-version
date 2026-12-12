package io.edgemint.edgemint_worker

import android.content.Intent
import android.net.wifi.WifiManager
import android.os.Build

internal enum class ScreenOffLock {
    Cpu,
    Wifi,
}

internal enum class ScreenOffPause {
    Ignore,
    RefreshLocks,
    StartWatch,
}

/**
 * Screen-off keeps the current task running.
 *
 * Android drops CPU and Wi-Fi performance when the display turns off. The
 * foreground service must refresh both locks and must not stop. A second
 * service start while one is already queued is rejected: that arms another
 * foreground deadline and the system can kill the process.
 */
internal object ScreenOffExecution {
    const val wakeLockHoldMs = 6L * 60L * 60L * 1000L

    fun isScreenOff(action: String?): Boolean = action == Intent.ACTION_SCREEN_OFF

    fun locksToHold(serviceActive: Boolean): Set<ScreenOffLock> {
        if (!serviceActive) {
            return emptySet()
        }
        return setOf(ScreenOffLock.Cpu, ScreenOffLock.Wifi)
    }

    fun refreshDelayMs(holdMs: Long = wakeLockHoldMs): Long {
        val marginMs = 60L * 1000L
        val delay = holdMs - marginMs
        return if (delay > 0L) delay else holdMs / 2
    }

    @Suppress("DEPRECATION")
    fun wifiLockMode(sdkInt: Int): Int {
        return if (sdkInt >= Build.VERSION_CODES.Q) {
            WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        } else {
            WifiManager.WIFI_MODE_FULL_HIGH_PERF
        }
    }

    fun onActivityPause(
        watching: Boolean,
        serviceActive: Boolean,
        startQueued: Boolean,
    ): ScreenOffPause {
        if (serviceActive) {
            return ScreenOffPause.RefreshLocks
        }
        if (startQueued || !watching) {
            return ScreenOffPause.Ignore
        }
        return ScreenOffPause.StartWatch
    }
}
