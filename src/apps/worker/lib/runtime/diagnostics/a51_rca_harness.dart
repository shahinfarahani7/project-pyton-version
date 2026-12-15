import 'dart:async';
import 'dart:convert';
import 'dart:io';

import '../device_snapshot.dart';
import 'a51_rca_containment.dart';
import 'a51_rca_host_sample.dart';
import 'a51_rca_journal.dart';
import 'a51_rca_plan.dart';

/// Native boundary used by the diagnostic harness.
///
/// The production adapter does not implement this.
abstract class A51RcaNative {
  bool get engineOpen;

  Future<void> openEngine({
    required String modelPath,
    required int contextTokens,
    required String cacheDir,
    required String backend,
    required bool speculativeDecoding,
    String? visionBackend,
    String? audioBackend,
    int? prefillChunkSize,
  });

  Future<List<int>> tokenize(String text);

  Future<void> openSession({required int maxOutputTokens});

  Future<void> openConversation({required int maxOutputTokens});

  Future<void> runPrefill(String text);

  Future<String> runDecode();

  Future<String> sendBlocking(String messageJson);

  Future<void> sendStream(
    String messageJson,
    void Function(String chunk) onChunk,
  );

  Future<void> requestCancel();

  Future<void> closeSession();

  Future<void> closeEngine();

  double? timeToFirstTokenSeconds();
}

enum A51RcaStatus {
  disabled,
  unsupported,
  rejectedModel,
  thermalAbort,
  containmentOff,
  cooldown,
  inFlight,
  engineRetired,
  warmWithoutEngine,
  deadline,
  stopUnconfirmed,
  completed,
  nativeFailure,
  probeAccepted,
  probeRejected,
}

class A51RcaRunReport {
  const A51RcaRunReport({
    required this.status,
    required this.detail,
    required this.trace,
    required this.nativeCalled,
    required this.outputTokenIdsSupported,
    required this.processIsolationEnabled,
    this.inputTokenIds = const <int>[],
    this.visibleText,
    this.firstStreamChunk,
    this.nativeTimeToFirstTokenSeconds,
    this.hostAtStart,
    this.hostAtEnd,
    this.apiCalls = const <String>[],
    this.backend,
    this.speculativeDecoding,
    this.contextTokens,
    this.outputTokens,
    this.cpuThreadsRequested,
  });

  final A51RcaStatus status;
  final String detail;
  final A51RcaTrace trace;
  final bool nativeCalled;
  final bool outputTokenIdsSupported;
  final bool processIsolationEnabled;
  final List<int> inputTokenIds;
  final String? visibleText;
  final String? firstStreamChunk;
  final double? nativeTimeToFirstTokenSeconds;
  final A51RcaHostSample? hostAtStart;
  final A51RcaHostSample? hostAtEnd;
  final List<String> apiCalls;
  final String? backend;
  final bool? speculativeDecoding;
  final int? contextTokens;
  final int? outputTokens;
  final int? cpuThreadsRequested;

  factory A51RcaRunReport.disabled({required bool processIsolationEnabled}) {
    return A51RcaRunReport(
      status: A51RcaStatus.disabled,
      detail: 'WORKER_A51_RCA is off. Native inference was not started.',
      trace: A51RcaTrace(),
      nativeCalled: false,
      outputTokenIdsSupported: false,
      processIsolationEnabled: processIsolationEnabled,
    );
  }

  Map<String, Object?> toJson() {
    final prefillStart = trace.at(A51RcaMarks.prefillStart);
    final prefillEnd = trace.at(A51RcaMarks.prefillEnd);
    final int? prefillUs = prefillStart == null || prefillEnd == null
        ? null
        : prefillEnd - prefillStart;
    return <String, Object?>{
      'schema': 'a51-rca-benchmark-v2',
      'status': status.name,
      'detail': detail,
      'deviceExecution': 'NOT_RUN',
      'runtime': A51RcaFlags.pinnedNativeVersion,
      'backendRequested': backend,
      'backendEffective': backend,
      'speculativeDecodingRequested': speculativeDecoding,
      'speculativeDecodingReadback': 'unsupported',
      'contextTokensRequested': contextTokens,
      'contextTokensEffective': null,
      'threadsRequested': cpuThreadsRequested,
      'threadsEffective': 'native-default-not-readable',
      'outputLimitRequested': outputTokens,
      'outputTokenIdsSupported': outputTokenIdsSupported,
      'inputTokenIds': inputTokenIds,
      'visibleText': visibleText,
      'nativeTimeToFirstTokenSeconds': nativeTimeToFirstTokenSeconds,
      'nativeTimeToFirstTokenMeaning':
          'prefill plus first decode token, excluding engine init, when the runtime returns benchmark info',
      'productionPrefillThresholdSeconds':
          A51RcaMatrix.productionPrefillThreshold.inSeconds,
      'diagnosticDeadlineSeconds': A51RcaHarness.diagnosticDeadline.inSeconds,
      'prefillMicroseconds': prefillUs,
      'exceededProductionPrefillThreshold': prefillUs == null
          ? null
          : prefillUs > A51RcaMatrix.productionPrefillThreshold.inMicroseconds,
      'marks': trace.microseconds,
      'apiCalls': apiCalls,
      'processIsolationEnabled': processIsolationEnabled,
      'nativeCalled': nativeCalled,
    };
  }
}

