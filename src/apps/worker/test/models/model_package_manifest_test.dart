import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/models/worker_model_catalog.dart';
import 'package:flutter_test/flutter_test.dart';

/// Byte-exact copy of
/// ~/Desktop/Gemma-Compression-Test/window-tuned/chunk64-wlog24/manifest.json
/// (zstd -22, 64 MiB chunks, windowLog 24), the validated reference package.
const _referenceManifestPath =
    'test/fixtures/model_package/gemma-4-e4b-it-v1.manifest.json';
const _referenceManifestSha256 =
    'bd92fdde05b2972ea63a1e944ea5e68f6d515c09666e48cb23872c32e1e7c879';

const _hashA =
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const _hashB =
    'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';

/// Three chunks of 1000 bytes with a 500-byte tail.
Map<String, Object?> _synthetic() {
  const sizes = [1000, 1000, 500];
  const compressed = [700, 650, 300];
  var offset = 0;
  final chunks = <Map<String, Object?>>[];
  for (var i = 0; i < sizes.length; i++) {
    chunks.add({
      'index': i,
      'file': 'chunk-${i.toString().padLeft(3, '0')}.zst',
      'offset': offset,
      'compressedSize': compressed[i],
      'uncompressedSize': sizes[i],
      'compressedSha256': _hashA,
      'uncompressedSha256': _hashB,
    });
    offset += sizes[i];
  }
  return {
    'schemaVersion': 1,
    'modelId': 'test-model',
    'packageVersion': '3',
    'modelVariant': 'full',
    'modelFilename': 'test-model.litertlm',
    'compression': {
      'algorithm': 'zstd',
      'level': 22,
      'windowLog': 24,
      'maxWindowBytes': 16777216,
    },
    'originalSize': 2500,
    'downloadSize': 1650,
    'chunkSize': 1000,
    'chunkCount': 3,
    'sha256': _hashA,
    'chunks': chunks,
  };
}

Uint8List _bytes(Object? json) => Uint8List.fromList(utf8.encode(jsonEncode(json)));

List<Map<String, Object?>> _chunksOf(Map<String, Object?> manifest) =>
    (manifest['chunks']! as List).cast<Map<String, Object?>>();

Map<String, Object?> _compressionOf(Map<String, Object?> manifest) =>
    manifest['compression']! as Map<String, Object?>;

void _expectRejected(Uint8List bytes, String code) {
  expect(
    () => ModelPackageManifest.parse(bytes),
    throwsA(
      isA<ModelPackageException>()
          .having((e) => e.kind, 'kind', ModelPackageFailureKind.security)
          .having((e) => e.code, 'code', code),
    ),
  );
}

void _expectMutationRejected(
  void Function(Map<String, Object?> manifest) mutate,
  String code,
) {
  final manifest = _synthetic();
  mutate(manifest);
  _expectRejected(_bytes(manifest), code);
}

