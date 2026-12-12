package io.edgemint.edgemint_worker

import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine

class MainActivity : FlutterActivity() {
    override fun onPause() {
        // Screen-off and leaving the app both pass through here, while this
        // activity can still start a foreground service.
        ExecutionForegroundService.holdThroughScreenOff(this)
        super.onPause()
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        WorkerRuntimePlugin.registerWith(flutterEngine, this)
        OcrRuntimePlugin.registerWith(flutterEngine, this)
        ImageSegmenterPlugin.registerWith(flutterEngine, this)
        ModelPackagePlugin.registerWith(flutterEngine, this)
    }
}