abstract final class A51RcaHarness {
  static const diagnosticDeadline = Duration(seconds: 480);
  static const backend = 'cpu';

  static Future<A51RcaRunReport> execute({
    required A51RcaCell cell,
    required int modelBytes,
    required String modelSha256,
    required String modelPath,
    required String cacheDir,
    required A51RcaNative native,
    A51RcaContainment? containment,
    Duration deadline = diagnosticDeadline,
    Duration thermalPoll = const Duration(seconds: 2),
    bool baselineSucceeded = false,
    Future<ThermalState> Function()? readThermal,
    Future<A51RcaHostSample?> Function()? readHost,
    String taskId = 'a51-rca-diagnostic',
    String idempotencyKey = 'a51-rca-diagnostic',
    bool keepEngine = false,
  }) {
    return _A51RcaRun(
      cell: cell,
      modelBytes: modelBytes,
      modelSha256: modelSha256,
      modelPath: modelPath,
      cacheDir: cacheDir,
      native: native,
      containment: containment ?? A51RcaContainment(),
      deadline: deadline,
      thermalPoll: thermalPoll,
      baselineSucceeded: baselineSucceeded,
      readThermal: readThermal,
      readHost: readHost,
      taskId: taskId,
      idempotencyKey: idempotencyKey,
      keepEngine: keepEngine,
    ).run();
  }

  static Future<List<A51RcaRunReport>> executeColdThenWarm({
    required A51RcaCell cell,
    required int modelBytes,
    required String modelSha256,
    required String modelPath,
    required String cacheDir,
    required A51RcaNative native,
    required A51RcaContainment containment,
    Duration deadline = diagnosticDeadline,
    Future<ThermalState> Function()? readThermal,
    Future<A51RcaHostSample?> Function()? readHost,
  }) async {
    final cold = await execute(
      cell: cell.asCold(),
      modelBytes: modelBytes,
      modelSha256: modelSha256,
      modelPath: modelPath,
      cacheDir: cacheDir,
      native: native,
      containment: containment,
      deadline: deadline,
      readThermal: readThermal,
      readHost: readHost,
      keepEngine: true,
    );
    if (cold.status != A51RcaStatus.completed) {
      if (native.engineOpen) {
        await native.closeEngine();
        cold.trace.mark(A51RcaMarks.nativeTerminated);
      }
      return <A51RcaRunReport>[cold];
    }
    final warm = await execute(
      cell: cell.asWarm(),
      modelBytes: modelBytes,
      modelSha256: modelSha256,
      modelPath: modelPath,
      cacheDir: cacheDir,
      native: native,
      containment: containment,
      deadline: deadline,
      readThermal: readThermal,
      readHost: readHost,
    );
    return <A51RcaRunReport>[cold, warm];
  }
}

class _A51RcaRun {
  _A51RcaRun({
    required this.cell,
    required this.modelBytes,
    required this.modelSha256,
    required this.modelPath,
    required this.cacheDir,
    required this.native,
    required this.containment,
    required this.deadline,
    required this.thermalPoll,
    required this.baselineSucceeded,
    required this.readThermal,
    required this.readHost,
    required this.taskId,
    required this.idempotencyKey,
    required this.keepEngine,
  });