void main() {
  group('reference package manifest', () {
    late Uint8List bytes;

    setUpAll(() {
      bytes = File(_referenceManifestPath).readAsBytesSync();
    });

    test('fixture is the unmodified reference manifest', () {
      expect(bytes.length, 19690);
      expect(sha256.convert(bytes).toString(), _referenceManifestSha256);
    });

    test('parses with the validated packaging parameters (unsigned parse only)', () {
      final manifest = ModelPackageManifest.parse(bytes);

      expect(manifest.schemaVersion, 1);
      expect(manifest.packageVersion, 1);
      expect(manifest.compression.algorithm, 'zstd');
      expect(manifest.compression.level, 22);
      expect(manifest.compression.windowLog, 24);
      expect(manifest.compression.maxWindowBytes, 16777216);
      expect(manifest.chunkSize, 67108864);
      expect(manifest.chunkCount, 55);
      expect(manifest.downloadSize, 3076471470);
      expect(manifest.largestCompressedChunk, 61942036);
      expect(manifest.chunks.last.offset, 3623878656);
      expect(manifest.chunks.last.uncompressedSize, 35651584);
      expect(manifest.chunks.last.end, manifest.originalSize);
    });

    test('binds to the catalog general model identity', () {
      final manifest = ModelPackageManifest.parse(bytes);

      expect(manifest.modelId, WorkerModelCatalog.profileId);
      expect(manifest.modelFilename, WorkerModelCatalog.fileName);
      expect(manifest.originalSize, WorkerModelCatalog.knownGeneralArtifactSizeBytes);
      expect(manifest.sha256, WorkerModelCatalog.knownGeneralArtifactSha256);
      manifest.requireIdentity(ModelPackageIdentity.catalogGeneral);
    });

    test('a single changed digit in the reference manifest is rejected', () {
      final text = utf8.decode(bytes);
      final tampered = text.replaceFirst(
        '"offset": 67108864',
        '"offset": 67108865',
      );
      expect(tampered, isNot(text));
      _expectRejected(Uint8List.fromList(utf8.encode(tampered)), 'CHUNK_OFFSET');
    });
  });

  group('structural validation', () {
    test('valid synthetic manifest is accepted', () {
      final manifest = ModelPackageManifest.parse(_bytes(_synthetic()));
      expect(manifest.chunkCount, 3);
      expect(manifest.packageVersion, 3);
    });

    test('MDL-005 unsupported schema version', () {
      _expectMutationRejected((m) => m['schemaVersion'] = 2, 'UNSUPPORTED_SCHEMA');
      _expectMutationRejected((m) => m['schemaVersion'] = '1', 'MANIFEST_SHAPE');
    });

    test('unknown or missing fields are rejected', () {
      _expectMutationRejected((m) => m['extra'] = true, 'MANIFEST_SHAPE');
      _expectMutationRejected((m) => m.remove('downloadSize'), 'MANIFEST_SHAPE');
      _expectMutationRejected(
        (m) => _chunksOf(m)[1]['note'] = 'x',
        'MANIFEST_SHAPE',
      );
      _expectMutationRejected(
        (m) => _compressionOf(m).remove('windowLog'),
        'MANIFEST_SHAPE',
      );
    });

    test('non-object, non-JSON, non-UTF-8 and oversized input', () {
      _expectRejected(_bytes([1, 2]), 'MANIFEST_SHAPE');
      _expectRejected(Uint8List.fromList(utf8.encode('{"schemaVersion":')), 'MANIFEST_NOT_JSON');
      _expectRejected(Uint8List.fromList([0x7b, 0xff, 0xfe, 0x7d]), 'MANIFEST_NOT_JSON');
      _expectRejected(Uint8List(0), 'MANIFEST_SIZE');
      _expectRejected(Uint8List(512 * 1024 + 1), 'MANIFEST_SIZE');
    });

    test('package version must be a canonical positive number string', () {
      for (final bad in <Object>['0', '01', '1.0', '-1', '', ' 1', '1234567890', 1]) {
        _expectMutationRejected((m) => m['packageVersion'] = bad, 'MANIFEST_SHAPE');
      }
    });

    test('MDL-006 invalid chunk sequence', () {
      _expectMutationRejected((m) => _chunksOf(m)[1]['index'] = 2, 'CHUNK_SEQUENCE');
      _expectMutationRejected((m) {
        final chunks = _chunksOf(m);
        final first = chunks[0];
        chunks[0] = chunks[1];
        chunks[1] = first;
      }, 'CHUNK_SEQUENCE');
      _expectMutationRejected((m) => _chunksOf(m).removeLast(), 'CHUNK_COUNT');
      _expectMutationRejected((m) => m['chunkCount'] = 4, 'CHUNK_COUNT');
    });

    test('MDL-007 overlapping or discontinuous offsets', () {
      _expectMutationRejected((m) => _chunksOf(m)[1]['offset'] = 999, 'CHUNK_OFFSET');
      _expectMutationRejected((m) => _chunksOf(m)[1]['offset'] = 1001, 'CHUNK_OFFSET');
      _expectMutationRejected((m) => _chunksOf(m)[0]['offset'] = 1, 'CHUNK_OFFSET');
    });

    test('MDL-008 unsafe or non-canonical file names', () {
      for (final bad in [
        '../chunk-001.zst',
        '/data/chunk-001.zst',
        'chunk-001.zst/../x',
        r'..\chunk-001.zst',
        'chunk-1.zst',
        'chunk-002.zst',
        'chunk-001.zst ',
      ]) {
        final manifest = _synthetic();
        _chunksOf(manifest)[1]['file'] = bad;
        expect(
          () => ModelPackageManifest.parse(_bytes(manifest)),
          throwsA(isA<ModelPackageException>()),
          reason: bad,
        );
      }
      _expectMutationRejected((m) => _chunksOf(m)[1]['file'] = 'chunk-002.zst', 'UNSAFE_FILE_NAME');
      _expectMutationRejected((m) => m['modelFilename'] = '../model.litertlm', 'MANIFEST_SHAPE');
      _expectMutationRejected((m) => m['modelFilename'] = 'a..litertlm', 'UNSAFE_FILE_NAME');
    });

    test('MDL-009 unsupported decoder window or algorithm', () {
      _expectMutationRejected((m) {
        _compressionOf(m)['windowLog'] = 25;
        _compressionOf(m)['maxWindowBytes'] = 33554432;
      }, 'UNSUPPORTED_WINDOW');
      _expectMutationRejected(
        (m) => _compressionOf(m)['maxWindowBytes'] = 8388608,
        'UNSUPPORTED_WINDOW',
      );
      _expectMutationRejected(
        (m) => _compressionOf(m)['algorithm'] = 'xz',
        'UNSUPPORTED_COMPRESSION',
      );
      _expectMutationRejected(
        (m) => _compressionOf(m)['level'] = 23,
        'UNSUPPORTED_COMPRESSION',
      );
    });

    test('chunk sizes must tile the original size', () {
      _expectMutationRejected((m) => _chunksOf(m)[1]['uncompressedSize'] = 999, 'CHUNK_SIZE');
      _expectMutationRejected((m) {
        _chunksOf(m)[2]['uncompressedSize'] = 1001;
      }, 'CHUNK_SIZE');
      _expectMutationRejected((m) => m['originalSize'] = 2501, 'ORIGINAL_SIZE');
      _expectMutationRejected((m) => m['downloadSize'] = 1651, 'DOWNLOAD_SIZE');
      _expectMutationRejected((m) => _chunksOf(m)[0]['compressedSize'] = 0, 'MANIFEST_BOUNDS');
      _expectMutationRejected(
        (m) => _chunksOf(m)[0]['compressedSize'] = 1000 + (1000 >> 7) + 1025,
        'MANIFEST_BOUNDS',
      );
    });

    test('integers, hashes and size bounds are strict', () {
      _expectMutationRejected((m) => m['originalSize'] = 2500.0, 'MANIFEST_SHAPE');
      _expectMutationRejected((m) => m['chunkSize'] = 0, 'MANIFEST_BOUNDS');
      _expectMutationRejected((m) => m['chunkSize'] = 256 * 1024 * 1024 + 1, 'MANIFEST_BOUNDS');
      _expectMutationRejected((m) => m['originalSize'] = -1, 'MANIFEST_BOUNDS');
      _expectMutationRejected(
        (m) => m['originalSize'] = 16 * 1024 * 1024 * 1024 + 1,
        'MANIFEST_BOUNDS',
      );
      _expectMutationRejected((m) => m['chunkCount'] = 1025, 'MANIFEST_BOUNDS');
      _expectMutationRejected((m) => m['sha256'] = _hashA.toUpperCase(), 'MANIFEST_SHAPE');
      _expectMutationRejected((m) => m['sha256'] = _hashA.substring(1), 'MANIFEST_SHAPE');
      _expectMutationRejected(
        (m) => _chunksOf(m)[2]['uncompressedSha256'] = 'g${_hashB.substring(1)}',
        'MANIFEST_SHAPE',
      );
    });
  });

  group('strict JSON', () {
    String text() => jsonEncode(_synthetic());
    Uint8List utf8Bytes(String value) => Uint8List.fromList(utf8.encode(value));

    test('duplicate top-level member, even with an identical value', () {
      final duplicated = text().replaceFirst('{', '{"schemaVersion":1,');
      _expectRejected(utf8Bytes(duplicated), 'MANIFEST_DUPLICATE_KEY');
    });

    test('duplicate member inside compression and inside one chunk', () {
      final compression = text().replaceFirst(
        '"algorithm":"zstd"',
        '"algorithm":"zstd","algorithm":"zstd"',
      );
      _expectRejected(utf8Bytes(compression), 'MANIFEST_DUPLICATE_KEY');
      final chunk = text().replaceFirst(
        '"offset":1000',
        '"offset":1000,"offset":1000',
      );
      _expectRejected(utf8Bytes(chunk), 'MANIFEST_DUPLICATE_KEY');
    });

    test('duplicate written with a Unicode escape', () {
      final escaped = text().replaceFirst('{', r'{"\u006dodelId":"test-model",');
      _expectRejected(utf8Bytes(escaped), 'MANIFEST_DUPLICATE_KEY');
      final allEscaped = text().replaceFirst(
        '{',
        r'{"\u0073\u0063\u0068\u0065\u006D\u0061Version":1,',
      );
      _expectRejected(utf8Bytes(allEscaped), 'MANIFEST_DUPLICATE_KEY');
    });

    test('the same member name in different objects is allowed', () {
      // Every chunk has `index`, `offset`, ...; the root and chunks differ.
      expect(ModelPackageManifest.parse(utf8Bytes(text())).chunkCount, 3);
    });

    test('escaped but non-duplicate names still match the schema', () {
      final escaped = text().replaceFirst('"modelId"', r'"\u006dodelId"');
      expect(ModelPackageManifest.parse(utf8Bytes(escaped)).modelId, 'test-model');
    });

    test('nesting depth is bounded', () {
      final deep = '${'[' * 17}${']' * 17}';
      _expectRejected(utf8Bytes(deep), 'MANIFEST_TOO_DEEP');
      final allowed = '${'[' * 16}${']' * 16}';
      _expectRejected(utf8Bytes(allowed), 'MANIFEST_SHAPE');
    });

    test('number literals are bounded and 64-bit safe', () {
      _expectRejected(
        utf8Bytes(text().replaceFirst('"originalSize":2500', '"originalSize":9223372036854775808')),
        'MANIFEST_BOUNDS',
      );
      _expectRejected(
        utf8Bytes(text().replaceFirst('"originalSize":2500', '"originalSize":${'1' * 33}')),
        'MANIFEST_BOUNDS',
      );
      _expectRejected(
        utf8Bytes(text().replaceFirst('"originalSize":2500', '"originalSize":02500')),
        'MANIFEST_NOT_JSON',
      );
      _expectRejected(
        utf8Bytes(text().replaceFirst('"originalSize":2500', '"originalSize":2.5e3')),
        'MANIFEST_SHAPE',
      );
    });

    test('invalid JSON that jsonDecode would also reject', () {
      for (final bad in [
        '${text()} x',
        '${text()}${text()}',
        text().replaceFirst('"test-model"', '"test\u0001model"'),
        text().replaceFirst('"test-model"', r'"test\xmodel"'),
        text().replaceFirst('"test-model"', r'"test\u00zzmodel"'),
        text().replaceFirst('}', ',}'),
        "{'schemaVersion':1}",
        '\uFEFF${text()}',
      ]) {
        expect(
          () => ModelPackageManifest.parse(utf8Bytes(bad)),
          throwsA(
            isA<ModelPackageException>()
                .having((e) => e.code, 'code', 'MANIFEST_NOT_JSON'),
          ),
          reason: bad.length > 60 ? bad.substring(0, 60) : bad,
        );
      }
    });

    test('whitespace between tokens is accepted', () {
      final spaced = const JsonEncoder.withIndent('\t').convert(_synthetic());
      expect(ModelPackageManifest.parse(utf8Bytes('\r\n$spaced\n ')).chunkCount, 3);
    });
  });

  group('catalog identity binding', () {
    Map<String, Object?> catalogManifest() {
      final manifest = _synthetic();
      manifest['modelId'] = WorkerModelCatalog.profileId;
      manifest['modelFilename'] = WorkerModelCatalog.fileName;
      manifest['sha256'] = WorkerModelCatalog.knownGeneralArtifactSha256;
      return manifest;
    }

    void expectIdentityRejected(void Function(Map<String, Object?> m) mutate) {
      final manifest = catalogManifest();
      mutate(manifest);
      final parsed = ModelPackageManifest.parse(_bytes(manifest));
      expect(
        () => parsed.requireIdentity(ModelPackageIdentity.catalogGeneral),
        throwsA(
          isA<ModelPackageException>()
              .having((e) => e.kind, 'kind', ModelPackageFailureKind.security)
              .having((e) => e.code, 'code', 'IDENTITY_MISMATCH'),
        ),
      );
    }

    test('a structurally valid package for different weights is rejected', () {
      // The synthetic package is 2500 bytes, so only the size differs here.
      expectIdentityRejected((m) {});
      expectIdentityRejected((m) => m['modelId'] = 'gemma-4-e2b-it');
      expectIdentityRejected((m) => m['modelVariant'] = 'gpu');
      expectIdentityRejected((m) => m['modelFilename'] = WorkerModelCatalog.gpuFileName);
      expectIdentityRejected((m) => m['sha256'] = WorkerModelCatalog.knownGpuArtifactSha256);
    });

    test('a higher package version does not authorize different weights', () {
      final bytes = File(_referenceManifestPath).readAsBytesSync();
      final text = utf8.decode(bytes)
          .replaceFirst('"packageVersion": "1"', '"packageVersion": "2"')
          .replaceFirst(
            WorkerModelCatalog.knownGeneralArtifactSha256,
            WorkerModelCatalog.knownGpuArtifactSha256,
          );
      final parsed = ModelPackageManifest.parse(Uint8List.fromList(utf8.encode(text)));
      expect(parsed.packageVersion, 2);
      expect(
        () => parsed.requireIdentity(ModelPackageIdentity.catalogGeneral),
        throwsA(isA<ModelPackageException>()),
      );
    });
  });
}
