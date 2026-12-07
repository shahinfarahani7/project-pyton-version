import 'package:flutter/services.dart';

import '../models/model_package_manifest.dart';

class DecodedChunk {
  const DecodedChunk({required this.sha256, required this.bytesWritten});

  final String sha256;
  final int bytesWritten;
}

/// Native file work for package installs (`ModelPackagePlugin.kt`). Every
/// operation returns only after its result is on durable storage.
abstract interface class ModelPackageFileSystem {
  /// Decodes one zstd frame from [source] into [target] at [offset] and
  /// syncs [target]; rejects anything but exactly [expectedSize] bytes.
  Future<DecodedChunk> decodeChunk({
    required String jobId,
    required String source,
    required String target,
    required int offset,
    required int expectedSize,
    required int windowLogMax,
  });

  Future<String> sha256Range({
    required String jobId,
    required String path,
    required int offset,
    required int length,
  });

  Future<void> cancel(String jobId);

  /// Shrinks (never grows) [path] to [length] bytes, creating it if missing.
  Future<void> truncate(String path, int length);

  Future<void> writeFileDurably(String path, Uint8List bytes);

  /// Atomic same-filesystem rename that also syncs both parent directories.
  Future<void> renameDurably(String from, String to);

  Future<int> availableBytes(String directory);
}

class ChannelModelPackageFileSystem implements ModelPackageFileSystem {
  ChannelModelPackageFileSystem({MethodChannel? channel})
      : _channel = channel ?? const MethodChannel('io.edgemint/model_package');

  final MethodChannel _channel;

  static const _integrityCodes = {
    'CORRUPT_FRAME',
    'TRUNCATED_FRAME',
    'TRAILING_DATA',
    'OUTPUT_TOO_LARGE',
    'OUTPUT_SIZE',
    'NO_PROGRESS',
    'FILE_TOO_SHORT',
  };

  Future<T> _call<T>(String method, Map<String, Object?> arguments) async {
    try {
      return (await _channel.invokeMethod<T>(method, arguments)) as T;
    } on PlatformException catch (error) {
      final code = error.code;
      final kind = code == 'CANCELLED'
          ? ModelPackageFailureKind.cancelled
          : _integrityCodes.contains(code)
              ? ModelPackageFailureKind.integrity
              : ModelPackageFailureKind.storage;
      throw ModelPackageException(kind, 'NATIVE_$code', error.message ?? code);
    } on MissingPluginException {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'NATIVE_UNAVAILABLE',
        'Model package native support is not available on this platform',
      );
    }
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
    final result = await _call<Map<Object?, Object?>>('decodeChunk', {
      'jobId': jobId,
      'source': source,
      'target': target,
      'offset': offset,
      'expectedSize': expectedSize,
      'windowLogMax': windowLogMax,
    });
    return DecodedChunk(
      sha256: result['sha256']! as String,
      bytesWritten: (result['bytesWritten']! as num).toInt(),
    );
  }

  @override
  Future<String> sha256Range({
    required String jobId,
    required String path,
    required int offset,
    required int length,
  }) =>
      _call<String>('sha256Range', {
        'jobId': jobId,
        'path': path,
        'offset': offset,
        'length': length,
      });

  @override
  Future<void> cancel(String jobId) => _call<void>('cancel', {'jobId': jobId});

  @override
  Future<void> truncate(String path, int length) =>
      _call<void>('truncate', {'path': path, 'length': length});

  @override
  Future<void> writeFileDurably(String path, Uint8List bytes) =>
      _call<void>('writeFileDurably', {'path': path, 'bytes': bytes});

  @override
  Future<void> renameDurably(String from, String to) =>
      _call<void>('renameDurably', {'from': from, 'to': to});

  @override
  Future<int> availableBytes(String directory) async =>
      (await _call<num>('availableBytes', {'path': directory})).toInt();
}
