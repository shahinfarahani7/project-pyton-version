import 'package:flutter/foundation.dart';

import 'worker_event_recorder.dart';

/// Structured pipeline logs visible in `flutter run` terminal output.
///
/// [info] stays on the device: existing info lines can carry prompt or response
/// previews. [error], [warn], [success], [failure] and [event] are also queued
/// for upload to the operations Logs page through [WorkerEventRecorder.instance].
abstract final class WorkerPipelineLog {
  static const boot = 'BOOT';
  static const enroll = 'ENROLL';
  static const model = 'MODEL';
  static const heartbeat = 'HEARTBEAT';
  static const assign = 'ASSIGN';
  static const exec = 'EXEC';
  static const api = 'API';
  static const network = 'NETWORK';
  static const device = 'DEVICE';
  static const crash = 'CRASH';

  static void info(String phase, String message) {
    debugPrint('[EdgeMint|$phase] $message');
  }

  static void error(
    String phase,
    String message, [
    Object? error,
    StackTrace? stackTrace,
  ]) {
    debugPrint('[EdgeMint|$phase|ERROR] $message${error != null ? ': $error' : ''}');
    if (stackTrace != null && kDebugMode) {
      debugPrint(stackTrace.toString());
    }
    WorkerEventRecorder.instance?.record(
      level: WorkerEventLevel.error,
      phase: phase,
      message: message,
      error: error,
      stackTrace: stackTrace,
      outcome: WorkerEventOutcome.failure,
    );
  }

  /// A structured event uploaded to the operations Logs page.
  static void event(
    String phase,
    String eventCode,
    String message, {
    WorkerEventLevel level = WorkerEventLevel.info,
    WorkerEventOutcome outcome = WorkerEventOutcome.none,
    Object? error,
    StackTrace? stackTrace,
    String? errorCode,
    String? assignmentId,
    String? taskType,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) {
    final tag = level == WorkerEventLevel.info ? '' : '|${level.name.toUpperCase()}';
    debugPrint(
      '[EdgeMint|$phase$tag] $eventCode $message${error != null ? ': $error' : ''}',
    );
    WorkerEventRecorder.instance?.record(
      level: level,
      phase: phase,
      message: message,
      eventCode: eventCode,
      outcome: outcome,
      error: error,
      stackTrace: stackTrace,
      errorCode: errorCode,
      assignmentId: assignmentId,
      taskType: taskType,
      duration: duration,
      attributes: attributes,
    );
  }

  static void success(
    String phase,
    String eventCode,
    String message, {
    String? assignmentId,
    String? taskType,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) => event(
    phase,
    eventCode,
    message,
    outcome: WorkerEventOutcome.success,
    assignmentId: assignmentId,
    taskType: taskType,
    duration: duration,
    attributes: attributes,
  );

  static void failure(
    String phase,
    String eventCode,
    String message, {
    Object? error,
    StackTrace? stackTrace,
    String? errorCode,
    String? assignmentId,
    String? taskType,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) => event(
    phase,
    eventCode,
    message,
    level: WorkerEventLevel.error,
    outcome: WorkerEventOutcome.failure,
    error: error,
    stackTrace: stackTrace,
    errorCode: errorCode,
    assignmentId: assignmentId,
    taskType: taskType,
    duration: duration,
    attributes: attributes,
  );

  static void warn(
    String phase,
    String eventCode,
    String message, {
    Object? error,
    String? errorCode,
    Map<String, Object?> attributes = const {},
  }) => event(
    phase,
    eventCode,
    message,
    level: WorkerEventLevel.warn,
    error: error,
    errorCode: errorCode,
    attributes: attributes,
  );
}
