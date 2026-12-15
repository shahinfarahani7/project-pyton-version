import 'dart:async';
import 'dart:io';

import 'package:edgemint_worker/models/worker_model_catalog.dart';
import 'package:edgemint_worker/runtime/device_snapshot.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_containment.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_entry.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_harness.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_host_sample.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_plan.dart';
import 'package:edgemint_worker/runtime/worker_inference_gate.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late Directory temp;

  setUp(() {
    WorkerInferenceGate.instance.debugReset();
    temp = Directory.systemTemp.createTempSync('a51-rca-');
  });

  tearDown(() {
    WorkerInferenceGate.instance.debugReset();
    if (temp.existsSync()) {
      temp.deleteSync(recursive: true);
    }
  });

  test('diagnostic flags default off and assignment files do not call them', () {
    expect(A51RcaFlags.enabled, isFalse);
    expect(A51RcaFlags.containmentEnabled, isFalse);
    expect(A51RcaFlags.pinnedNativeVersion, '0.14.0');
    for (final path in <String>[
      'lib/runtime/gemma_inference_adapter.dart',
      'lib/worker_app_controller.dart',
      'lib/runtime/worker_inference_gate.dart',
      'lib/runtime/worker_heartbeat_telemetry.dart',
    ]) {
      final source = File(path).readAsStringSync();
      expect(source.contains('WORKER_A51_RCA'), isFalse, reason: path);
      expect(source.contains('a51_rca'), isFalse, reason: path);
      expect(source.contains('readDiagnosticHostSample'), isFalse, reason: path);
    }
    final mainSource = File('lib/main.dart').readAsStringSync();
    expect(mainSource.contains('home: const WorkerHomePage()'), isTrue);
    expect(mainSource.contains('A51RcaDiagnosticPage'), isFalse);
    final profile = File('lib/ui/tabs/worker_profile_tab.dart').readAsStringSync();
    expect(profile.contains('A51RcaFlags.enabled'), isTrue);
    expect(profile.contains('A51RcaDiagnosticPage'), isTrue);
    final page = File(
      'lib/runtime/diagnostics/a51_rca_diagnostic_page.dart',
    ).readAsStringSync();
    expect(page.contains('WorkerAppController'), isFalse);
    expect(page.contains('canAcceptAssignments'), isFalse);
    expect(page.contains('claim'), isFalse);
  });

  test('the native runner does not expose a thread-count setter', () {
    final source = File(
      'lib/runtime/diagnostics/a51_rca_litert_native.dart',
    ).readAsStringSync();
    expect(source.contains('litert_lm_engine_settings_set_num_threads'), isFalse);
    expect(source.contains('litert_lm_engine_settings_set_max_num_images'), isFalse);
    expect(
      source.contains('litert_lm_engine_settings_set_enable_speculative_decoding'),
      isTrue,
    );
    expect(source.contains("backend != 'cpu'"), isTrue);
    expect(source.contains('if (prefillChunkSize != null)'), isTrue);
    expect(source.contains('litert_lm_conversation_optional_args_create'), isTrue);
  });

  test('the disabled entry does not touch the model file or native code', () async {
    final native = _FakeNative();
    final report = await runGalaxyA51Rca(
      cell: _syncCell(),
      modelFile: File('${temp.path}/missing.litertlm'),
      native: native,
    );
    expect(report.status, A51RcaStatus.disabled);
    expect(report.nativeCalled, isFalse);
    expect(report.processIsolationEnabled, isFalse);
    expect(report.outputTokenIdsSupported, isFalse);
    expect(native.calls, isEmpty);
  });

  test('256, 512, and explicit thread counts are not sent to native', () async {
    final native = _FakeNative();
    final policy = A51RcaContainment(enabled: true);
    for (final context in <int>[256, 512]) {
      final report = await _run(
        temp,
        native,
        policy,
        _syncCell(contextTokens: context),
      );
      expect(report.status, A51RcaStatus.unsupported);
      expect(report.detail, contains('not sent to native'));
      expect(report.nativeCalled, isFalse);
    }
    for (final threads in <int>[1, 2, 4, 8]) {
      final report = await _run(
        temp,
        native,
        policy,
        _syncCell(cpuThreads: threads),
      );
      expect(report.status, A51RcaStatus.unsupported);
      expect(report.detail, contains('thread-count'));
    }
    final outside = await _run(
      temp,
      native,
      policy,
      _syncCell(contextTokens: 2048),
    );
    expect(outside.status, A51RcaStatus.unsupported);
    expect(outside.detail, contains('outside the diagnostic matrix'));
    expect(outside.detail, contains('baseline'));
    final followUp = await A51RcaHarness.execute(
      cell: _syncCell(contextTokens: 2048),
      modelBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
      modelSha256: WorkerModelCatalog.knownGeneralArtifactSha256,
      modelPath: '${temp.path}/gemma-4-E4B-it.litertlm',
      cacheDir: '${temp.path}/cache-2048',
      native: native,
      containment: A51RcaContainment(enabled: true),
      baselineSucceeded: true,
    );
    expect(followUp.status, A51RcaStatus.completed);
    expect(followUp.toJson()['schema'], 'a51-rca-benchmark-v2');
    expect(followUp.toJson()['productionPrefillThresholdSeconds'], 120);
    expect(followUp.toJson()['diagnosticDeadlineSeconds'], 480);
    expect(followUp.toJson()['contextTokensEffective'], isNull);
    expect(followUp.toJson()['deviceExecution'], 'NOT_RUN');
    expect(native.calls, contains('openEngine'));
    expect(
      A51RcaMatrix.classify(_syncCell(outputTokens: 16)).verdict,
      A51RcaCellVerdict.runnable,
    );
    expect(
      A51RcaMatrix.classify(_syncCell(contextTokens: 1536)).verdict,
      A51RcaCellVerdict.runnable,
    );
  });

  test('a mismatched model hash never reaches native', () async {
    final native = _FakeNative();
    final report = await A51RcaHarness.execute(
      cell: _syncCell(),
      modelBytes: 12,
      modelSha256: WorkerModelCatalog.knownGpuArtifactSha256,
      modelPath: '${temp.path}/other.litertlm',
      cacheDir: temp.path,
      native: native,
      containment: A51RcaContainment(enabled: true),
    );
    expect(report.status, A51RcaStatus.rejectedModel);
    expect(native.calls, isEmpty);
  });

  test('a runnable cell stays off native until containment is enabled', () async {
    final native = _FakeNative();
    final report = await _run(
      temp,
      native,
      A51RcaContainment(),
      _syncCell(),
    );
    expect(report.status, A51RcaStatus.containmentOff);
    expect(native.calls, isEmpty);
    expect(WorkerInferenceGate.instance.acceptsWork, isTrue);
  });

  test('sync prefill and decode record separate monotonic marks', () async {
    final native = _FakeNative();
    final report = await _run(
      temp,
      native,
      A51RcaContainment(enabled: true),
      _syncCell(outputTokens: 8),
    );
    expect(report.status, A51RcaStatus.completed);
    expect(report.outputTokenIdsSupported, isFalse);
    expect(report.trace.has(A51RcaMarks.firstRawToken), isFalse);
    expect(report.inputTokenIds, <int>[1, 2, 3]);
    expect(report.visibleText, 'ok');
    expect(report.backend, 'cpu');
    expect(report.speculativeDecoding, isFalse);
    expect(native.backend, 'cpu');
    expect(native.speculative, isFalse);
    expect(native.vision, isNull);
    expect(native.audio, isNull);
    expect(native.context, 1024);
    expect(native.outputTokens, 8);
    expect(native.prefillText, A51RcaPrompts.plain);
    expect(native.calls, containsAll(<String>['openEngine', 'openSession', 'prefill', 'decode']));
    expect(native.calls, isNot(contains('stream')));
    for (final name in <String>[
      A51RcaMarks.engineInitStart,
      A51RcaMarks.engineInitEnd,
      A51RcaMarks.sessionCreateStart,
      A51RcaMarks.sessionCreateEnd,
      A51RcaMarks.tokenizationStart,
      A51RcaMarks.tokenizationEnd,
      A51RcaMarks.prefillStart,
      A51RcaMarks.prefillEnd,
      A51RcaMarks.decodeStart,
      A51RcaMarks.firstVisibleToken,
      A51RcaMarks.decodeEnd,
      A51RcaMarks.nativeTerminated,
    ]) {
      expect(report.trace.has(name), isTrue, reason: name);
    }
    expect(report.trace.has(A51RcaMarks.firstStreamCallback), isFalse);
    expect(
      report.trace.at(A51RcaMarks.prefillEnd)! >=
          report.trace.at(A51RcaMarks.prefillStart)!,
      isTrue,
    );
    expect(report.apiCalls, contains('litert_lm_session_run_prefill'));
    expect(report.nativeTimeToFirstTokenSeconds, 1.25);
  });

  test('streaming and blocking conversation calls stay text-only', () async {
    final streaming = _FakeNative();
    final streamed = await _run(
      temp,
      streaming,
      A51RcaContainment(enabled: true),
      _syncCell(mode: A51RcaMode.streaming),
    );
    expect(streamed.status, A51RcaStatus.completed);
    expect(streamed.firstStreamChunk, 'ok');
    expect(streamed.trace.has(A51RcaMarks.firstStreamCallback), isTrue);
    expect(streamed.trace.has(A51RcaMarks.firstVisibleToken), isTrue);
    expect(streamed.trace.has(A51RcaMarks.prefillStart), isFalse);
    expect(streaming.messageJson, contains('"role":"user"'));
    expect(streaming.messageJson, contains(A51RcaPrompts.plain));
    expect(streaming.calls, contains('stream'));

    final blocking = _FakeNative();
    final blocked = await _run(
      temp,
      blocking,
      A51RcaContainment(enabled: true),
      _syncCell(mode: A51RcaMode.blockingMessage, contextTokens: 1536),
    );
    expect(blocked.status, A51RcaStatus.completed);
    expect(blocked.trace.has(A51RcaMarks.firstStreamCallback), isFalse);
    expect(blocked.trace.has(A51RcaMarks.prefillStart), isFalse);
    expect(blocking.context, 1536);
    expect(blocked.apiCalls, contains('litert_lm_conversation_send_message'));
  });

  test('warm execution reuses the engine and opens a second session', () async {
    final native = _FakeNative();
    final reports = await A51RcaHarness.executeColdThenWarm(
      cell: _syncCell(),
      modelBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
      modelSha256: WorkerModelCatalog.knownGeneralArtifactSha256,
      modelPath: '${temp.path}/gemma-4-E4B-it.litertlm',
      cacheDir: '${temp.path}/cache',
      native: native,
      containment: A51RcaContainment(enabled: true),
    );
    expect(reports.map((report) => report.status), <A51RcaStatus>[
      A51RcaStatus.completed,
      A51RcaStatus.completed,
    ]);
    expect(native.calls.where((call) => call == 'openEngine'), hasLength(1));
    expect(native.calls.where((call) => call == 'openSession'), hasLength(2));
    expect(native.engineOpen, isFalse);
  });

  test('a warm cell without a live engine does not create one', () async {
    final native = _FakeNative();
    final report = await _run(
      temp,
      native,
      A51RcaContainment(enabled: true),
      _syncCell().asWarm(),
    );
    expect(report.status, A51RcaStatus.warmWithoutEngine);
    expect(native.calls, isEmpty);
  });

  test('critical thermal state does not start native work and cools the model', () async {
    final native = _FakeNative();
    final policy = A51RcaContainment(enabled: true);
    final report = await _run(
      temp,
      native,
      policy,
      _syncCell(),
      readThermal: () async => ThermalState.critical,
    );
    expect(report.status, A51RcaStatus.thermalAbort);
    expect(native.calls, isEmpty);
    final again = await _run(temp, native, policy, _syncCell());
    expect(again.status, A51RcaStatus.cooldown);
    expect(native.calls, isEmpty);
  });

  test('a deadline cancels the attempt and does not report success', () async {
    final native = _FakeNative()..hangPrefill = true;
    final report = await _run(
      temp,
      native,
      A51RcaContainment(enabled: true),
      _syncCell(),
      deadline: const Duration(milliseconds: 40),
    );
    expect(report.status, A51RcaStatus.deadline);
    expect(native.calls, contains('cancel'));
    expect(report.trace.has(A51RcaMarks.cancelRequested), isTrue);
    expect(report.trace.has(A51RcaMarks.cancelAcknowledged), isTrue);
    expect(report.status, isNot(A51RcaStatus.completed));
  });

  test('thermal rise during prefill cancels and retires the engine', () async {
    final native = _FakeNative()..hangPrefill = true;
    var reads = 0;
    final report = await _run(
      temp,
      native,
      A51RcaContainment(enabled: true),
      _syncCell(),
      deadline: const Duration(seconds: 30),
      thermalPoll: const Duration(milliseconds: 20),
      readThermal: () async {
        reads += 1;
        return reads == 1 ? ThermalState.normal : ThermalState.critical;
      },
    );
    expect(report.status, A51RcaStatus.thermalAbort);
    expect(native.calls, contains('cancel'));
    expect(reads, greaterThan(1));
  });

  test('a prefill-chunk probe records create and does not decode', () async {
    final native = _FakeNative();
    final report = await _run(
      temp,
      native,
      A51RcaContainment(enabled: true),
      _syncCell(prefillChunkSize: 64),
    );
    expect(report.status, A51RcaStatus.probeAccepted);
    expect(native.chunk, 64);
    expect(native.calls, contains('openEngine'));
    expect(native.calls, contains('closeEngine'));
    expect(native.calls, isNot(contains('prefill')));
    expect(native.calls, isNot(contains('decode')));
    expect(report.detail, contains('does not prove'));
  });

  test('native failure cools the model and refuses another engine', () async {
    final native = _FakeNative()..failOpen = true;
    final policy = A51RcaContainment(enabled: true);
    final failed = await _run(temp, native, policy, _syncCell());
    expect(failed.status, A51RcaStatus.nativeFailure);
    final again = await _run(temp, _FakeNative(), policy, _syncCell());
    expect(again.status, A51RcaStatus.engineRetired);
    expect(again.nativeCalled, isFalse);
  });

  test('containment keeps one attempt, epoch, and the inference gate', () {
    final sha = WorkerModelCatalog.knownGeneralArtifactSha256;
    final other = 'b' * 64;
    final off = A51RcaContainment();
    expect(
      () => off.beginAttempt(
        taskId: 't',
        idempotencyKey: 'k',
        modelSha256: sha,
      ),
      throwsA(isA<A51RcaContainmentException>()),
    );
    expect(
      () => off.markStopUnconfirmed(1),
      throwsA(isA<A51RcaContainmentException>()),
    );
    expect(WorkerInferenceGate.instance.acceptsWork, isTrue);

    final policy = A51RcaContainment(enabled: true);
    final first = policy.beginAttempt(
      taskId: 'task-1',
      idempotencyKey: 'idem-1',
      modelSha256: sha,
    );
    expect(
      () => policy.beginAttempt(
        taskId: 'task-2',
        idempotencyKey: 'idem-2',
        modelSha256: sha,
      ),
      throwsA(
        predicate<A51RcaContainmentException>(
          (error) => error.reason == A51RcaContainmentReason.inFlight,
        ),
      ),
    );
    expect(
      policy.settle(epoch: first.epoch, idempotencyKey: 'idem-1'),
      isTrue,
    );
    expect(
      policy.settle(epoch: first.epoch, idempotencyKey: 'other-key'),
      isFalse,
    );
    policy.complete(first.epoch);
    expect(
      policy.settle(epoch: first.epoch, idempotencyKey: 'idem-1'),
      isFalse,
    );
    policy.markStopUnconfirmed(first.epoch);
    expect(WorkerInferenceGate.instance.acceptsWork, isTrue);

    final second = policy.beginAttempt(
      taskId: 'task-2',
      idempotencyKey: 'idem-2',
      modelSha256: sha,
    );
    expect(
      policy.settle(epoch: first.epoch, idempotencyKey: 'idem-1'),
      isFalse,
    );
    expect(
      policy.settle(epoch: second.epoch, idempotencyKey: 'idem-1'),
      isFalse,
    );
    expect(
      policy.settle(epoch: second.epoch, idempotencyKey: 'idem-2'),
      isTrue,
    );
    policy.markStopUnconfirmed(second.epoch);
    expect(WorkerInferenceGate.instance.acceptsWork, isFalse);
    expect(
      () => policy.beginAttempt(
        taskId: 'task-3',
        idempotencyKey: 'idem-3',
        modelSha256: other,
      ),
      throwsA(
        predicate<A51RcaContainmentException>(
          (error) => error.reason == A51RcaContainmentReason.engineRetired,
        ),
      ),
    );

    final cooled = A51RcaContainment(enabled: true);
    cooled.cooldownModel(sha);
    expect(
      () => cooled.beginAttempt(
        taskId: 'task',
        idempotencyKey: 'idem',
        modelSha256: sha,
      ),
      throwsA(
        predicate<A51RcaContainmentException>(
          (error) => error.reason == A51RcaContainmentReason.cooldown,
        ),
      ),
    );
    final allowed = cooled.beginAttempt(
      taskId: 'other',
      idempotencyKey: 'other',
      modelSha256: other,
    );
    expect(allowed.epoch, 1);
  });

  test('host sample parses rss, pss, faults, affinity, and thread ticks', () {
    final before = A51RcaHostSample.fromParts(
      status: '''
VmRSS:	  4096 kB
VmSwap:	     8 kB
Threads:	4
Cpus_allowed_list:	0-3
voluntary_ctxt_switches:	11
nonvoluntary_ctxt_switches:	2
''',
      stat: _stat(minflt: 20, majflt: 1, utime: 5, stime: 1),
      smapsRollup: '''
Rss:     5000 kB
Pss:     3200 kB
Swap:      12 kB
''',
      currentFrequencyKhz: const <int>[1742000, 400000],
      threads: <A51RcaThreadSample>[
        A51RcaThreadSample.parse(
          tid: '10',
          stat: _stat(minflt: 1, majflt: 0, utime: 10, stime: 1),
          status: 'Cpus_allowed_list:\t0-3\n',
          wchan: '0\n',
          stack: null,
        )!,
      ],
    );
    expect(before.vmRssKb, 4096);
    expect(before.vmSwapKb, 8);
    expect(before.pssKb, 3200);
    expect(before.smapsSwapKb, 12);
    expect(before.minflt, 20);
    expect(before.majflt, 1);
    expect(before.cpusAllowed, '0-3');
    expect(before.voluntaryContextSwitches, 11);
    expect(before.threads.single.wchan, isNull);
    expect(before.threads.single.cpusAllowed, '0-3');
    expect(before.symbolizedBacktrace, isFalse);

    final after = A51RcaHostSample.fromParts(
      threads: <A51RcaThreadSample>[
        A51RcaThreadSample.parse(
          tid: '10',
          stat: _stat(minflt: 1, majflt: 0, utime: 15, stime: 2),
          stack: '[<0>] __switch_to\n',
        )!,
        A51RcaThreadSample.parse(
          tid: '11',
          stat: _stat(minflt: 0, majflt: 0, utime: 1, stime: 0),
        )!,
      ],
    );
    expect(after.symbolizedBacktrace, isTrue);
    expect(
      A51RcaHostSample.threadCpuTickDelta(before, after),
      <int, int>{10: 6},
    );

    final channel = A51RcaHostSample.fromChannel(<Object?, Object?>{
      'status': 'VmRSS:\t100 kB\n',
      'currentFrequencyKhz': <Object?>[1000, 2.0],
      'threads': <Object?>[
        <Object?, Object?>{'tid': '7', 'stat': _stat(minflt: 0, majflt: 0, utime: 1, stime: 1)},
      ],
      'error': null,
    });
    expect(channel.vmRssKb, 100);
    expect(channel.currentFrequencyKhz, <int>[1000, 2]);
    expect(channel.threads.single.cpuTicks, 2);
    expect(channel.pssKb, isNull);
  });

  test('sha256 of a small file matches the known digest', () async {
    final file = File('${temp.path}/abc.txt')..writeAsStringSync('abc');
    expect(
      await a51RcaSha256(file),
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    );
  });
}

