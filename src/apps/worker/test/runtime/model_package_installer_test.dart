import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:cryptography/cryptography.dart' show SimpleKeyPair;
import 'package:cryptography/dart.dart';
import 'package:edgemint_worker/config/model_package_config.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/platform/model_package_native.dart';
import 'package:edgemint_worker/runtime/model_package_installer.dart';
import 'package:edgemint_worker/runtime/model_package_signature.dart';
import 'package:edgemint_worker/runtime/model_package_state.dart';
import 'package:edgemint_worker/runtime/resumable_model_download.dart';
import 'package:edgemint_worker/runtime/runtime_exceptions.dart';
import 'package:flutter_test/flutter_test.dart';

/// Orchestration tests. The native layer is a fake whose "codec" is the
/// identity (a chunk's compressed bytes are its decoded bytes); real zstd
/// decoding is covered by the Kotlin decoder tests. "Killed" here means the
/// on-disk state such a crash leaves behind; real process kills are part of
/// the device runbook.
void main() {
  const chunkSize = 1000;
  final model = Uint8List.fromList(List<int>.generate(4400, (i) => Random(i).nextInt(256)));
  final modelSha = sha256.convert(model).toString();
  final identity = ModelPackageIdentity(
    modelId: 'gemma-4-e4b-it',
    variant: 'full',
    fileName: 'gemma-4-E4B-it.litertlm',
    sizeBytes: model.length,
    sha256: modelSha,
  );
  final policy = ResumableTransferPolicy.packageChunk.copyWith(requireHttps: false);

  late Directory root;
  late _Server server;
  late _FakeFileSystem fs;
  late SimpleKeyPair keys;
  late String publicKeyHex;
  late List<String> registered;
  late bool resident;

  List<Uint8List> chunkBytes() => [
        for (var o = 0; o < model.length; o += chunkSize)
          Uint8List.sublistView(model, o, min(o + chunkSize, model.length)),
      ];

  Map<String, Object?> manifestJson({int version = 1, String? sha, String? badChunkSha}) {
    final chunks = chunkBytes();
    var offset = 0;
    return {
      'schemaVersion': 1,
      'modelId': 'gemma-4-e4b-it',
      'packageVersion': '$version',
      'modelVariant': 'full',
      'modelFilename': 'gemma-4-E4B-it.litertlm',
      'compression': {'algorithm': 'zstd', 'level': 22, 'windowLog': 24, 'maxWindowBytes': 16777216},
      'originalSize': model.length,
      'downloadSize': model.length,
      'chunkSize': chunkSize,
      'chunkCount': chunks.length,
      'sha256': sha ?? modelSha,
      'chunks': [
        for (var i = 0; i < chunks.length; i++)
          {
            'index': i,
            'file': ModelPackageManifest.chunkFileName(i),
            'offset': (offset += chunks[i].length) - chunks[i].length,
            'compressedSize': chunks[i].length,
            'uncompressedSize': chunks[i].length,
            'compressedSha256': sha256.convert(chunks[i]).toString(),
            'uncompressedSha256': i == 2 && badChunkSha != null
                ? badChunkSha
                : sha256.convert(chunks[i]).toString(),
          },
      ],
    };
  }

  Future<void> publish(Map<String, Object?> manifest, {Uint8List? signature}) async {
    final bytes = Uint8List.fromList(utf8.encode(const JsonEncoder.withIndent('  ').convert(manifest)));
    final sig = signature ??
        Uint8List.fromList((await DartEd25519().sign(bytes, keyPair: keys)).bytes);
    server.files['manifest.json'] = bytes;
    server.files['manifest.sig'] = sig;
    final chunks = chunkBytes();
    for (var i = 0; i < chunks.length; i++) {
      server.files[ModelPackageManifest.chunkFileName(i)] = chunks[i];
    }
  }

  File modelFile() => File('${root.path}/app_flutter/gemma-4-E4B-it.litertlm');
  Directory work() => Directory('${root.path}/app_flutter/model-packages/gemma-4-e4b-it');
  Directory versionDir([int v = 1]) => Directory('${work().path}/v$v');
  ModelPackageStateStore store() => ModelPackageStateStore(
        directory: Directory('${root.path}/files/model-package-state'),
        modelId: 'gemma-4-e4b-it',
        fileSystem: fs,
      );

  ModelPackageInstaller installer({
    List<String>? trustedKeys,
    Future<void> Function(String)? register,
  }) =>
      ModelPackageInstaller(
        settings: ModelPackageSettings(
          baseUrl: Uri.parse('http://127.0.0.1:${server.port}/gemma-4-e4b-it/v1/'),
          trust: ModelPackageTrust.fromHex(trustedKeys ?? [publicKeyHex]),
          minimumPackageVersion: 1,
        ),
        fileSystem: fs,
        stateStore: store(),
        modelFile: modelFile(),
        workDirectory: work(),
        register: register ?? (path) async => registered.add(path),
        isRuntimeResident: () => resident,
        identity: identity,
        transferPolicy: policy,
        storageReserveBytes: 0,
        transferAttempts: 2,
        retryDelay: Duration.zero,
        idleTimeout: const Duration(seconds: 5),
      );

  Matcher failure(ModelPackageFailureKind kind, String code) => throwsA(
        isA<ModelPackageException>()
            .having((e) => e.kind, 'kind', kind)
            .having((e) => e.code, 'code', code),
      );

  int chunkRequests() => server.requests.where((p) => p.endsWith('.zst')).length;

  setUp(() async {
    root = await Directory.systemTemp.createTemp('model-package-installer-');
    await Directory('${root.path}/app_flutter').create(recursive: true);
    fs = _FakeFileSystem();
    server = await _Server.start();
    keys = await DartEd25519().newKeyPairFromSeed(List<int>.generate(32, (i) => i + 1));
    publicKeyHex = (await keys.extractPublicKey())
        .bytes
        .map((b) => b.toRadixString(16).padLeft(2, '0'))
        .join();
    registered = [];
    resident = false;
    await publish(manifestJson());
  });

  tearDown(() async {
    await server.close();
    await root.delete(recursive: true);
  });

  group('installation', () {
    test('MDL-010 installs, verifies, activates and cleans up', () async {
      final stages = <ModelPackageStage>{};
      final outcome = await installer().install(onProgress: (p) => stages.add(p.stage));
      expect(outcome, ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
      expect(registered, [modelFile().path]);
      expect(await versionDir().exists(), isFalse);
      expect(stages, containsAll(ModelPackageStage.values.where((s) => s != ModelPackageStage.installing)));
      final versions = await store().loadVersions();
      expect(versions.highestActivatedVersion, 1);
      final activation = (await store().loadActivation())!;
      expect(activation.state, ModelPackageActivationState.activated);
      expect(activation.modifiedMs, (await modelFile().lastModified()).millisecondsSinceEpoch);
      expect(chunkRequests(), 5);
    });

    test('an installed verified model causes zero download requests', () async {
      await installer().install();
      server.requests.clear();
      fs.hashedBytes = 0;
      expect(await installer().install(), ModelPackageOutcome.alreadyInstalled);
      expect(server.requests, isEmpty);
      expect(fs.hashedBytes, 0, reason: 'recorded hash is trusted while size and mtime match');
    });

    test('a model from the legacy download is hashed once and reused', () async {
      await modelFile().writeAsBytes(model);
      expect(await installer().install(), ModelPackageOutcome.alreadyInstalled);
      expect(server.requests, isEmpty);
      expect((await store().loadActivation())!.packageVersion, 0);
      expect(registered, [modelFile().path]);
    });

    test('a wrong model file is replaced only when the runtime does not hold it', () async {
      final wrong = Uint8List.fromList(model)..[10] ^= 1;
      await modelFile().writeAsBytes(wrong);
      resident = true;
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.activation, 'RUNTIME_RESIDENT'),
      );
      expect(await modelFile().readAsBytes(), wrong);
      resident = false;
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
    });

    test('MDL-023 insufficient storage fails before any chunk is fetched', () async {
      fs.available = model.length;
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.storage, 'INSUFFICIENT_STORAGE'),
      );
      expect(chunkRequests(), 0);
    });

    test('MDL-026 a second concurrent install is refused', () async {
      fs.decodeGate = Completer<void>();
      final first = installer().install();
      await fs.decodeStarted.future;
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.configuration, 'INSTALL_IN_PROGRESS'),
      );
      fs.decodeGate!.complete();
      expect(await first, ModelPackageOutcome.installed);
    });

    test('partial installs of other package versions are removed', () async {
      final stale = File('${versionDir(7).path}/model.installing');
      await stale.parent.create(recursive: true);
      await stale.writeAsBytes(List.filled(3000, 1));
      await installer().install();
      expect(await versionDir(7).exists(), isFalse);
    });
  });

  group('security failures never touch the model or fall through', () {
    Future<void> expectNoInstall(Matcher matcher) async {
      await expectLater(installer().install(), matcher);
      expect(chunkRequests(), 0);
      expect(await modelFile().exists(), isFalse);
      expect(registered, isEmpty);
    }

    test('MDL-003 invalid signature', () async {
      final sig = Uint8List.fromList(server.files['manifest.sig']!)..[0] ^= 1;
      server.files['manifest.sig'] = sig;
      await expectNoInstall(failure(ModelPackageFailureKind.security, 'SIGNATURE_INVALID'));
      expect(await store().versionsFile.exists(), isFalse);
    });

    test('MDL-004 signature by a key that is not trusted', () async {
      final other = await DartEd25519().newKeyPairFromSeed(List<int>.filled(32, 9));
      final otherHex = (await other.extractPublicKey())
          .bytes
          .map((int b) => b.toRadixString(16).padLeft(2, '0'))
          .join();
      await expectLater(
        installer(trustedKeys: [otherHex]).install(),
        failure(ModelPackageFailureKind.security, 'SIGNATURE_INVALID'),
      );
      expect(chunkRequests(), 0);
    });

    test('unexpected model identity', () async {
      await publish(manifestJson(sha: 'f' * 64));
      await expectNoInstall(failure(ModelPackageFailureKind.security, 'IDENTITY_MISMATCH'));
    });

    test('oversized manifest and signature responses', () async {
      server.files['manifest.json'] = Uint8List(512 * 1024 + 10);
      await expectNoInstall(failure(ModelPackageFailureKind.security, 'MANIFEST_SIZE'));
      await publish(manifestJson());
      server.files['manifest.sig'] = Uint8List(200);
      await expectNoInstall(failure(ModelPackageFailureKind.security, 'SIGNATURE_LENGTH'));
    });

    test('MDL-033 rollback below the activated version', () async {
      await store().saveVersions(ModelPackageVersionState(
        modelId: 'gemma-4-e4b-it',
        highestActivatedVersion: 2,
        manifestSha256ByVersion: {2: 'a' * 64},
      ));
      await expectNoInstall(failure(ModelPackageFailureKind.security, 'ROLLBACK_REJECTED'));
    });

    test('same version republished with a different manifest, before activation', () async {
      fs.decodeFailure = const ModelPackageException(
        ModelPackageFailureKind.storage,
        'NATIVE_IO_FAILED',
        'disk error',
      );
      await expectLater(installer().install(), throwsA(isA<ModelPackageException>()));
      fs.decodeFailure = null;
      final changed = manifestJson()..['chunkSize'] = chunkSize;
      await publish(changed);
      server.files['manifest.json'] = Uint8List.fromList(
        [...server.files['manifest.json']!, 0x0a],
      );
      server.files['manifest.sig'] = Uint8List.fromList(
        (await DartEd25519().sign(server.files['manifest.json']!, keyPair: keys)).bytes,
      );
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.security, 'VERSION_DIGEST_CONFLICT'),
      );
    });

    test('anti-rollback state survives package cleanup', () async {
      await installer().install();
      await work().delete(recursive: true);
      expect((await store().loadVersions()).highestActivatedVersion, 1);
    });

    test('an unreadable state file is set aside and the compiled minimum applies', () async {
      await store().directory.create(recursive: true);
      await store().versionsFile.writeAsString('{not json');
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await File('${store().versionsFile.path}.corrupt').exists(), isTrue);
      expect((await store().loadVersions()).highestActivatedVersion, 1);
    });
  });

  group('integrity', () {
    test('MDL-011 a corrupted chunk is retried and then rejected', () async {
      final chunks = chunkBytes();
      server.files['chunk-002.zst'] = Uint8List.fromList(chunks[2])..[0] ^= 1;
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.integrity, 'CHUNK_SHA256_MISMATCH'),
      );
      expect(server.requests.where((p) => p.endsWith('chunk-002.zst')), hasLength(3));
      expect(await modelFile().exists(), isFalse);
    });

    test('a transient bad chunk recovers on the next attempt', () async {
      final good = chunkBytes()[2];
      server.files['chunk-002.zst'] = Uint8List.fromList(good)..[0] ^= 1;
      server.onRequest = (path) {
        if (path.endsWith('chunk-002.zst')) server.files['chunk-002.zst'] = good;
      };
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
    });

    test('decoded bytes that disagree with the manifest are rejected', () async {
      await publish(manifestJson(badChunkSha: 'e' * 64));
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.integrity, 'CHUNK_OUTPUT_MISMATCH'),
      );
      expect(await modelFile().exists(), isFalse);
    });

    test('MDL-025 damage found by the final hash is repaired once', () async {
      fs.corruptAfterDecode = {1};
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
      expect(fs.decodes.where((i) => i == 1), hasLength(2));
    });

    test('MDL-025 persistent damage blocks activation', () async {
      fs.corruptAfterDecode = {1};
      fs.corruptEveryTime = true;
      await expectLater(
        installer().install(),
        failure(ModelPackageFailureKind.integrity, 'MODEL_SHA256_MISMATCH'),
      );
      expect(await modelFile().exists(), isFalse);
      expect(await versionDir().exists(), isFalse, reason: 'unverifiable output is discarded');
      expect(registered, isEmpty);
      expect((await store().loadVersions()).highestActivatedVersion, 0);
    });
  });

  group('interruption and recovery (on-disk states a crash leaves)', () {
    Future<void> commitFirst(int chunks, {bool keepCompressed = false}) async {
      final dir = versionDir();
      await dir.create(recursive: true);
      await File('${dir.path}/model.installing').writeAsBytes(model.sublist(0, chunks * chunkSize));
      final manifestSha = sha256.convert(server.files['manifest.json']!).toString();
      await File('${dir.path}/checkpoint.json').writeAsString(jsonEncode({
        'schemaVersion': 1,
        'modelId': 'gemma-4-e4b-it',
        'packageVersion': 1,
        'manifestSha256': manifestSha,
        'nextChunkIndex': chunks,
        'committedOffset': chunks * chunkSize,
      }));
      if (keepCompressed) {
        final last = chunkBytes()[chunks - 1];
        final cached = File('${dir.path}/chunks/${sha256.convert(last)}/chunk-${(chunks - 1).toString().padLeft(3, '0')}.zst');
        await cached.parent.create(recursive: true);
        await cached.writeAsBytes(last);
      }
    }

    test('MDL-017 paused during download resumes with a Range request', () async {
      var abort = false;
      server.throttleChunk = 'chunk-002.zst';
      await expectLater(
        installer().install(
          onProgress: (p) {
            if (p.downloadedBytes > 2 * chunkSize + 100) abort = true;
          },
          shouldAbort: () => abort,
        ),
        throwsA(isA<ModelDownloadPausedException>()),
      );
      server.throttleChunk = null;
      server.requests.clear();
      server.fullRequests.clear();
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
      expect(server.requests.where((p) => p.endsWith('chunk-000.zst') || p.endsWith('chunk-001.zst')), isEmpty);
      // The saved bytes of chunk 2 are reused: either resumed with a Range
      // request or, if they were already complete, not fetched at all.
      expect(server.fullRequests.where((p) => p.endsWith('chunk-002.zst')), isEmpty);
    });

    test('MDL-018 killed during extraction: uncommitted bytes are truncated', () async {
      await commitFirst(2);
      final temp = File('${versionDir().path}/model.installing');
      await temp.writeAsBytes(List.filled(700, 0xee), mode: FileMode.append);
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(await modelFile().readAsBytes(), model);
      expect(fs.decodes, [2, 3, 4]);
    });

    test('MDL-020 killed after commit, before deleting the chunk: no re-extraction', () async {
      await commitFirst(3, keepCompressed: true);
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [3, 4]);
      expect(server.requests.where((p) => p.endsWith('chunk-002.zst')), isEmpty);
      expect(await modelFile().readAsBytes(), model);
    });

    test('MDL-019 killed before commit: the chunk is decoded again exactly once', () async {
      await commitFirst(2);
      // Chunk 2 was decoded into the file but the checkpoint still says 2.
      final temp = File('${versionDir().path}/model.installing');
      await temp.writeAsBytes(model.sublist(2000, 3000), mode: FileMode.append);
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [2, 3, 4]);
      expect(await modelFile().readAsBytes(), model);
    });

    test('MDL-024 an unreadable checkpoint restarts cleanly', () async {
      await commitFirst(2);
      await File('${versionDir().path}/checkpoint.json').writeAsString('{"schemaVersion":1');
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [0, 1, 2, 3, 4]);
      expect(await modelFile().readAsBytes(), model);
    });

    test('a checkpoint for a different manifest is not trusted', () async {
      await commitFirst(2);
      final checkpoint = File('${versionDir().path}/checkpoint.json');
      final json = jsonDecode(await checkpoint.readAsString()) as Map<String, Object?>;
      json['manifestSha256'] = 'c' * 64;
      await checkpoint.writeAsString(jsonEncode(json));
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [0, 1, 2, 3, 4]);
    });

    test('a missing temporary model file restarts cleanly', () async {
      await commitFirst(2);
      await File('${versionDir().path}/model.installing').delete();
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [0, 1, 2, 3, 4]);
    });

    test('a damaged last committed chunk is redone', () async {
      await commitFirst(2);
      final temp = File('${versionDir().path}/model.installing');
      final bytes = await temp.readAsBytes();
      bytes[1500] ^= 1;
      await temp.writeAsBytes(bytes);
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(fs.decodes, [1, 2, 3, 4]);
      expect(await modelFile().readAsBytes(), model);
    });

    test('MDL-027 pause during native decoding cancels the native job', () async {
      fs.decodeWaitsForCancel = true;
      var abort = false;
      final run = installer().install(shouldAbort: () => abort);
      await fs.decodeStarted.future;
      abort = true;
      await expectLater(run, throwsA(isA<ModelDownloadPausedException>()));
      expect(fs.cancelled, isNotEmpty);
      fs.decodeWaitsForCancel = false;
      expect(await installer().install(), ModelPackageOutcome.installed);
    });

    test('MDL-036 crash before the rename: activation completes without downloading', () async {
      fs.failRenameOnce = true;
      await expectLater(installer().install(), throwsA(isA<ModelPackageException>()));
      expect((await store().loadActivation())!.state, ModelPackageActivationState.activating);
      expect(await modelFile().exists(), isFalse);
      server.requests.clear();
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(server.requests, isEmpty);
      expect(await modelFile().readAsBytes(), model);
      expect((await store().loadVersions()).highestActivatedVersion, 1);
    });

    test('MDL-036 crash after the rename, before registration', () async {
      var fail = true;
      Future<void> flakyRegister(String path) async {
        if (fail) {
          fail = false;
          throw StateError('native registration failed');
        }
        registered.add(path);
      }

      await expectLater(installer(register: flakyRegister).install(), throwsA(isA<StateError>()));
      expect(await modelFile().readAsBytes(), model);
      expect((await store().loadVersions()).highestActivatedVersion, 0,
          reason: 'the version advances only after registration');
      server.requests.clear();
      expect(await installer(register: flakyRegister).install(), ModelPackageOutcome.installed);
      expect(server.requests, isEmpty);
      expect(registered, [modelFile().path]);
      expect((await store().loadVersions()).highestActivatedVersion, 1);
    });

    test('activation waits while the runtime holds a model', () async {
      // The runtime becomes resident between download and activation.
      final installerUnderTest = installer();
      fs.decodeHook = (index) {
        if (index == 4) resident = true;
      };
      await expectLater(
        installerUnderTest.install(),
        failure(ModelPackageFailureKind.activation, 'RUNTIME_RESIDENT'),
      );
      expect(await modelFile().exists(), isFalse);
      resident = false;
      fs.decodeHook = null;
      server.requests.clear();
      expect(await installer().install(), ModelPackageOutcome.installed);
      expect(chunkRequests(), 0, reason: 'the verified temporary file is reused');
    });
  });

  test('the package installer never reads a whole model file into memory', () {
    final source = File('lib/runtime/model_package_installer.dart').readAsStringSync();
    expect(source.contains('readAsBytes'), isFalse);
    expect(source.contains('readAsBytesSync'), isFalse);
  });
}