  final A51RcaCell cell;
  final int modelBytes;
  final String modelSha256;
  final String modelPath;
  final String cacheDir;
  final A51RcaNative native;
  final A51RcaContainment containment;
  final Duration deadline;
  final Duration thermalPoll;
  final bool baselineSucceeded;
  final Future<ThermalState> Function()? readThermal;
  final Future<A51RcaHostSample?> Function()? readHost;
  final String taskId;
  final String idempotencyKey;
  final bool keepEngine;

  final A51RcaTrace trace = A51RcaTrace();
  var nativeCalled = false;
  var cancelAcked = false;
  var deadlineHit = false;
  var thermalHit = false;
  List<int> inputTokenIds = const <int>[];
  String? visibleText;
  String? firstStreamChunk;
  double? nativeTtft;
  A51RcaHostSample? hostAtEnd;

  Future<A51RcaRunReport> run() async {
    _note('MODEL_INTEGRITY_CHECK_START');
    if (!A51RcaModelCheck.matches(length: modelBytes, sha256: modelSha256)) {
      _note(
        'MODEL_INTEGRITY_CHECK_END',
        severity: 'error',
        errorCode: 'MODEL_IDENTITY',
      );
      return _finish(
        A51RcaStatus.rejectedModel,
        'Refused: the file is not the production gemma-4-E4B-it.litertlm bytes.',
      );
    }
    _note(
      'MODEL_INTEGRITY_CHECK_END',
      fields: {'bytes': modelBytes, 'sha256': modelSha256},
    );
    A51RcaJournal.active?.writeJsonFile('model-integrity.json', {
      'schema': 'a51-rca-benchmark-v2',
      'bytes': modelBytes,
      'sha256': modelSha256,
      'matched': true,
    });
    final classification = A51RcaMatrix.classify(
      cell,
      baselineSucceeded: baselineSucceeded,
    );
    if (!classification.mayCallNative) {
      return _finish(A51RcaStatus.unsupported, classification.reason);
    }
    final thermal = await _thermal();
    if (thermal == ThermalState.critical) {
      _note('THERMAL_SNAPSHOT', severity: 'error', errorCode: 'THERMAL_CRITICAL');
      _cool();
      return _finish(
        A51RcaStatus.thermalAbort,
        'Thermal state is critical. Native inference was not started.',
      );
    }

    final A51RcaAttempt attempt;
    try {
      attempt = containment.beginAttempt(
        taskId: taskId,
        idempotencyKey: idempotencyKey,
        modelSha256: modelSha256,
      );
    } on A51RcaContainmentException catch (error) {
      return _finish(_statusFor(error.reason), error.message);
    }

    if (cell.warm && !native.engineOpen) {
      containment.complete(attempt.epoch);
      return _finish(
        A51RcaStatus.warmWithoutEngine,
        'A warm attempt needs the engine left open by the cold attempt.',
      );
    }

    final hostAtStart = await _host();
    Timer? deadlineTimer;
    Timer? thermalTimer;
    Object? nativeError;
    try {
      A51RcaJournal.active?.beginRun(taskId);
      deadlineTimer = Timer(deadline, _onDeadline);
      final reader = readThermal;
      if (reader != null) {
        thermalTimer = Timer.periodic(thermalPoll, (_) {
          unawaited(_pollThermal(reader));
        });
      }
      await _executeNative();
      nativeTtft = native.timeToFirstTokenSeconds();
    } catch (error) {
      nativeError = error;
    } finally {
      deadlineTimer?.cancel();
      thermalTimer?.cancel();
      if (nativeCalled) {
        hostAtEnd = await _host();
      }
      await _shutdown();
    }
    final pendingCancel = _cancelTask;
    if (pendingCancel != null) {
      await pendingCancel;
    }

    if (nativeError != null && !deadlineHit && !thermalHit) {
      _note(
        'INFERENCE_FAILED',
        severity: 'error',
        errorCode: 'NATIVE',
        fields: {'detail': '$nativeError'},
      );
      _cool();
      containment.retireEngine();
      containment.complete(attempt.epoch);
      final failed = cell.isProbe
          ? A51RcaStatus.probeRejected
          : A51RcaStatus.nativeFailure;
      return _finish(failed, '$nativeError', hostAtStart: hostAtStart);
    }
    if (thermalHit) {
      _cool();
      if (!cancelAcked) {
        _note('STOP_UNCONFIRMED', severity: 'error', errorCode: 'THERMAL');
        containment.markStopUnconfirmed(attempt.epoch);
        return _finish(
          A51RcaStatus.stopUnconfirmed,
          'Thermal state became critical and native cancel did not return.',
          hostAtStart: hostAtStart,
        );
      }
      containment.complete(attempt.epoch);
      containment.retireEngine();
      return _finish(
        A51RcaStatus.thermalAbort,
        'Thermal state became critical. The attempt was cancelled.',
        hostAtStart: hostAtStart,
      );
    }
    if (deadlineHit) {
      _cool();
      if (!cancelAcked) {
        _note('STOP_UNCONFIRMED', severity: 'error', errorCode: 'DEADLINE');
        _note('CANCEL_TIMEOUT', severity: 'error');
        containment.markStopUnconfirmed(attempt.epoch);
        return _finish(
          A51RcaStatus.stopUnconfirmed,
          'The diagnostic deadline fired and native cancel did not return.',
          hostAtStart: hostAtStart,
        );
      }
      containment.complete(attempt.epoch);
      containment.retireEngine();
      return _finish(
        A51RcaStatus.deadline,
        'The diagnostic deadline fired. This attempt is not a successful generation.',
        hostAtStart: hostAtStart,
      );
    }
    if (!containment.settle(
      epoch: attempt.epoch,
      idempotencyKey: idempotencyKey,
    )) {
      return _finish(
        A51RcaStatus.engineRetired,
        'The attempt epoch no longer matches. The result was not accepted.',
        hostAtStart: hostAtStart,
      );
    }
    containment.complete(attempt.epoch);
    if (cell.isProbe) {
      return _finish(
        A51RcaStatus.probeAccepted,
        'engine_create returned for prefill chunk ${cell.prefillChunkSize}. '
        'That does not prove the model chunked the prefill.',
        hostAtStart: hostAtStart,
      );
    }
    _note('INFERENCE_COMPLETED');
    return _finish(
      A51RcaStatus.completed,
      'Diagnostic attempt finished.',
      hostAtStart: hostAtStart,
    );
  }

