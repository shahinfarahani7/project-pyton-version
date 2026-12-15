package io.edgemint.edgemint_worker

import android.content.Intent
import android.net.wifi.WifiManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ScreenOffExecutionTest {
    @Test
    fun screenOffKeepsCpuAndWifiAwake() {
        assertTrue(ScreenOffExecution.isScreenOff(Intent.ACTION_SCREEN_OFF))
        assertEquals(
            setOf(ScreenOffLock.Cpu, ScreenOffLock.Wifi),
            ScreenOffExecution.locksToHold(serviceActive = true),
        )
    }

    @Test
    fun screenOffDoesNotHoldLocksAfterTheServiceStops() {
        assertTrue(ScreenOffExecution.locksToHold(serviceActive = false).isEmpty())
        assertFalse(ScreenOffExecution.isScreenOff(Intent.ACTION_SCREEN_ON))
    }

    @Test
    fun wakeLockIsRefreshedBeforeItExpires() {
        val hold = ScreenOffExecution.wakeLockHoldMs
        val refresh = ScreenOffExecution.refreshDelayMs(hold)
        assertTrue(refresh > 0L)
        assertTrue(refresh < hold)
    }

    @Test
    @Suppress("DEPRECATION")
    fun wifiStaysAtFullPerformanceWhileTheScreenIsOff() {
        assertEquals(
            WifiManager.WIFI_MODE_FULL_LOW_LATENCY,
            ScreenOffExecution.wifiLockMode(29),
        )
        assertEquals(
            WifiManager.WIFI_MODE_FULL_HIGH_PERF,
            ScreenOffExecution.wifiLockMode(28),
        )
    }

    @Test
    fun pauseRefreshesLocksWhenTheServiceIsAlreadyRunning() {
        assertEquals(
            ScreenOffPause.RefreshLocks,
            ScreenOffExecution.onActivityPause(
                watching = true,
                serviceActive = true,
                startQueued = false,
            ),
        )
        assertEquals(
            ScreenOffPause.RefreshLocks,
            ScreenOffExecution.onActivityPause(
                watching = false,
                serviceActive = true,
                startQueued = false,
            ),
        )
    }

    @Test
    fun pauseDoesNotStartASecondServiceWhileOneIsStarting() {
        assertEquals(
            ScreenOffPause.Ignore,
            ScreenOffExecution.onActivityPause(
                watching = true,
                serviceActive = false,
                startQueued = true,
            ),
        )
    }

    @Test
    fun pauseStartsTheWatchWhenThePhoneIsAvailableAndTheServiceIsDown() {
        assertEquals(
            ScreenOffPause.StartWatch,
            ScreenOffExecution.onActivityPause(
                watching = true,
                serviceActive = false,
                startQueued = false,
            ),
        )
    }

    @Test
    fun pauseLeavesAPhoneThatIsNotTakingWorkAlone() {
        assertEquals(
            ScreenOffPause.Ignore,
            ScreenOffExecution.onActivityPause(
                watching = false,
                serviceActive = false,
                startQueued = false,
            ),
        )
    }
}