class _Server {
  _Server(this._server);

  final HttpServer _server;
  final Map<String, Uint8List> files = {};
  final List<String> requests = [];
  final List<String> fullRequests = [];
  final Map<String, String?> ranges = {};
  String? throttleChunk;
  void Function(String path)? onRequest;

  int get port => _server.port;

  static Future<_Server> start() async {
    final server = _Server(await HttpServer.bind(InternetAddress.loopbackIPv4, 0));
    server._server.listen(server._handle);
    return server;
  }

  Future<void> _handle(HttpRequest request) async {
    final name = request.uri.pathSegments.last;
    requests.add(request.uri.path);
    final body = files[name];
    onRequest?.call(request.uri.path);
    final range = request.headers.value(HttpHeaders.rangeHeader);
    if (range != null) ranges[name] = range;
    if (range == null) fullRequests.add(request.uri.path);
    if (body == null) {
      request.response.statusCode = 404;
      await request.response.close();
      return;
    }
    final start = range == null ? 0 : int.parse(range.substring(6).split('-').first);
    request.response.statusCode = range == null ? 200 : 206;
    request.response.headers.set('ETag', '"${sha256.convert(body)}"');
    if (range != null) {
      request.response.headers.set('Content-Range', 'bytes $start-${body.length - 1}/${body.length}');
    }
    request.response.contentLength = body.length - start;
    if (name == throttleChunk) {
      for (var o = start; o < body.length; o += 100) {
        request.response.add(body.sublist(o, min(o + 100, body.length)));
        await request.response.flush();
        await Future<void>.delayed(const Duration(milliseconds: 100));
      }
    } else {
      request.response.add(body.sublist(start));
    }
    await request.response.close().catchError((Object _) {});
  }