  Future<void> _executeNative() async {
    if (!cell.warm) {
      trace.mark(A51RcaMarks.engineInitStart);
      Directory(cacheDir).createSync(recursive: true);
      final cache = Directory(cacheDir);
      _note(
        'CACHE_STATUS',
        fields: {
          'exists': cache.existsSync(),
          'entries': cache.existsSync() ? cache.listSync().length : 0,
        },
      );
      _note('MODEL_LOAD_START');
      _note(
        'RUNTIME_CONFIGURATION',
        fields: {
          'runtime': A51RcaFlags.pinnedNativeVersion,
          'backend': A51RcaHarness.backend,
          'contextTokens': cell.contextTokens,
          'outputTokens': cell.outputTokens,
          'threads': 'native-default',
          'speculativeDecoding': false,
          'productionPrefillThresholdSeconds':
              A51RcaMatrix.productionPrefillThreshold.inSeconds,
          'diagnosticDeadlineSeconds': deadline.inSeconds,
        },
      );
      A51RcaJournal.active?.writeJsonFile('runtime-config.json', {
        'schema': 'a51-rca-benchmark-v2',
        'runtime': A51RcaFlags.pinnedNativeVersion,
        'backend': A51RcaHarness.backend,
        'contextTokens': cell.contextTokens,
        'outputTokens': cell.outputTokens,
        'threads': 'native-default',
        'candidateRuntime020': 'BLOCKED',
      });
      nativeCalled = true;
      try {
        await native.openEngine(
        modelPath: modelPath,
        contextTokens: cell.contextTokens,
        cacheDir: cacheDir,
        backend: A51RcaHarness.backend,
        speculativeDecoding: false,
        prefillChunkSize: cell.prefillChunkSize,
      );
      } catch (error, stack) {
        _note(
          'MODEL_LOAD_FAILED',
          severity: 'error',
          errorCode: 'ENGINE_CREATE',
          stackTrace: '$stack',
          fields: {'detail': '$error'},
        );
        rethrow;
      }
      trace.mark(A51RcaMarks.engineInitEnd);
      _note('MODEL_LOAD_END');
      _note(
        'NATIVE_LIBRARY_LOADED',
        fields: {'runtime': A51RcaFlags.pinnedNativeVersion, 'soname': 'libLiteRtLm.so'},
      );
    }
    if (cell.isProbe) {
      return;
    }
    trace.mark(A51RcaMarks.sessionCreateStart);
    _note('SESSION_CREATE_START');
    nativeCalled = true;
    if (cell.mode == A51RcaMode.syncPrefillDecode) {
      await native.openSession(maxOutputTokens: cell.outputTokens);
    } else {
      await native.openConversation(maxOutputTokens: cell.outputTokens);
    }
    trace.mark(A51RcaMarks.sessionCreateEnd);
    _note('SESSION_CREATE_END');
    trace.mark(A51RcaMarks.tokenizationStart);
    _note('TOKENIZATION_START');
    inputTokenIds = await native.tokenize(A51RcaPrompts.plain);
    trace.mark(A51RcaMarks.tokenizationEnd);
    _note('TOKENIZATION_END', fields: {'inputTokenCount': inputTokenIds.length});
    if (cell.mode == A51RcaMode.syncPrefillDecode) {
      trace.mark(A51RcaMarks.prefillStart);
      _note('PREFILL_START');
      await native.runPrefill(A51RcaPrompts.plain);
      trace.mark(A51RcaMarks.prefillEnd);
      _note('PREFILL_END');
      trace.mark(A51RcaMarks.decodeStart);
      _note('DECODE_START');
      _note('FIRST_RAW_TOKEN', fields: {'measurement': 'NOT_EXPOSED'});
      visibleText = await native.runDecode();
      _noteVisible(visibleText);
      trace.mark(A51RcaMarks.decodeEnd);
      _note('DECODE_END', fields: {'visibleChars': visibleText?.length ?? 0});
      return;
    }
    trace.mark(A51RcaMarks.decodeStart);
    _note('DECODE_START');
    _note('FIRST_RAW_TOKEN', fields: {'measurement': 'NOT_EXPOSED'});
    final message = _conversationMessage(A51RcaPrompts.plain);
    if (cell.mode == A51RcaMode.streaming) {
      final chunks = <String>[];
      await native.sendStream(message, (chunk) {
        if (firstStreamChunk == null) {
          firstStreamChunk = chunk;
          trace.mark(A51RcaMarks.firstStreamCallback);
          _note('FIRST_STREAM_CALLBACK', fields: {'chars': chunk.length});
        }
        chunks.add(chunk);
        _noteVisible(chunk);
      });
      visibleText = chunks.join();
    } else {
      visibleText = await native.sendBlocking(message);
      _noteVisible(visibleText);
    }
    trace.mark(A51RcaMarks.decodeEnd);
    _note('DECODE_END', fields: {'visibleChars': visibleText?.length ?? 0});
  }

