import 'dart:io';

import 'package:edgemint_worker/runtime/worker_event_recorder.dart';
import 'package:edgemint_worker/runtime/worker_pipeline_log.dart';
import 'package:flutter_test/flutter_test.dart';

class _Clock {
  DateTime now = DateTime.utc(2026, 11, 29, 8);
  DateTime call() => now;
}

class _Uploader {
  final batches = <List<WorkerAppEvent>>[];
  final keys = <String>[];
  bool fail = false;

  Future<void> call(List<WorkerAppEvent> events, String key) async {
    if (fail) {
      throw const SocketException('connection refused');
    }
    batches.add(events);
    keys.add(key);
  }
}

WorkerEventRecorder _recorder(_Clock clock, {int maxEvents = 2000, int maxBytes = 1 << 20}) =>
    WorkerEventRecorder(
      store: InMemoryWorkerEventQueueStore(),
      clock: clock.call,
      maxEvents: maxEvents,
      maxBytes: maxBytes,
      flushInterval: const Duration(hours: 1),
    );

void _recordN(WorkerEventRecorder recorder, int count) {
  for (var i = 0; i < count; i++) {
    recorder.record(
      level: WorkerEventLevel.info,
      phase: 'MODEL',
      message: 'event $i',
      eventCode: 'model.download.progress',
    );
  }
}