  Future<void> close() => _server.close(force: true);
}

class _FakeFileSystem implements ModelPackageFileSystem {
  int available = 1 << 40;
  int hashedBytes = 0;
  final List<int> decodes = [];
  final Set<String> cancelled = {};
  Set<int> corruptAfterDecode = {};
  bool corruptEveryTime = false;
  bool decodeWaitsForCancel = false;
  bool failRenameOnce = false;
  ModelPackageException? decodeFailure;
  Completer<void>? decodeGate;
  Completer<void> decodeStarted = Completer<void>();
  void Function()? beforeRename;
  void Function(int index)? decodeHook;
  final Set<int> _corrupted = {};

  Future<Uint8List> _bytes(String path) async {
    final file = File(path);
    return await file.exists() ? file.readAsBytes() : Uint8List(0);
  }

  @override
  Future<DecodedChunk> decodeChunk({
    required String jobId,
    required String source,
    required String target,
    required int offset,
    required int expectedSize,
    required int windowLogMax,
  }) async {
    expect(windowLogMax, 24);
    final index = offset ~/ 1000;
    if (!decodeStarted.isCompleted) decodeStarted.complete();
    if (decodeGate != null) await decodeGate!.future;
    if (decodeWaitsForCancel) {
      while (!cancelled.contains(jobId)) {
        await Future<void>.delayed(const Duration(milliseconds: 10));
      }
      throw const ModelPackageException(ModelPackageFailureKind.cancelled, 'NATIVE_CANCELLED', 'cancelled');
    }
    if (decodeFailure != null) throw decodeFailure!;
    decodes.add(index);
    decodeHook?.call(index);
    final input = await File(source).readAsBytes();
    if (input.length != expectedSize) {
      throw const ModelPackageException(ModelPackageFailureKind.integrity, 'NATIVE_OUTPUT_SIZE', 'size');
    }
    final existing = await _bytes(target);
    final out = Uint8List(max(existing.length, offset + input.length))
      ..setAll(0, existing)
      ..setAll(offset, input);
    final digest = sha256.convert(input).toString();
    if (corruptAfterDecode.contains(index) && (corruptEveryTime || _corrupted.add(index))) {
      out[offset] ^= 0xff;
    }
    await File(target).writeAsBytes(out, flush: true);
    return DecodedChunk(sha256: digest, bytesWritten: input.length);
  }

