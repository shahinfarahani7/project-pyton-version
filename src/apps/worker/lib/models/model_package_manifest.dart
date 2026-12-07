import 'dart:convert';
import 'dart:typed_data';

import 'worker_model_catalog.dart';

/// Why a model package step failed. Callers must not treat these as
/// interchangeable: only [transport] is retryable, and a [security] failure
/// must never fall back to another download source.
enum ModelPackageFailureKind {
  configuration,
  transport,
  cancelled,
  security,
  integrity,
  storage,
  activation,
}

class ModelPackageException implements Exception {
  const ModelPackageException(this.kind, this.code, this.message);

  final ModelPackageFailureKind kind;
  final String code;
  final String message;

  @override
  String toString() => 'ModelPackageException(${kind.name}, $code): $message';
}

/// Resource limits applied to a package manifest before anything is
/// downloaded. These bound parsing and arithmetic; they are not the values of
/// any particular package.
class ModelPackagePolicy {
  const ModelPackagePolicy({
    this.maxManifestBytes = 512 * 1024,
    this.maxChunkCount = 1024,
    this.maxWindowLog = 24,
    this.maxChunkBytes = 256 * 1024 * 1024,
    this.maxOriginalBytes = 16 * 1024 * 1024 * 1024,
  });

  final int maxManifestBytes;
  final int maxChunkCount;
  final int maxWindowLog;
  final int maxChunkBytes;
  final int maxOriginalBytes;

  int get maxWindowBytes => 1 << maxWindowLog;

  static const standard = ModelPackagePolicy();
}

/// The model a package must reconstruct, taken from [WorkerModelCatalog].
class ModelPackageIdentity {
  const ModelPackageIdentity({
    required this.modelId,
    required this.variant,
    required this.fileName,
    required this.sizeBytes,
    required this.sha256,
  });

  final String modelId;
  final String variant;
  final String fileName;
  final int sizeBytes;
  final String sha256;

  static const fullVariant = 'full';

  /// The general (CPU) LiteRT-LM runtime file, published as variant `full`.
  static const catalogGeneral = ModelPackageIdentity(
    modelId: WorkerModelCatalog.profileId,
    variant: fullVariant,
    fileName: WorkerModelCatalog.fileName,
    sizeBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
    sha256: WorkerModelCatalog.knownGeneralArtifactSha256,
  );
}

class ModelPackageCompression {
  const ModelPackageCompression({
    required this.algorithm,
    required this.level,
    required this.windowLog,
    required this.maxWindowBytes,
  });

  final String algorithm;

  /// Informational: decoding does not depend on the compression level.
  final int level;
  final int windowLog;
  final int maxWindowBytes;
}

class ModelPackageChunk {
  const ModelPackageChunk({
    required this.index,
    required this.file,
    required this.offset,
    required this.compressedSize,
    required this.uncompressedSize,
    required this.compressedSha256,
    required this.uncompressedSha256,
  });

  final int index;
  final String file;
  final int offset;
  final int compressedSize;
  final int uncompressedSize;
  final String compressedSha256;
  final String uncompressedSha256;

  int get end => offset + uncompressedSize;
}

/// Schema 1 chunked ZSTD model package manifest.
///
/// [parse] must only be given bytes whose detached signature has already been
/// verified; it never reserializes them.
class ModelPackageManifest {
  const ModelPackageManifest._({
    required this.schemaVersion,
    required this.modelId,
    required this.packageVersion,
    required this.modelVariant,
    required this.modelFilename,
    required this.compression,
    required this.originalSize,
    required this.downloadSize,
    required this.chunkSize,
    required this.sha256,
    required this.chunks,
  });

  static const supportedSchemaVersion = 1;
  static const supportedAlgorithm = 'zstd';

  final int schemaVersion;
  final String modelId;
  final int packageVersion;
  final String modelVariant;
  final String modelFilename;
  final ModelPackageCompression compression;
  final int originalSize;
  final int downloadSize;
  final int chunkSize;
  final String sha256;
  final List<ModelPackageChunk> chunks;

  int get chunkCount => chunks.length;

  int get largestCompressedChunk => chunks.fold(
        0,
        (largest, chunk) =>
            chunk.compressedSize > largest ? chunk.compressedSize : largest,
      );

