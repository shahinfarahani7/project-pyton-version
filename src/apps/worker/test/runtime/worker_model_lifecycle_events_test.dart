import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:edgemint_worker/config/worker_config.dart';
import 'package:edgemint_worker/platform/worker_runtime_channel.dart';
import 'package:edgemint_worker/runtime/device_constraints.dart';
import 'package:edgemint_worker/runtime/device_snapshot.dart';
import 'package:edgemint_worker/runtime/encrypted_store.dart';
import 'package:edgemint_worker/runtime/resumable_model_download.dart';
import 'package:edgemint_worker/runtime/runtime_exceptions.dart';
import 'package:edgemint_worker/runtime/worker_event_recorder.dart';
import 'package:edgemint_worker/runtime/worker_model_events.dart';
import 'package:edgemint_worker/runtime/worker_pipeline_log.dart';
import 'package:edgemint_worker/worker_app_controller.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

void main() {
  final bytes = List<int>.generate(32768, (i) => i % 251);
  final digest = sha256.convert(bytes).toString();
  late Directory directory;
  late WorkerEventRecorder recorder;

  setUp(() async {
    directory = await Directory.systemTemp.createTemp('model-events-test-');
    recorder = WorkerEventRecorder(store: InMemoryWorkerEventQueueStore());
    WorkerEventRecorder.instance = recorder;
  });
  tearDown(() async {
    recorder.dispose();
    WorkerEventRecorder.instance = null;
    await directory.delete(recursive: true);
  });

  List<String?> codes() => [for (final e in recorder.pending) e.eventCode];
  WorkerAppEvent only(String code) =>
      recorder.pending.singleWhere((e) => e.eventCode == code);

  File partial() => File('${directory.path}/$digest/model.litertlm.part');

  ResumableModelDownload downloader({int attempts = 1}) => ResumableModelDownload(
    directory: directory,
    fileName: 'model.litertlm',
    expectedBytes: bytes.length,
    expectedSha256: digest,
    maxAttempts: attempts,
    retryDelay: Duration.zero,
  );

  Future<Uri> serve(Future<void> Function(HttpRequest) handler) async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen(handler);
    return Uri.parse('http://127.0.0.1:${server.port}/model');
  }

  Future<void> healthy(HttpRequest request) async {
    final range = request.headers.value(HttpHeaders.rangeHeader);
    final start = range == null ? 0 : int.parse(range.substring(6).split('-').first);
    request.response.statusCode = range == null ? 200 : 206;
    if (range != null) {
      request.response.headers.set(
        'Content-Range',
        'bytes $start-${bytes.length - 1}/${bytes.length}',
      );
    }
    request.response.contentLength = bytes.length - start;
    request.response.add(bytes.sublist(start));
    await request.response.close();
  }

  Future<void> cutConnection(HttpRequest request) async {
    final socket = await request.response.detachSocket(writeHeaders: false);
    socket.add(
      ascii.encode(
        'HTTP/1.1 200 OK\r\nContent-Length: ${bytes.length}\r\n'
        'Connection: close\r\n\r\n',
      ),
    );
    socket.add(bytes.sublist(0, 8192));
    await socket.flush();
    await socket.close();
  }

  Future<void> seed(List<int> value) async {
    await partial().parent.create(recursive: true);
    await partial().writeAsBytes(value, flush: true);
  }

  test('fresh download records start, milestones, verification and completion', () async {
    final url = await serve(healthy);
    await downloader().download(url: url, onProgress: (_) {});

    expect(codes().first, ModelEventCodes.downloadStarted);
    expect(codes(), containsAllInOrder([
      ModelEventCodes.downloadStarted,
      ModelEventCodes.verifyPassed,
      ModelEventCodes.downloadCompleted,
    ]));
    expect(codes(), isNot(contains(ModelEventCodes.downloadFailed)));
    final completed = only(ModelEventCodes.downloadCompleted);
    expect(completed.outcome, WorkerEventOutcome.success);
    expect(completed.attributes['bytesTotal'], bytes.length);
    expect(completed.durationMs, isNotNull);
    final milestones = recorder.pending
        .where((e) => e.eventCode == ModelEventCodes.downloadProgress)
        .map((e) => e.attributes['percent'])
        .toList();
    expect(milestones.toSet().length, milestones.length, reason: 'each milestone once');
  });

  test('a cut connection records the failure, then the restart records a resume', () async {
    final broken = await serve(cutConnection);
    await expectLater(
      downloader().download(url: broken, onProgress: (_) {}),
      throwsA(isA<HttpException>()),
    );
    final failed = only(ModelEventCodes.downloadFailed);
    expect(failed.level, WorkerEventLevel.error);
    expect(failed.errorCode, 'MODEL_DOWNLOAD_HTTP');
    expect(failed.attributes['bytesTotal'], bytes.length);

    final restored = await serve(healthy);
    await downloader().download(url: restored, onProgress: (_) {});
    final resumed = only(ModelEventCodes.downloadResumed);
    expect(resumed.attributes['resumeOffset'], 8192);
    expect(resumed.attributes['percent'], 25);
    expect(codes().last, ModelEventCodes.downloadCompleted);
  });

  test('a transient 503 records a retry warning, not a failure', () async {
    await seed(bytes.sublist(0, 8192));
    var count = 0;
    final url = await serve((request) async {
      if (++count == 1) {
        request.response.statusCode = 503;
        await request.response.close();
      } else {
        await healthy(request);
      }
    });
    await downloader(attempts: 2).download(url: url, onProgress: (_) {});
    final retry = only(ModelEventCodes.downloadRetry);
    expect(retry.level, WorkerEventLevel.warn);
    expect(retry.attributes['attempt'], 1);
    expect(codes(), isNot(contains(ModelEventCodes.downloadFailed)));
  });

  test('corrupt bytes record one verification failure and the caller does not repeat it', () async {
    await seed(List<int>.filled(bytes.length, 0));
    final url = await serve(healthy);
    Object? thrown;
    try {
      await downloader().download(url: url, onProgress: (_) {});
    } catch (error) {
      thrown = error;
    }
    expect(thrown, isA<StateError>());

    final verify = only(ModelEventCodes.verifyFailed);
    expect(verify.errorCode, 'MODEL_INTEGRITY_SHA_MISMATCH');
    expect(verify.attributes['expectedBytes'], bytes.length);
    expect(verify.attributes['actualBytes'], bytes.length);
    expect((verify.attributes['hashPrefix'] as String).length, 8);
    expect(codes(), isNot(contains(ModelEventCodes.downloadFailed)));

    WorkerModelEvents.recordFailureOnce('Model setup failed', thrown!);
    expect(
      recorder.pending.where((e) => e.outcome == WorkerEventOutcome.failure),
      hasLength(1),
      reason: 'controller must not record the same failure twice',
    );
  });

  test('pausing records a pause event, not an error', () async {
    await seed(bytes.sublist(0, 16000));
    final url = await serve(healthy);
    await expectLater(
      downloader().download(url: url, onProgress: (_) {}, shouldAbort: () => true),
      throwsA(isA<ModelDownloadPausedException>()),
    );
    final paused = only(ModelEventCodes.downloadPaused);
    expect(paused.level, WorkerEventLevel.info);
    expect(recorder.pending.where((e) => e.level == WorkerEventLevel.error), isEmpty);
  });

  test('model failures are classified into the stage where they happened', () {
    final cases = <Object, (String, String)>{
      ModelIntegrityException('Model digest mismatch'): (
        ModelEventCodes.verifyFailed,
        'MODEL_INTEGRITY_FAILED',
      ),
      ModelFormatUnsupportedException('wrongEngine'): (
        ModelEventCodes.formatUnsupported,
        'MODEL_FORMAT_WRONG_ENGINE',
      ),
      ConstraintBlockedException(ConstraintViolation.storageLow): (
        ModelEventCodes.admissionRejected,
        'MODEL_ADMISSION_STORAGE_LOW',
      ),
      TimeoutException('idle'): (ModelEventCodes.downloadFailed, 'MODEL_DOWNLOAD_TIMEOUT'),
      const SocketException('reset'): (ModelEventCodes.downloadFailed, 'MODEL_DOWNLOAD_NETWORK'),
      const FileSystemException('write', '/x', OSError('No space left', 28)): (
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_DISK_FULL',
      ),
      StateError('Download finished but Gemma could not be activated.'): (
        ModelEventCodes.activateFailed,
        'MODEL_ACTIVATION_FAILED',
      ),
      StateError('Server did not accept resume. Saved model bytes kept'): (
        ModelEventCodes.downloadFailed,
        'MODEL_DOWNLOAD_RESUME_UNSUPPORTED',
      ),
      const ModelDownloadPausedException(): (
        ModelEventCodes.downloadPaused,
        'MODEL_DOWNLOAD_PAUSED',
      ),
      ArgumentError('other'): (ModelEventCodes.downloadFailed, 'MODEL_SETUP_FAILED'),
    };
    cases.forEach((error, expected) {
      final kind = WorkerModelEvents.classify(error);
      expect((kind.eventCode, kind.errorCode), expected, reason: '$error');
    });
  });

  test('an inference failure event carries lengths, never prompt or model output', () {
    const prompt = 'Summarize the confidential acquisition of ACME';
    WorkerPipelineLog.failure(
      WorkerPipelineLog.model,
      ModelEventCodes.inferenceFailed,
      'Inference failed',
      error: const FormatException('Unexpected end of JSON', '{"summary": "ACME will pay'),
      errorCode: 'INFERENCE_FORMATEXCEPTION',
      attributes: {
        'stage': 'inference',
        'inputChars': prompt.length,
        'prompt': prompt,
        'output': '{"summary": "ACME will pay',
      },
    );
    final event = only(ModelEventCodes.inferenceFailed);
    final serialized = jsonEncode(event.toJson());
    expect(serialized, isNot(contains('ACME')));
    expect(event.attributes, {'stage': 'inference', 'inputChars': prompt.length});
    expect(event.errorType, 'FormatException');
  });

  test('diagnostic uploads stay off while the radio is offline or unknown', () async {
    final channel = _NetworkChannel(NetworkKind.offline);
    final controller = WorkerAppController(
      config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:65535')),
      platform: channel,
      httpClient: _CountingHttpClient(),
      encryptedStore: InMemoryEncryptedStore(),
    );
    addTearDown(controller.dispose);
    controller.debugAdoptLiveSession(workerId: 'wrk_1', accessToken: 'tok');

    expect(controller.deviceNetwork, NetworkKind.unknown);
    expect(controller.canUploadDiagnosticEvents, isFalse, reason: 'radio not probed yet');

    await controller.refreshDeviceNetwork();
    expect(controller.isDeviceOffline, isTrue);
    expect(controller.canUploadDiagnosticEvents, isFalse);
    expect(only('network.offline').level, WorkerEventLevel.warn);

    channel.network = NetworkKind.wifi;
    await controller.refreshDeviceNetwork();
    expect(controller.canUploadDiagnosticEvents, isTrue);
    expect(only('network.restored').outcome, WorkerEventOutcome.success);
  });
}

class _CountingHttpClient extends http.BaseClient {
  int sent = 0;

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) {
    sent += 1;
    throw const SocketException('offline');
  }
}

class _NetworkChannel extends NoopWorkerRuntimeChannel {
  _NetworkChannel(this.network);

  NetworkKind network;

  @override
  Future<DeviceSnapshot> readDeviceSnapshot() async {
    return snapshot.copyWith(network: network);
  }
}
