package io.edgemint.edgemint_worker

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Native file work for signed model package installs. Every call runs on its
 * own pooled thread, so a long decode never blocks the UI thread and a
 * `cancel` call is never queued behind the job it cancels.
 */
class ModelPackagePlugin(private val context: Context) : MethodChannel.MethodCallHandler {
    private val executor = Executors.newCachedThreadPool()
    private val main = Handler(Looper.getMainLooper())
    private val cancelled = ConcurrentHashMap<String, AtomicBoolean>()

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "cancel" -> {
                call.argument<String>("jobId")?.let { cancelled[it]?.set(true) }
                result.success(null)
            }
            "availableBytes" -> run(result) { StatFs(path(call, "path").path).availableBytes }
            "decodeChunk" -> job(call, result) { isCancelled ->
                val decoded = DurableFiles.decodeChunk(
                    source = path(call, "source"),
                    target = path(call, "target"),
                    offset = long(call, "offset"),
                    expectedSize = long(call, "expectedSize"),
                    windowLogMax = call.argument<Int>("windowLogMax") ?: error("windowLogMax"),
                    isCancelled = isCancelled,
                )
                mapOf(
                    "sha256" to decoded.sha256,
                    "bytesWritten" to decoded.bytesWritten,
                    "bytesRead" to decoded.bytesRead,
                )
            }
            "sha256Range" -> job(call, result) { isCancelled ->
                DurableFiles.sha256(path(call, "path"), long(call, "offset"), long(call, "length"), isCancelled)
            }
            "truncate" -> run(result) { DurableFiles.truncate(path(call, "path"), long(call, "length")); null }
            "syncFile" -> run(result) { DurableFiles.syncFile(path(call, "path")); null }
            "writeFileDurably" -> run(result) {
                DurableFiles.writeFile(path(call, "path"), call.argument<ByteArray>("bytes") ?: error("bytes"))
                null
            }
            "renameDurably" -> run(result) { DurableFiles.rename(path(call, "from"), path(call, "to")); null }
            else -> result.notImplemented()
        }
    }

    private fun path(call: MethodCall, key: String): File {
        val value = call.argument<String>(key) ?: error("Missing $key")
        val file = File(value).canonicalFile
        val root = context.filesDir.parentFile?.canonicalFile ?: error("No app data directory")
        if (!file.path.startsWith(root.path + File.separator)) error("$key is outside app storage")
        return file
    }

    private fun long(call: MethodCall, key: String): Long =
        (call.argument<Number>(key) ?: error("Missing $key")).toLong()

    private fun run(result: MethodChannel.Result, work: () -> Any?) {
        executor.execute {
            try {
                val value = work()
                main.post { result.success(value) }
            } catch (error: ChunkDecodeException) {
                main.post { result.error(error.code, error.message, null) }
            } catch (error: Exception) {
                main.post { result.error("IO_FAILED", error.message ?: error.javaClass.simpleName, null) }
            }
        }
    }

    private fun job(call: MethodCall, result: MethodChannel.Result, work: (() -> Boolean) -> Any?) {
        val jobId = call.argument<String>("jobId") ?: return result.error("BAD_ARGS", "Missing jobId", null)
        val flag = AtomicBoolean(false)
        if (cancelled.putIfAbsent(jobId, flag) != null) {
            return result.error("BAD_ARGS", "Job $jobId is already running", null)
        }
        run(result) {
            try {
                work { flag.get() }
            } finally {
                cancelled.remove(jobId)
            }
        }
    }

    companion object {
        private const val CHANNEL = "io.edgemint/model_package"

        fun registerWith(flutterEngine: FlutterEngine, context: Context) {
            val channel = MethodChannel(flutterEngine.dartExecutor.binaryMessenger, CHANNEL)
            channel.setMethodCallHandler(ModelPackagePlugin(context.applicationContext))
        }
    }
}