  static const _topLevelKeys = {
    'schemaVersion',
    'modelId',
    'packageVersion',
    'modelVariant',
    'modelFilename',
    'compression',
    'originalSize',
    'downloadSize',
    'chunkSize',
    'chunkCount',
    'sha256',
    'chunks',
  };
  static const _compressionKeys = {
    'algorithm',
    'level',
    'windowLog',
    'maxWindowBytes',
  };
  static const _chunkKeys = {
    'index',
    'file',
    'offset',
    'compressedSize',
    'uncompressedSize',
    'compressedSha256',
    'uncompressedSha256',
  };

  static final _sha256Pattern = RegExp(r'^[0-9a-f]{64}$');
  static final _idPattern = RegExp(r'^[a-z0-9][a-z0-9._-]{0,63}$');
  static final _fileNamePattern = RegExp(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$');
  static final _versionPattern = RegExp(r'^[1-9][0-9]{0,8}$');

  static String chunkFileName(int index) =>
      'chunk-${index.toString().padLeft(3, '0')}.zst';

  static ModelPackageManifest parse(
    Uint8List bytes, {
    ModelPackagePolicy policy = ModelPackagePolicy.standard,
  }) {
    if (bytes.isEmpty || bytes.length > policy.maxManifestBytes) {
      _reject('MANIFEST_SIZE', 'Manifest is empty or larger than '
          '${policy.maxManifestBytes} bytes');
    }
    // utf8.decode would silently drop a byte order mark.
    if (bytes.length >= 3 &&
        bytes[0] == 0xef &&
        bytes[1] == 0xbb &&
        bytes[2] == 0xbf) {
      _reject('MANIFEST_NOT_JSON', 'Manifest starts with a byte order mark');
    }
    final String text;
    try {
      text = utf8.decode(bytes);
    } on FormatException {
      _reject('MANIFEST_NOT_JSON', 'Manifest is not valid UTF-8');
    }
    final decoded = _StrictJson.decode(text);
    final root = _object(decoded, 'manifest', _topLevelKeys);

    final schemaVersion = _int(root, 'schemaVersion');
    if (schemaVersion != supportedSchemaVersion) {
      _reject('UNSUPPORTED_SCHEMA', 'Unsupported schemaVersion $schemaVersion');
    }
    final modelId = _string(root, 'modelId', _idPattern);
    final modelVariant = _string(root, 'modelVariant', _idPattern);
    final modelFilename = _string(root, 'modelFilename', _fileNamePattern);
    if (modelFilename.contains('..')) {
      _reject('UNSAFE_FILE_NAME', 'modelFilename is not a plain file name');
    }
    final packageVersionText = _string(root, 'packageVersion', _versionPattern);
    final packageVersion = int.parse(packageVersionText);
    final sha256 = _string(root, 'sha256', _sha256Pattern);

    final compression = _compression(root['compression'], policy);

    final originalSize =
        _size(root, 'originalSize', min: 1, max: policy.maxOriginalBytes);
    final chunkSize =
        _size(root, 'chunkSize', min: 1, max: policy.maxChunkBytes);
    final declaredChunkCount =
        _size(root, 'chunkCount', min: 1, max: policy.maxChunkCount);
    final expectedChunkCount = (originalSize + chunkSize - 1) ~/ chunkSize;
    if (declaredChunkCount != expectedChunkCount) {
      _reject('CHUNK_COUNT', 'chunkCount $declaredChunkCount does not cover '
          'originalSize with chunkSize ($expectedChunkCount expected)');
    }
    final downloadSize = _size(
      root,
      'downloadSize',
      min: 1,
      max: policy.maxOriginalBytes + (policy.maxOriginalBytes >> 6),
    );

    final rawChunks = root['chunks'];
    if (rawChunks is! List || rawChunks.length != declaredChunkCount) {
      _reject('CHUNK_COUNT', 'chunks must be a list of chunkCount entries');
    }
    final chunks = <ModelPackageChunk>[];
    var offset = 0;
    var compressedTotal = 0;
    for (var i = 0; i < rawChunks.length; i++) {
      final chunk = _chunk(rawChunks[i], i, policy);
      if (chunk.index != i) {
        _reject('CHUNK_SEQUENCE', 'Chunk at position $i has index ${chunk.index}');
      }
      if (chunk.file != chunkFileName(i)) {
        _reject('UNSAFE_FILE_NAME', 'Chunk $i file must be ${chunkFileName(i)}');
      }
      if (chunk.offset != offset) {
        _reject('CHUNK_OFFSET', 'Chunk $i offset ${chunk.offset} does not '
            'continue at $offset');
      }
      final isLast = i == rawChunks.length - 1;
      if (isLast
          ? chunk.uncompressedSize > chunkSize
          : chunk.uncompressedSize != chunkSize) {
        _reject('CHUNK_SIZE', 'Chunk $i uncompressedSize does not match chunkSize');
      }
      offset += chunk.uncompressedSize;
      compressedTotal += chunk.compressedSize;
      chunks.add(chunk);
    }
    if (offset != originalSize) {
      _reject('ORIGINAL_SIZE', 'Chunks reconstruct $offset bytes, not '
          '$originalSize');
    }
    if (compressedTotal != downloadSize) {
      _reject('DOWNLOAD_SIZE', 'Chunks total $compressedTotal compressed '
          'bytes, not $downloadSize');
    }

    return ModelPackageManifest._(
      schemaVersion: schemaVersion,
      modelId: modelId,
      packageVersion: packageVersion,
      modelVariant: modelVariant,
      modelFilename: modelFilename,
      compression: compression,
      originalSize: originalSize,
      downloadSize: downloadSize,
      chunkSize: chunkSize,
      sha256: sha256,
      chunks: List.unmodifiable(chunks),
    );
  }

  /// Throws unless this package reconstructs exactly [expected].
  void requireIdentity(ModelPackageIdentity expected) {
    void check(String field, Object actual, Object wanted) {
      if (actual != wanted) {
        throw ModelPackageException(
          ModelPackageFailureKind.security,
          'IDENTITY_MISMATCH',
          'Package $field "$actual" does not match the catalog "$wanted"',
        );
      }
    }

    check('modelId', modelId, expected.modelId);
    check('modelVariant', modelVariant, expected.variant);
    check('modelFilename', modelFilename, expected.fileName);
    check('originalSize', originalSize, expected.sizeBytes);
    check('sha256', sha256, expected.sha256);
  }

  static ModelPackageCompression _compression(
    Object? raw,
    ModelPackagePolicy policy,
  ) {
    final map = _object(raw, 'compression', _compressionKeys);
    final algorithm = _string(map, 'algorithm', _idPattern);
    if (algorithm != supportedAlgorithm) {
      _reject('UNSUPPORTED_COMPRESSION', 'Unsupported algorithm $algorithm');
    }
    final level = _int(map, 'level');
    if (level < -(1 << 17) || level > 22) {
      _reject('UNSUPPORTED_COMPRESSION', 'Compression level $level is invalid');
    }
    final windowLog = _int(map, 'windowLog');
    if (windowLog < 10 || windowLog > policy.maxWindowLog) {
      _reject('UNSUPPORTED_WINDOW', 'windowLog $windowLog exceeds the '
          'decoder limit ${policy.maxWindowLog}');
    }
    final maxWindowBytes = _int(map, 'maxWindowBytes');
    if (maxWindowBytes != 1 << windowLog ||
        maxWindowBytes > policy.maxWindowBytes) {
      _reject('UNSUPPORTED_WINDOW', 'maxWindowBytes $maxWindowBytes does not '
          'match windowLog $windowLog');
    }
    return ModelPackageCompression(
      algorithm: algorithm,
      level: level,
      windowLog: windowLog,
      maxWindowBytes: maxWindowBytes,
    );
  }

  static ModelPackageChunk _chunk(
    Object? raw,
    int position,
    ModelPackagePolicy policy,
  ) {
    final map = _object(raw, 'chunks[$position]', _chunkKeys);
    final uncompressedSize =
        _size(map, 'uncompressedSize', min: 1, max: policy.maxChunkBytes);
    // Generous bound over ZSTD_COMPRESSBOUND; rejects absurd download sizes.
    final compressedLimit = uncompressedSize + (uncompressedSize >> 7) + 1024;
    return ModelPackageChunk(
      index: _size(map, 'index', min: 0, max: policy.maxChunkCount),
      file: _string(map, 'file', _fileNamePattern),
      offset: _size(map, 'offset', min: 0, max: policy.maxOriginalBytes),
      compressedSize:
          _size(map, 'compressedSize', min: 1, max: compressedLimit),
      uncompressedSize: uncompressedSize,
      compressedSha256: _string(map, 'compressedSha256', _sha256Pattern),
      uncompressedSha256: _string(map, 'uncompressedSha256', _sha256Pattern),
    );
  }

  static Map<String, Object?> _object(
    Object? raw,
    String name,
    Set<String> keys,
  ) {
    if (raw is! Map<String, Object?>) {
      _reject('MANIFEST_SHAPE', '$name must be a JSON object');
    }
    final unknown = raw.keys.where((key) => !keys.contains(key)).toList();
    final missing = keys.where((key) => !raw.containsKey(key)).toList();
    if (unknown.isNotEmpty || missing.isNotEmpty) {
      _reject('MANIFEST_SHAPE', '$name has unknown fields $unknown or '
          'missing fields $missing');
    }
    return raw;
  }

  static int _int(Map<String, Object?> map, String key) {
    final value = map[key];
    if (value is! int) {
      _reject('MANIFEST_SHAPE', '$key must be an integer');
    }
    return value;
  }

  static int _size(
    Map<String, Object?> map,
    String key, {
    required int min,
    required int max,
  }) {
    final value = _int(map, key);
    if (value < min || value > max) {
      _reject('MANIFEST_BOUNDS', '$key $value is outside [$min, $max]');
    }
    return value;
  }

  static String _string(Map<String, Object?> map, String key, RegExp pattern) {
    final value = map[key];
    if (value is! String || !pattern.hasMatch(value)) {
      _reject('MANIFEST_SHAPE', '$key is missing or malformed');
    }
    return value;
  }

  static Never _reject(String code, String message) {
    throw ModelPackageException(ModelPackageFailureKind.security, code, message);
  }
}

/// RFC 8259 parser that rejects what `jsonDecode` silently accepts or
/// collapses: duplicate member names (compared after escape decoding),
/// excessive nesting and integers outside 64 bits.
class _StrictJson {
  _StrictJson._(this._s);