  void _noteVisible(String? text) {
    if (text == null || text.isEmpty) {
      return;
    }
    if (!trace.has(A51RcaMarks.firstVisibleToken)) {
      trace.mark(A51RcaMarks.firstVisibleToken);
      _note('FIRST_VISIBLE_TOKEN', fields: {'chars': text.length});
      _note('OUTPUT_PROGRESS', fields: {'chars': text.length});
    }
  }

  Future<void>? _cancelTask;

  void _onDeadline() {
    deadlineHit = true;
    _cancelTask ??= _cancel();
  }

  Future<void> _pollThermal(Future<ThermalState> Function() reader) async {
    if (thermalHit || deadlineHit) {
      return;
    }
    final state = await reader();
    if (state != ThermalState.critical || thermalHit) {
      return;
    }
    thermalHit = true;
    _cancelTask ??= _cancel();
    await _cancelTask;
  }

  Future<void> _cancel() async {
    if (!trace.has(A51RcaMarks.cancelRequested)) {
      trace.mark(A51RcaMarks.cancelRequested);
      _note('CANCEL_REQUESTED');
    }
    _note('NATIVE_CANCEL_ENTER');
    try {
      await native.requestCancel();
      _note('NATIVE_CANCEL_RETURN');
      cancelAcked = true;
      trace.mark(A51RcaMarks.cancelAcknowledged);
      _note('CANCEL_ACKNOWLEDGED');
    } catch (error) {
      cancelAcked = false;
      _note(
        'NATIVE_CANCEL_RETURN',
        severity: 'error',
        errorCode: 'CANCEL',
        fields: {'detail': '$error'},
      );
    }
  }

  Future<void> _shutdown() async {
    _note('SESSION_DISPOSE_START');
    try {
      await native.closeSession();
    } catch (_) {}
    _note('SESSION_DISPOSE_END');
    if (!keepEngine && native.engineOpen) {
      try {
        await native.closeEngine();
        trace.mark(A51RcaMarks.nativeTerminated);
        _note('NATIVE_PROCESS_EXIT');
      } catch (_) {}
    }
  }

