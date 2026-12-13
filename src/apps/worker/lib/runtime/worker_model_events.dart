import 'dart:async';
import 'dart:io';

import 'runtime_exceptions.dart';
import 'worker_event_recorder.dart';
import 'worker_pipeline_log.dart';

/// Event codes for the model lifecycle, from admission to inference errors.
/// The operations Logs page builds its install-to-ready funnel from these.
abstract final class ModelEventCodes {
  static const admissionAccepted = 'model.admission.accepted';
  static const admissionRejected = 'model.admission.rejected';
  static const formatUnsupported = 'model.format.unsupported';
  static const downloadStarted = 'model.download.started';
  static const downloadResumed = 'model.download.resumed';
  static const downloadProgress = 'model.download.progress';
  static const downloadRetry = 'model.download.retry';
  static const downloadPaused = 'model.download.paused';
  static const downloadCompleted = 'model.download.completed';
  static const downloadFailed = 'model.download.failed';
  static const verifyPassed = 'model.verify.passed';
  static const verifyFailed = 'model.verify.failed';
  static const activateStarted = 'model.activate.started';
  static const activateSucceeded = 'model.activate.succeeded';
  static const activateFailed = 'model.activate.failed';
  static const ready = 'model.ready';
  static const loadSucceeded = 'model.load.succeeded';
  static const loadFailed = 'model.load.failed';
  static const unload = 'model.unload';
  static const inferenceFailed = 'model.inference.failed';
  static const inferenceSessionOpening = 'model.inference.session_opening';
  static const inferenceSessionReady = 'model.inference.session_ready';
  static const inferencePromptSubmitted = 'model.inference.prompt_submitted';
  static const inferenceGenerationStarted = 'model.inference.generation_started';
  static const generationStopRequested = 'model.generation.stop_requested';
  static const generationStopUnconfirmed = 'model.generation.stop_unconfirmed';
}

/// Where a model setup failure happened, for the event code and error code.
class ModelFailureClass {
  const ModelFailureClass(this.eventCode, this.errorCode);

  final String eventCode;
  final String errorCode;
}

abstract final class WorkerModelEvents {
  static ModelFailureClass classify(Object error) {
    return switch (error) {
      ModelDownloadPausedException() => const ModelFailureClass(
        ModelEventCodes.downloadPaused,
        'MODEL_DOWNLOAD_PAUSED',
      ),
      ModelIntegrityException() => const ModelFailureClass(
        ModelEventCodes.verifyFailed,
        'MODEL_INTEGRITY_FAILED',
      ),
      ModelFormatUnsupportedException(:final code) => ModelFailureClass(
        ModelEventCodes.formatUnsupported,
        'MODEL_FORMAT_${_codeToken(code)}',
      ),
      ConstraintBlockedException(:final violation) => ModelFailureClass(
        ModelEventCodes.admissionRejected,
        'MODEL_ADMISSION_${_codeToken(violation.name)}',
      ),
      TimeoutException() => const ModelFailureClass(
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_TIMEOUT',
      ),
      SocketException() => const ModelFailureClass(
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_NETWORK',
      ),
      HttpException() => const ModelFailureClass(
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_HTTP',
      ),
      FileSystemException(:final osError)
          when osError?.errorCode == 28 /* ENOSPC */ =>
        const ModelFailureClass(
          ModelEventCodes.downloadFailed,
          'MODEL_DOWNLOAD_DISK_FULL',
        ),
      FileSystemException() => const ModelFailureClass(
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_FILESYSTEM',
      ),
      StateError(:final message) when message.contains('integrity') =>
        const ModelFailureClass(
          ModelEventCodes.verifyFailed,
          'MODEL_INTEGRITY_SHA_MISMATCH',
        ),
      StateError(:final message) when message.contains('activated') =>
        const ModelFailureClass(
          ModelEventCodes.activateFailed,
          'MODEL_ACTIVATION_FAILED',
        ),
      StateError(:final message) when message.contains('resume') =>
        const ModelFailureClass(
          ModelEventCodes.downloadFailed,
          'MODEL_DOWNLOAD_RESUME_UNSUPPORTED',
        ),
      _ => const ModelFailureClass(
        ModelEventCodes.downloadFailed,
        'MODEL_SETUP_FAILED',
      ),
    };
  }

  static final _recorded = Expando<bool>('recordedModelFailure');

  /// Records [error] unless a lower layer (for example the downloader)
  /// already recorded this same exception object.
  static void recordFailureOnce(
    String message,
    Object error, {
    StackTrace? stackTrace,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) {
    if (_wasRecorded(error)) {
      return;
    }
    recordFailure(
      message,
      error,
      stackTrace: stackTrace,
      duration: duration,
      attributes: attributes,
    );
  }

  static bool _wasRecorded(Object error) {
    try {
      return _recorded[error] ?? false;
    } catch (_) {
      return false;
    }
  }

  static void markRecorded(Object error) => _markRecorded(error);

  static void _markRecorded(Object error) {
    try {
      _recorded[error] = true;
    } catch (_) {
      // Strings and numbers cannot carry an Expando; recording still happened.
    }
  }

  /// Records a model setup failure with the right event and error code.
  static void recordFailure(
    String message,
    Object error, {
    StackTrace? stackTrace,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) {
    _markRecorded(error);
    final kind = classify(error);
    if (kind.eventCode == ModelEventCodes.downloadPaused) {
      WorkerPipelineLog.event(
        WorkerPipelineLog.model,
        kind.eventCode,
        'Model download paused',
        attributes: attributes,
      );
      return;
    }
    WorkerPipelineLog.failure(
      WorkerPipelineLog.model,
      kind.eventCode,
      message,
      error: error,
      stackTrace: stackTrace,
      errorCode: kind.errorCode,
      duration: duration,
      attributes: attributes,
    );
  }

  static String _codeToken(String value) =>
      value.replaceAllMapped(RegExp(r'([a-z])([A-Z])'), (m) => '${m[1]}_${m[2]}')
          .replaceAll(RegExp(r'[^A-Za-z0-9]+'), '_')
          .toUpperCase();
}

/// Emits `model.download.progress` only at 25 %, 50 % and 75 %, once each.
class ModelDownloadProgressMilestones {
  ModelDownloadProgressMilestones({this.bytesTotal});

  final int? bytesTotal;
  static const _steps = [25, 50, 75];
  final Set<int> _emitted = {};

  void observe(int percent) {
    for (final step in _steps) {
      if (percent >= step && _emitted.add(step)) {
        WorkerPipelineLog.event(
          WorkerPipelineLog.model,
          ModelEventCodes.downloadProgress,
          'Model download reached $step%',
          level: WorkerEventLevel.debug,
          attributes: {
            'percent': step,
            'bytesTotal': ?bytesTotal,
          },
        );
      }
    }
  }
}