  static const maxDepth = 16;
  static const maxNumberLength = 32;

  final String _s;
  var _i = 0;

  static Object? decode(String text) {
    final parser = _StrictJson._(text);
    parser._ws();
    final value = parser._value(0);
    parser._ws();
    if (parser._i != text.length) {
      parser._fail('MANIFEST_NOT_JSON', 'Unexpected data after the JSON value');
    }
    return value;
  }

  Never _fail(String code, String message) {
    throw ModelPackageException(
      ModelPackageFailureKind.security,
      code,
      '$message at offset $_i',
    );
  }

  void _ws() {
    while (_i < _s.length) {
      final c = _s.codeUnitAt(_i);
      if (c != 0x20 && c != 0x09 && c != 0x0a && c != 0x0d) return;
      _i++;
    }
  }

  void _expect(String literal) {
    if (!_s.startsWith(literal, _i)) {
      _fail('MANIFEST_NOT_JSON', 'Invalid JSON token');
    }
    _i += literal.length;
  }

  Object? _value(int depth) {
    if (_i >= _s.length) _fail('MANIFEST_NOT_JSON', 'Unexpected end of JSON');
    switch (_s.codeUnitAt(_i)) {
      case 0x7b:
        return _object(depth + 1);
      case 0x5b:
        return _array(depth + 1);
      case 0x22:
        return _string();
      case 0x74:
        _expect('true');
        return true;
      case 0x66:
        _expect('false');
        return false;
      case 0x6e:
        _expect('null');
        return null;
      default:
        return _number();
    }
  }