  void _cool() {
    if (!containment.enabled) {
      return;
    }
    containment.cooldownModel(modelSha256);
  }

  Future<ThermalState> _thermal() async {
    final reader = readThermal;
    if (reader == null) {
      return ThermalState.normal;
    }
    return reader();
  }

  Future<A51RcaHostSample?> _host() async {
    final reader = readHost;
    if (reader == null) {
      return null;
    }
    return reader();
  }

  void _note(
    String name, {
    String severity = 'info',
    String? errorCode,
    String? stackTrace,
    Map<String, Object?> fields = const {},
  }) {
    A51RcaJournal.active?.write(
      name,
      severity: severity,
      errorCode: errorCode,
      stackTrace: stackTrace,
      runId: taskId,
      attemptId: idempotencyKey,
      fields: fields,
    );
  }

  void _recordBenchmark(A51RcaStatus status) {
    final journal = A51RcaJournal.active;
    if (journal == null) {
      return;
    }
    final previous = journal.readJson('benchmark-results.json');
    final runs = <Object?>[
      ...((previous?['runs'] as List?) ?? const <Object>[]),
      {
        'schema': 'a51-rca-benchmark-v2',
        'status': status.name,
        'runtime': A51RcaFlags.pinnedNativeVersion,
        'contextTokens': cell.contextTokens,
        'outputTokens': cell.outputTokens,
        'marks': trace.microseconds,
        'firstRawToken': 'NOT_EXPOSED',
        'candidateRuntime020': 'BLOCKED',
      },
    ];
    journal.writeJsonFile('benchmark-results.json', {
      'schema': 'a51-rca-benchmark-v2',
      'runs': runs,
    });
  }

  A51RcaRunReport _finish(
    A51RcaStatus status,
    String detail, {
    A51RcaHostSample? hostAtStart,
  }) {
    _recordBenchmark(status);
    A51RcaJournal.active?.endRun();
    return A51RcaRunReport(
      status: status,
      detail: detail,
      trace: trace,
      nativeCalled: nativeCalled,
      outputTokenIdsSupported: false,
      processIsolationEnabled: A51RcaFlags.containmentEnabled,
      inputTokenIds: inputTokenIds,
      visibleText: visibleText,
      firstStreamChunk: firstStreamChunk,
      nativeTimeToFirstTokenSeconds: nativeTtft,
      hostAtStart: hostAtStart,
      hostAtEnd: hostAtEnd,
      apiCalls: _apiCalls(),
      backend: A51RcaHarness.backend,
      speculativeDecoding: false,
      contextTokens: cell.contextTokens,
      outputTokens: cell.outputTokens,
      cpuThreadsRequested: cell.cpuThreads,
    );
  }

  List<String> _apiCalls() {
    if (!nativeCalled) {
      return const <String>[];
    }
    if (cell.isProbe) {
      return const <String>[
        'litert_lm_engine_settings_create',
        'litert_lm_engine_settings_set_prefill_chunk_size',
        'litert_lm_engine_create',
      ];
    }
    return switch (cell.mode) {
      A51RcaMode.syncPrefillDecode => const <String>[
        'litert_lm_engine_create',
        'litert_lm_engine_tokenize',
        'litert_lm_session_run_prefill',
        'litert_lm_session_run_decode',
      ],
      A51RcaMode.streaming => const <String>[
        'litert_lm_engine_create',
        'litert_lm_engine_tokenize',
        'litert_lm_conversation_send_message_stream',
      ],
      A51RcaMode.blockingMessage => const <String>[
        'litert_lm_engine_create',
        'litert_lm_engine_tokenize',
        'litert_lm_conversation_send_message',
      ],
    };
  }
}

A51RcaStatus _statusFor(A51RcaContainmentReason reason) {
  return switch (reason) {
    A51RcaContainmentReason.containmentOff => A51RcaStatus.containmentOff,
    A51RcaContainmentReason.engineRetired => A51RcaStatus.engineRetired,
    A51RcaContainmentReason.inFlight => A51RcaStatus.inFlight,
    A51RcaContainmentReason.cooldown => A51RcaStatus.cooldown,
  };
}

String _conversationMessage(String text) {
  return jsonEncode({
    'role': 'user',
    'content': [
      {'type': 'text', 'text': text},
    ],
  });
}
