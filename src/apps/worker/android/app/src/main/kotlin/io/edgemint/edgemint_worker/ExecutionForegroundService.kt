package io.edgemint.edgemint_worker

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner

class ExecutionForegroundService : Service() {
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var enteredForeground = false
    private var stopping = false
    private var screenReceiverRegistered = false
    private var shownAssignmentId = "unknown"
    private val mainHandler = Handler(Looper.getMainLooper())
    private val refreshLocks = Runnable {
        if (!stopping) {
            holdExecutionLocks(forceRefresh = true)
        }
    }
    private val screenReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (!ScreenOffExecution.isScreenOff(intent?.action) || stopping) {
                return
            }
            Log.i(TAG, "Screen off; continuing the current task")
            holdForScreenOff()
        }
    }

    val isStopping: Boolean
        get() = stopping

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        ensureChannel()
        // Meet the system deadline before any later command work.
        enterForeground(waitingNotification())
        if (!stopping) {
            registerScreenOffReceiver()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startQueued = false
        val delivered = pendingIntent ?: intent
        pendingIntent = null
        val notification = notificationFor(delivered)
        if (!enterForeground(notification)) {
            return START_NOT_STICKY
        }
        if (
            stopRequested ||
            ExecutionForegroundCommands.shouldStopAfterForeground(delivered?.action, watching)
        ) {
            shutdown()
            return START_NOT_STICKY
        }
        holdExecutionLocks(forceRefresh = false)
        return START_STICKY
    }

    override fun onTimeout(startId: Int) {
        // Android kills the process if a timed-out foreground service keeps running.
        Log.w(TAG, "Foreground service timed out; stopping instead of crashing")
        watching = false
        shutdown()
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        onTimeout(startId)
    }

    override fun onDestroy() {
        if (instance == this) {
            instance = null
        }
        releaseExecutionLocks()
        unregisterScreenOffReceiver()
        if (enteredForeground) {
            try {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } catch (error: RuntimeException) {
                Log.w(TAG, "stopForeground during destroy failed", error)
            }
        }
        enteredForeground = false
        super.onDestroy()
    }

    fun holdForScreenOff() {
        if (stopping) {
            return
        }
        holdExecutionLocks(forceRefresh = true)
    }

    fun showTask(assignmentId: String, taskType: String) {
        if (stopping) {
            return
        }
        stopRequested = false
        shownAssignmentId = assignmentId
        if (!enterForeground(buildNotification(assignmentId, taskType, 0))) {
            return
        }
        holdExecutionLocks(forceRefresh = false)
    }

    fun showProgress(progressMilli: Int, detail: String) {
        if (stopping) {
            return
        }
        stopRequested = false
        if (!enterForeground(buildNotification(shownAssignmentId, detail, progressMilli))) {
            return
        }
        holdExecutionLocks(forceRefresh = false)
    }

    fun showWaiting() {
        if (stopping) {
            return
        }
        stopRequested = false
        if (!enterForeground(waitingNotification())) {
            return
        }
        holdExecutionLocks(forceRefresh = false)
    }

    fun shutdown() {
        if (stopping) {
            return
        }
        stopping = true
        stopRequested = true
        pendingIntent = null
        releaseExecutionLocks()
        unregisterScreenOffReceiver()
        if (enteredForeground) {
            try {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } catch (error: RuntimeException) {
                Log.w(TAG, "stopForeground failed", error)
            }
            enteredForeground = false
        }
        stopSelf()
    }

    private fun notificationFor(intent: Intent?): Notification {
        val action = intent?.action
        if (
            action == ExecutionForegroundCommands.WATCH ||
            action == ExecutionForegroundCommands.FINISH_TASK ||
            action == ExecutionForegroundCommands.STOP
        ) {
            return waitingNotification()
        }
        val assignmentId = intent?.getStringExtra(EXTRA_ASSIGNMENT_ID)
        if (!assignmentId.isNullOrBlank()) {
            shownAssignmentId = assignmentId
        }
        val progress = intent?.getIntExtra(EXTRA_PROGRESS, -1) ?: -1
        val detail = intent?.getStringExtra(EXTRA_DETAIL)
        val taskType = intent?.getStringExtra(EXTRA_TASK_TYPE)
        if (progress >= 0 || !detail.isNullOrBlank() || !assignmentId.isNullOrBlank()) {
            val label = detail ?: taskType ?: "mission"
            return buildNotification(shownAssignmentId, label, progress.coerceAtLeast(0))
        }
        return waitingNotification()
    }

    private fun holdExecutionLocks(forceRefresh: Boolean) {
        if (stopping) {
            return
        }
        val locks = ScreenOffExecution.locksToHold(serviceActive = true)
        var refreshedCpu = false
        if (ScreenOffLock.Cpu in locks && (forceRefresh || wakeLock?.isHeld != true)) {
            refreshedCpu = replaceCpuWakeLock()
        }
        if (ScreenOffLock.Wifi in locks && (forceRefresh || wifiLock?.isHeld != true)) {
            replaceWifiLock()
        }
        if (refreshedCpu) {
            scheduleLockRefresh()
        }
    }

    private fun replaceCpuWakeLock(): Boolean {
        return try {
            val powerManager = getSystemService(POWER_SERVICE) as PowerManager
            val fresh = powerManager.newWakeLock(
                PowerManager.PARTIAL_WAKE_LOCK,
                "edgemint:task-execution",
            ).apply {
                setReferenceCounted(false)
                acquire(ScreenOffExecution.wakeLockHoldMs)
            }
            val previous = wakeLock
            wakeLock = fresh
            releaseHeld(previous)
            true
        } catch (error: RuntimeException) {
            Log.w(TAG, "Could not acquire the task wake lock", error)
            false
        }
    }

    private fun replaceWifiLock() {
        try {
            val wifi = applicationContext.getSystemService(WIFI_SERVICE) as WifiManager
            val fresh = wifi.createWifiLock(
                ScreenOffExecution.wifiLockMode(Build.VERSION.SDK_INT),
                "edgemint:task-network",
            ).apply {
                setReferenceCounted(false)
                acquire()
            }
            val previous = wifiLock
            wifiLock = fresh
            releaseHeld(previous)
        } catch (error: RuntimeException) {
            Log.w(TAG, "Could not acquire the task wifi lock", error)
        }
    }

    private fun releaseHeld(lock: PowerManager.WakeLock?) {
        if (lock?.isHeld == true) {
            try {
                lock.release()
            } catch (error: RuntimeException) {
                Log.w(TAG, "Could not release the task wake lock", error)
            }
        }
    }

    private fun releaseHeld(lock: WifiManager.WifiLock?) {
        if (lock?.isHeld == true) {
            try {
                lock.release()
            } catch (error: RuntimeException) {
                Log.w(TAG, "Could not release the task wifi lock", error)
            }
        }
    }

    private fun releaseExecutionLocks() {
        mainHandler.removeCallbacks(refreshLocks)
        val cpu = wakeLock
        val wifi = wifiLock
        wakeLock = null
        wifiLock = null
        releaseHeld(cpu)
        releaseHeld(wifi)
    }

    private fun scheduleLockRefresh() {
        mainHandler.removeCallbacks(refreshLocks)
        mainHandler.postDelayed(refreshLocks, ScreenOffExecution.refreshDelayMs())
    }

    private fun registerScreenOffReceiver() {
        if (screenReceiverRegistered) {
            return
        }
        val filter = IntentFilter(Intent.ACTION_SCREEN_OFF)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(screenReceiver, filter, RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(screenReceiver, filter)
        }
        screenReceiverRegistered = true
    }

    private fun unregisterScreenOffReceiver() {
        if (!screenReceiverRegistered) {
            return
        }
        screenReceiverRegistered = false
        try {
            unregisterReceiver(screenReceiver)
        } catch (error: IllegalArgumentException) {
            Log.w(TAG, "Screen-off receiver was already unregistered", error)
        }
    }

    private fun enterForeground(notification: Notification): Boolean {
        ensureChannel()
        return try {
            ServiceCompat.startForeground(
                this,
                NOTIFICATION_ID,
                notification,
                ExecutionForegroundCommands.foregroundServiceType(Build.VERSION.SDK_INT),
            )
            enteredForeground = true
            true
        } catch (error: Exception) {
            Log.w(TAG, "Could not enter the foreground", error)
            enteredForeground = false
            stopRequested = true
            stopping = true
            stopSelf()
            false
        }
    }

    private fun waitingNotification(): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("FibonAI is waiting for a task")
            .setContentText("The screen can stay locked.")
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    private fun ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return
        }
        val manager = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(
            CHANNEL_ID,
            "EdgeMint Worker",
            NotificationManager.IMPORTANCE_LOW,
        )
        channel.description = "Visible status while verified work runs on this device"
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(
        assignmentId: String,
        detail: String,
        progressMilli: Int,
    ): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("EdgeMint mission active")
            .setContentText("$detail • ${progressMilli / 10}% • $assignmentId")
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    companion object {
        private const val TAG = "ExecutionForegroundService"
        const val CHANNEL_ID = "edgemint_worker_execution"
        const val NOTIFICATION_ID = 40100
        const val EXTRA_ASSIGNMENT_ID = "assignmentId"
        const val EXTRA_TASK_TYPE = "taskType"
        const val EXTRA_PROGRESS = "progressMilli"
        const val EXTRA_DETAIL = "detail"

        @Volatile
        private var instance: ExecutionForegroundService? = null

        @Volatile
        private var watching = false

        @Volatile
        private var stopRequested = false

        @Volatile
        private var startQueued = false

        @Volatile
        private var pendingIntent: Intent? = null

        fun holdThroughScreenOff(context: Context) {
            when (
                ScreenOffExecution.onActivityPause(
                    watching = watching,
                    serviceActive = liveService() != null,
                    startQueued = startQueued,
                )
            ) {
                ScreenOffPause.Ignore -> Unit
                ScreenOffPause.RefreshLocks -> liveService()?.holdForScreenOff()
                ScreenOffPause.StartWatch -> watch(context)
            }
        }

        fun allowWhileLocked(context: Context) {
            try {
                if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
                    return
                }
                val activity = context as? Activity ?: return
                if (activity.isFinishing || activity.isDestroyed) {
                    return
                }
                val owner = activity as? LifecycleOwner
                if (owner != null && !owner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
                    return
                }
                val powerManager = activity.getSystemService(POWER_SERVICE) as PowerManager
                if (powerManager.isIgnoringBatteryOptimizations(activity.packageName)) {
                    return
                }
                val intent = Intent(
                    Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:${activity.packageName}"),
                )
                activity.startActivity(intent)
            } catch (error: Exception) {
                Log.w(TAG, "Battery-optimization prompt was not shown", error)
            }
        }

        fun watch(context: Context) {
            watching = true
            stopRequested = false
            dispatch(
                context,
                Intent(context, ExecutionForegroundService::class.java).apply {
                    action = ExecutionForegroundCommands.WATCH
                },
            )
        }

        fun finishTask(context: Context) {
            if (!watching) {
                // A start may already be queued. Stop after startForeground instead
                // of launching a second service that Android can kill the process for.
                stopRequested = true
            }
            dispatch(
                context,
                Intent(context, ExecutionForegroundService::class.java).apply {
                    action = ExecutionForegroundCommands.FINISH_TASK
                },
            )
        }

        fun start(context: Context, assignmentId: String, taskType: String) {
            stopRequested = false
            dispatch(
                context,
                Intent(context, ExecutionForegroundService::class.java).apply {
                    putExtra(EXTRA_ASSIGNMENT_ID, assignmentId)
                    putExtra(EXTRA_TASK_TYPE, taskType)
                },
            )
        }

        fun update(context: Context, progressMilli: Int, detail: String) {
            stopRequested = false
            dispatch(
                context,
                Intent(context, ExecutionForegroundService::class.java).apply {
                    putExtra(EXTRA_PROGRESS, progressMilli)
                    putExtra(EXTRA_DETAIL, detail)
                },
            )
        }

        fun stop(context: Context) {
            watching = false
            stopRequested = true
            val running = liveService()
            if (running != null) {
                running.shutdown()
                return
            }
            // A start may already be queued. onStartCommand sees stopRequested,
            // calls startForeground, then stops. Do not start another service.
        }

        private fun liveService(): ExecutionForegroundService? {
            val running = instance
            if (running == null || running.isStopping) {
                return null
            }
            return running
        }

        private fun dispatch(context: Context, intent: Intent) {
            val running = liveService()
            if (running != null) {
                deliver(running, intent)
                return
            }
            if (
                ExecutionForegroundCommands.launch(
                    intent.action,
                    serviceRunning = false,
                ) == ForegroundLaunch.Ignore
            ) {
                return
            }
            if (startQueued) {
                pendingIntent = intent
                return
            }
            startQueued = true
            pendingIntent = intent
            try {
                val app = context.applicationContext
                ContextCompat.startForegroundService(app, intent)
            } catch (error: Exception) {
                startQueued = false
                pendingIntent = null
                Log.w(TAG, "Foreground start was rejected", error)
            }
        }

        private fun deliver(running: ExecutionForegroundService, intent: Intent) {
            when (intent.action) {
                ExecutionForegroundCommands.WATCH,
                ExecutionForegroundCommands.FINISH_TASK,
                -> {
                    if (
                        ExecutionForegroundCommands.shouldStopAfterForeground(
                            intent.action,
                            watching,
                        )
                    ) {
                        running.shutdown()
                    } else {
                        running.showWaiting()
                    }
                }
                else -> {
                    val assignmentId = intent.getStringExtra(EXTRA_ASSIGNMENT_ID)
                    val progress = intent.getIntExtra(EXTRA_PROGRESS, -1)
                    if (!assignmentId.isNullOrBlank()) {
                        val taskType = intent.getStringExtra(EXTRA_TASK_TYPE) ?: "mission"
                        running.showTask(assignmentId, taskType)
                    } else if (progress >= 0) {
                        val detail = intent.getStringExtra(EXTRA_DETAIL) ?: "running"
                        running.showProgress(progress, detail)
                    } else {
                        running.showWaiting()
                    }
                }
            }
        }
    }
}