  Map<String, Object?> _object(int depth) {
    if (depth > maxDepth) _fail('MANIFEST_TOO_DEEP', 'JSON nesting too deep');
    _i++;
    final result = <String, Object?>{};
    _ws();
    if (_i < _s.length && _s.codeUnitAt(_i) == 0x7d) {
      _i++;
      return result;
    }
    while (true) {
      _ws();
      if (_i >= _s.length || _s.codeUnitAt(_i) != 0x22) {
        _fail('MANIFEST_NOT_JSON', 'Expected a member name');
      }
      final key = _string();
      if (result.containsKey(key)) {
        _fail('MANIFEST_DUPLICATE_KEY', 'Duplicate member name "$key"');
      }
      _ws();
      _expect(':');
      _ws();
      result[key] = _value(depth);
      _ws();
      if (_i < _s.length && _s.codeUnitAt(_i) == 0x2c) {
        _i++;
        continue;
      }
      _expect('}');
      return result;
    }
  }

  List<Object?> _array(int depth) {
    if (depth > maxDepth) _fail('MANIFEST_TOO_DEEP', 'JSON nesting too deep');
    _i++;
    final result = <Object?>[];
    _ws();
    if (_i < _s.length && _s.codeUnitAt(_i) == 0x5d) {
      _i++;
      return result;
    }
    while (true) {
      _ws();
      result.add(_value(depth));
      _ws();
      if (_i < _s.length && _s.codeUnitAt(_i) == 0x2c) {
        _i++;
        continue;
      }
      _expect(']');
      return result;
    }
  }