A51RcaCell _syncCell({
  int contextTokens = 1024,
  int outputTokens = 1,
  int? cpuThreads,
  A51RcaMode mode = A51RcaMode.syncPrefillDecode,
  int? prefillChunkSize,
}) {
  return A51RcaCell(
    contextTokens: contextTokens,
    outputTokens: outputTokens,
    mode: mode,
    cpuThreads: cpuThreads,
    prefillChunkSize: prefillChunkSize,
  );
}

Future<A51RcaRunReport> _run(
  Directory temp,
  A51RcaNative native,
  A51RcaContainment containment,
  A51RcaCell cell, {
  Duration deadline = const Duration(seconds: 5),
  Duration thermalPoll = const Duration(seconds: 2),
  Future<ThermalState> Function()? readThermal,
}) {
  return A51RcaHarness.execute(
    cell: cell,
    modelBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
    modelSha256: WorkerModelCatalog.knownGeneralArtifactSha256,
    modelPath: '${temp.path}/gemma-4-E4B-it.litertlm',
    cacheDir: '${temp.path}/cache',
    native: native,
    containment: containment,
    deadline: deadline,
    thermalPoll: thermalPoll,
    readThermal: readThermal,
  );
}

String _stat({
  required int minflt,
  required int majflt,
  required int utime,
  required int stime,
}) {
  final fields = List<String>.filled(40, '0');
  fields[0] = 'S';
  fields[7] = '$minflt';
  fields[9] = '$majflt';
  fields[11] = '$utime';
  fields[12] = '$stime';
  fields[36] = '3';
  return '42 (worker) ${fields.join(' ')}';
}