  @override
  Future<String> sha256Range({
    required String jobId,
    required String path,
    required int offset,
    required int length,
  }) async {
    final bytes = await _bytes(path);
    if (bytes.length < offset + length) {
      throw const ModelPackageException(ModelPackageFailureKind.integrity, 'NATIVE_FILE_TOO_SHORT', 'short');
    }
    hashedBytes += length;
    return sha256.convert(Uint8List.sublistView(bytes, offset, offset + length)).toString();
  }

  @override
  Future<void> cancel(String jobId) async => cancelled.add(jobId);

  @override
  Future<void> truncate(String path, int length) async {
    final file = File(path);
    await file.parent.create(recursive: true);
    final bytes = await _bytes(path);
    if (bytes.length > length) {
      await file.writeAsBytes(Uint8List.sublistView(bytes, 0, length), flush: true);
    } else if (!await file.exists()) {
      await file.writeAsBytes(const [], flush: true);
    }
  }

  @override
  Future<void> writeFileDurably(String path, Uint8List bytes) async {
    final temp = File('$path.tmp');
    await temp.parent.create(recursive: true);
    await temp.writeAsBytes(bytes, flush: true);
    await temp.rename(path);
  }

  @override
  Future<void> renameDurably(String from, String to) async {
    beforeRename?.call();
    if (failRenameOnce) {
      failRenameOnce = false;
      throw const ModelPackageException(ModelPackageFailureKind.storage, 'NATIVE_IO_FAILED', 'rename failed');
    }
    await File(to).parent.create(recursive: true);
    await File(from).rename(to);
  }

  @override
  Future<int> availableBytes(String directory) async => available;
}