  String _string() {
    _i++;
    final out = StringBuffer();
    while (true) {
      if (_i >= _s.length) _fail('MANIFEST_NOT_JSON', 'Unterminated string');
      final c = _s.codeUnitAt(_i++);
      if (c == 0x22) return out.toString();
      if (c < 0x20) _fail('MANIFEST_NOT_JSON', 'Control character in string');
      if (c != 0x5c) {
        out.writeCharCode(c);
        continue;
      }
      if (_i >= _s.length) _fail('MANIFEST_NOT_JSON', 'Unterminated escape');
      final e = _s.codeUnitAt(_i++);
      switch (e) {
        case 0x22:
        case 0x5c:
        case 0x2f:
          out.writeCharCode(e);
        case 0x62:
          out.writeCharCode(0x08);
        case 0x66:
          out.writeCharCode(0x0c);
        case 0x6e:
          out.writeCharCode(0x0a);
        case 0x72:
          out.writeCharCode(0x0d);
        case 0x74:
          out.writeCharCode(0x09);
        case 0x75:
          if (_i + 4 > _s.length) _fail('MANIFEST_NOT_JSON', 'Short \\u escape');
          var unit = 0;
          for (var k = 0; k < 4; k++) {
            final digit = _hexValue(_s.codeUnitAt(_i++));
            if (digit < 0) _fail('MANIFEST_NOT_JSON', 'Invalid \\u escape');
            unit = unit * 16 + digit;
          }
          out.writeCharCode(unit);
        default:
          _fail('MANIFEST_NOT_JSON', 'Invalid escape');
      }
    }
  }

  static int _hexValue(int c) {
    if (c >= 0x30 && c <= 0x39) return c - 0x30;
    if (c >= 0x61 && c <= 0x66) return c - 0x61 + 10;
    if (c >= 0x41 && c <= 0x46) return c - 0x41 + 10;
    return -1;
  }

  bool _isDigit(int at) =>
      at < _s.length && _s.codeUnitAt(at) >= 0x30 && _s.codeUnitAt(at) <= 0x39;

  int _digits(int at) {
    while (_isDigit(at)) {
      at++;
    }
    return at;
  }

  num _number() {
    final start = _i;
    var at = _i;
    if (at < _s.length && _s.codeUnitAt(at) == 0x2d) at++;
    if (!_isDigit(at)) _fail('MANIFEST_NOT_JSON', 'Invalid JSON value');
    if (_s.codeUnitAt(at) == 0x30) {
      at++;
      if (_isDigit(at)) _fail('MANIFEST_NOT_JSON', 'Leading zero in number');
    } else {
      at = _digits(at);
    }
    var integral = true;
    if (at < _s.length && _s.codeUnitAt(at) == 0x2e) {
      integral = false;
      if (!_isDigit(at + 1)) _fail('MANIFEST_NOT_JSON', 'Invalid fraction');
      at = _digits(at + 1);
    }
    if (at < _s.length && (_s.codeUnitAt(at) | 0x20) == 0x65) {
      integral = false;
      at++;
      if (at < _s.length &&
          (_s.codeUnitAt(at) == 0x2b || _s.codeUnitAt(at) == 0x2d)) {
        at++;
      }
      if (!_isDigit(at)) _fail('MANIFEST_NOT_JSON', 'Invalid exponent');
      at = _digits(at);
    }
    if (at - start > maxNumberLength) {
      _fail('MANIFEST_BOUNDS', 'Number literal too long');
    }
    _i = at;
    final token = _s.substring(start, at);
    if (integral) {
      final value = int.tryParse(token);
      if (value == null) _fail('MANIFEST_BOUNDS', 'Integer outside 64 bits');
      return value;
    }
    return double.parse(token);
  }
}
