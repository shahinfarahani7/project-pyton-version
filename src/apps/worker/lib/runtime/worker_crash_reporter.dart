import 'dart:async';

import 'package:flutter/foundation.dart';

import 'worker_event_recorder.dart';
import 'worker_pipeline_log.dart';

/// Records uncaught Flutter, platform-dispatcher and zone errors as `fatal`
/// events so they reach the operations Logs page.
abstract final class WorkerCrashReporter {
  static void install() {
    WorkerEventRecorder.instance ??= WorkerEventRecorder(
      store: InMemoryWorkerEventQueueStore(),
    );
    final previousFlutterHandler = FlutterError.onError;
    FlutterError.onError = (details) {
      recordFatal(
        'flutter.error',
        details.exceptionAsString(),
        details.exception,
        details.stack,
        reason: details.library,
      );
      if (previousFlutterHandler != null) {
        previousFlutterHandler(details);
      } else {
        FlutterError.presentError(details);
      }
    };
    final previousPlatformHandler = PlatformDispatcher.instance.onError;
    PlatformDispatcher.instance.onError = (error, stack) {
      recordFatal('platform.uncaught', 'Uncaught platform error', error, stack);
      return previousPlatformHandler?.call(error, stack) ?? true;
    };
  }

  /// Runs [body] in a guarded zone; zone errors are recorded as crashes.
  static void runGuarded(Future<void> Function() body) {
    runZonedGuarded(body, (error, stack) {
      recordFatal('zone.uncaught', 'Uncaught async error', error, stack);
    });
  }

  static void recordFatal(
    String eventCode,
    String message,
    Object error,
    StackTrace? stack, {
    String? reason,
  }) {
    debugPrint('[EdgeMint|${WorkerPipelineLog.crash}|FATAL] $eventCode: $error');
    final recorder = WorkerEventRecorder.instance;
    if (recorder == null) {
      return;
    }
    recorder.record(
      level: WorkerEventLevel.fatal,
      phase: WorkerPipelineLog.crash,
      message: message,
      eventCode: eventCode,
      outcome: WorkerEventOutcome.failure,
      error: error,
      stackTrace: stack,
      attributes: {'reason': ?reason},
    );
    unawaited(recorder.persistNow());
  }
}