class _FakeNative implements A51RcaNative {
  final List<String> calls = <String>[];
  bool hangPrefill = false;
  bool failOpen = false;
  bool open = false;
  String? backend;
  bool? speculative;
  String? vision;
  String? audio;
  int? context;
  int? chunk;
  int? outputTokens;
  String? prefillText;
  String? messageJson;
  Completer<void>? _prefillGate;

  @override
  bool get engineOpen => open;

  @override
  Future<void> openEngine({
    required String modelPath,
    required int contextTokens,
    required String cacheDir,
    required String backend,
    required bool speculativeDecoding,
    String? visionBackend,
    String? audioBackend,
    int? prefillChunkSize,
  }) async {
    calls.add('openEngine');
    if (failOpen) {
      throw StateError('engine_create failed');
    }
    this.backend = backend;
    speculative = speculativeDecoding;
    vision = visionBackend;
    audio = audioBackend;
    context = contextTokens;
    chunk = prefillChunkSize;
    open = true;
  }

  @override
  Future<List<int>> tokenize(String text) async {
    calls.add('tokenize');
    return <int>[1, 2, 3];
  }

  @override
  Future<void> openSession({required int maxOutputTokens}) async {
    calls.add('openSession');
    outputTokens = maxOutputTokens;
  }

  @override
  Future<void> openConversation({required int maxOutputTokens}) async {
    calls.add('openConversation');
    outputTokens = maxOutputTokens;
  }

  @override
  Future<void> runPrefill(String text) async {
    calls.add('prefill');
    prefillText = text;
    if (!hangPrefill) {
      return;
    }
    final gate = Completer<void>();
    _prefillGate = gate;
    await gate.future;
  }

  @override
  Future<String> runDecode() async {
    calls.add('decode');
    return 'ok';
  }

  @override
  Future<String> sendBlocking(String messageJson) async {
    calls.add('blocking');
    this.messageJson = messageJson;
    return 'ok';
  }

  @override
  Future<void> sendStream(
    String messageJson,
    void Function(String chunk) onChunk,
  ) async {
    calls.add('stream');
    this.messageJson = messageJson;
    onChunk('ok');
  }

  @override
  Future<void> requestCancel() async {
    calls.add('cancel');
    final gate = _prefillGate;
    if (gate != null && !gate.isCompleted) {
      gate.complete();
    }
  }

  @override
  Future<void> closeSession() async {
    calls.add('closeSession');
  }

  @override
  Future<void> closeEngine() async {
    calls.add('closeEngine');
    open = false;
  }

  @override
  double? timeToFirstTokenSeconds() => 1.25;
}