void main() {
  tearDown(() {
    WorkerEventRecorder.instance?.dispose();
    WorkerEventRecorder.instance = null;
  });

  test('no upload happens while the gate is closed (offline or no session)', () async {
    final clock = _Clock();
    final uploader = _Uploader();
    final recorder = _recorder(clock);
    var online = false;
    recorder.attachUploader(uploader: uploader.call, canUpload: () => online);
    _recordN(recorder, 3);

    expect(await recorder.flush(), 0);
    expect(uploader.batches, isEmpty);
    expect(recorder.pending, hasLength(3));

    online = true;
    expect(await recorder.flush(), 3);
    expect(uploader.batches.single.map((e) => e.message), ['event 0', 'event 1', 'event 2']);
    expect(recorder.pending, isEmpty);
    recorder.dispose();
  });

  test('a failed batch stays queued and is retried only after backoff', () async {
    final clock = _Clock();
    final uploader = _Uploader()..fail = true;
    final recorder = _recorder(clock);
    recorder.attachUploader(uploader: uploader.call, canUpload: () => true);
    _recordN(recorder, 2);

    expect(await recorder.flush(), 0);
    expect(recorder.pending, hasLength(2));
    expect(recorder.consecutiveFailures, 1);
    expect(recorder.retryNotBefore, clock.now.add(const Duration(seconds: 30)));

    uploader.fail = false;
    clock.now = clock.now.add(const Duration(seconds: 10));
    expect(await recorder.flush(), 0, reason: 'still inside backoff window');
    expect(uploader.batches, isEmpty);

    clock.now = clock.now.add(const Duration(seconds: 25));
    expect(await recorder.flush(), 2);
    expect(recorder.pending, isEmpty);
    expect(recorder.consecutiveFailures, 0);
    expect(recorder.retryNotBefore, isNull);
    recorder.dispose();
  });

  test('backoff doubles and is capped', () async {
    final clock = _Clock();
    final uploader = _Uploader()..fail = true;
    final recorder = _recorder(clock);
    recorder.attachUploader(uploader: uploader.call, canUpload: () => true);
    _recordN(recorder, 1);
    final delays = <Duration>[];
    for (var i = 0; i < 8; i++) {
      await recorder.flush(ignoreBackoff: true);
      delays.add(recorder.retryNotBefore!.difference(clock.now));
    }
    expect(delays.take(4), [
      const Duration(seconds: 30),
      const Duration(seconds: 60),
      const Duration(seconds: 120),
      const Duration(seconds: 240),
    ]);
    expect(delays.last, const Duration(minutes: 15));
    recorder.dispose();
  });

  test('uploads are split into batches of at most 200 with distinct idempotency keys', () async {
    final clock = _Clock();
    final uploader = _Uploader();
    final recorder = _recorder(clock);
    recorder.attachUploader(uploader: uploader.call, canUpload: () => true);
    _recordN(recorder, 450);

    expect(await recorder.flush(), 450);
    expect(uploader.batches.map((b) => b.length), [200, 200, 50]);
    expect(uploader.keys.toSet(), hasLength(3));
    final ids = uploader.batches.expand((b) => b).map((e) => e.clientEventId).toSet();
    expect(ids, hasLength(450));
    recorder.dispose();
  });

  test('queue cap drops oldest events and reports how many were dropped', () async {
    final clock = _Clock();
    final uploader = _Uploader();
    final recorder = _recorder(clock, maxEvents: 5);
    _recordN(recorder, 8);
    expect(recorder.pending.map((e) => e.message), ['event 3', 'event 4', 'event 5', 'event 6', 'event 7']);
    expect(recorder.droppedEvents, 3);

    recorder.attachUploader(uploader: uploader.call, canUpload: () => true);
    await recorder.flush();
    final sent = uploader.batches.expand((b) => b).toList();
    final dropped = sent.firstWhere((e) => e.eventCode == 'worker.events.dropped');
    expect(dropped.attributes['droppedEvents'], 3);
    expect(dropped.level, WorkerEventLevel.warn);
    expect(recorder.droppedEvents, 0);
    recorder.dispose();
  });

  test('byte cap is enforced as well as the count cap', () {
    final clock = _Clock();
    final recorder = _recorder(clock, maxBytes: 2000);
    for (var i = 0; i < 20; i++) {
      recorder.record(level: WorkerEventLevel.info, phase: 'BOOT', message: 'x' * 300);
    }
    final bytes = recorder.pending.fold<int>(0, (sum, e) => sum + e.approximateBytes);
    expect(bytes, lessThanOrEqualTo(2000));
    expect(recorder.droppedEvents, greaterThan(0));
  });

  test('task content, secrets and unknown attributes never leave the phone', () async {
    final clock = _Clock();
    final uploader = _Uploader();
    final recorder = _recorder(clock);
    recorder.attachUploader(uploader: uploader.call, canUpload: () => true);
    recorder.record(
      level: WorkerEventLevel.error,
      phase: 'EXEC',
      message: 'stage failed prompt="Summarize the secret merger" response="The merger is"',
      error: const FormatException('Unexpected character', '{"summary": "confidential model output"'),
      attributes: {
        'stage': 'map',
        'prompt': 'Summarize the secret merger',
        'output': 'confidential model output',
        'accessToken': 'tok_abcdefghijklmnop',
        'reason': 'Bearer abcdefghijklmnopqrstuvwxyz for boss@example.com',
        'nested': {'x': 1},
      },
    );
    await recorder.flush();
    final event = uploader.batches.single.single;
    final serialized = event.toJson().toString();
    expect(serialized, isNot(contains('secret merger')));
    expect(serialized, isNot(contains('confidential model output')));
    expect(serialized, isNot(contains('abcdefghijklmnop')));
    expect(serialized, isNot(contains('boss@example.com')));
    expect(event.attributes.keys, unorderedEquals(['stage', 'reason']));
    expect(event.message, contains('prompt=[omitted]'));
    expect(event.message, contains('FormatException: Unexpected character'));
    expect(event.errorType, 'FormatException');
    recorder.dispose();
  });

  test('file store survives a restart and merges events recorded before load', () async {
    final dir = await Directory.systemTemp.createTemp('worker_events_');
    addTearDown(() => dir.delete(recursive: true));
    final clock = _Clock();

    final first = WorkerEventRecorder(store: FileWorkerEventQueueStore(dir.path), clock: clock.call);
    _recordN(first, 2);
    await first.persistNow();
    first.dispose();

    final second = WorkerEventRecorder(store: InMemoryWorkerEventQueueStore(), clock: clock.call);
    second.record(level: WorkerEventLevel.fatal, phase: 'CRASH', message: 'early crash');
    await second.useStore(FileWorkerEventQueueStore(dir.path));
    expect(second.pending.map((e) => e.message), ['event 0', 'event 1', 'early crash']);
    expect(second.pending.last.sequence, greaterThan(second.pending[1].sequence));

    final third = WorkerEventRecorder(store: FileWorkerEventQueueStore(dir.path), clock: clock.call);
    await third.load();
    expect(third.pending, hasLength(3));
    second.dispose();
    third.dispose();
  });

  test('a corrupt queue file does not block startup', () async {
    final dir = await Directory.systemTemp.createTemp('worker_events_bad_');
    addTearDown(() => dir.delete(recursive: true));
    await File('${dir.path}/worker_app_events_queue.json').writeAsString('{not json');
    final recorder = WorkerEventRecorder(store: FileWorkerEventQueueStore(dir.path));
    await recorder.load();
    expect(recorder.pending, isEmpty);
    recorder.record(level: WorkerEventLevel.info, phase: 'BOOT', message: 'after corrupt file');
    expect(recorder.pending, hasLength(1));
  });

  test('WorkerPipelineLog keeps info local and uploads errors and structured events', () {
    final recorder = _recorder(_Clock());
    WorkerEventRecorder.instance = recorder;

    WorkerPipelineLog.info(WorkerPipelineLog.exec, 'prompt="private task text"');
    expect(recorder.pending, isEmpty);

    WorkerPipelineLog.error(WorkerPipelineLog.heartbeat, 'Heartbeat failed', StateError('boom'));
    WorkerPipelineLog.success(
      WorkerPipelineLog.model,
      'model.ready',
      'Model ready',
      duration: const Duration(milliseconds: 1500),
    );
    WorkerPipelineLog.failure(
      WorkerPipelineLog.model,
      'model.verify.failed',
      'Verification failed',
      errorCode: 'MODEL_INTEGRITY_SHA_MISMATCH',
    );

    final events = recorder.pending;
    expect(events.map((e) => e.level), [
      WorkerEventLevel.error,
      WorkerEventLevel.info,
      WorkerEventLevel.error,
    ]);
    expect(events[0].phase, 'HEARTBEAT');
    expect(events[0].errorType, 'StateError');
    expect(events[1].outcome, WorkerEventOutcome.success);
    expect(events[1].durationMs, 1500);
    expect(events[2].errorCode, 'MODEL_INTEGRITY_SHA_MISMATCH');
    expect(events[2].outcome, WorkerEventOutcome.failure);
  });

  test('client event ids satisfy the server contract', () {
    final recorder = _recorder(_Clock());
    _recordN(recorder, 5);
    final pattern = RegExp(r'^[A-Za-z0-9_.:-]{8,64}$');
    for (final event in recorder.pending) {
      expect(pattern.hasMatch(event.clientEventId), isTrue, reason: event.clientEventId);
    }
    expect(recorder.pending.map((e) => e.clientEventId).toSet(), hasLength(5));
  });

  test('events during an assignment inherit its id until the assignment ends', () {
    final recorder = _recorder(_Clock());
    WorkerEventRecorder.instance = recorder;
    recorder.bindAssignment(assignmentId: 'tsk_dev_1', taskType: 'text.direct');
    recorder.record(
      level: WorkerEventLevel.info,
      phase: 'MODEL',
      message: 'Inference session opening',
      eventCode: 'model.inference.session_opening',
    );
    expect(recorder.pending.single.assignmentId, 'tsk_dev_1');
    expect(recorder.pending.single.taskType, 'text.direct');
    recorder.record(
      level: WorkerEventLevel.error,
      phase: 'ASSIGN',
      message: 'Assignment failed',
      eventCode: 'assignment.failed',
      assignmentId: 'tsk_other',
    );
    expect(recorder.pending.last.assignmentId, 'tsk_other');
    recorder.clearAssignment('tsk_dev_1');
    recorder.record(
      level: WorkerEventLevel.info,
      phase: 'MODEL',
      message: 'after the assignment',
      eventCode: 'model.ready',
    );
    expect(recorder.pending.last.assignmentId, isNull);
    expect(recorder.pending.last.taskType, isNull);
  });
}
