import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:convert/convert.dart';
import 'package:crypto/crypto.dart';

import '../models/model_package_manifest.dart';
import 'runtime_exceptions.dart';
import 'worker_model_events.dart';
import 'worker_pipeline_log.dart';

/// How a [ResumableModelDownload] treats the server and failed bytes.
///
/// [legacy] is the single-file model download and must keep its behaviour.
/// [packageChunk] is used for the chunks of a signed model package.
class ResumableTransferPolicy {
  const ResumableTransferPolicy({
    this.requireHttps = false,
    this.followRedirects = true,
    this.restartIgnoredRange = false,
    this.useStrongETag = false,
    this.exponentialBackoff = false,
    this.maxRetryDelay = const Duration(seconds: 60),
    this.incrementalHash = false,
    this.deleteInvalid = false,
    this.lifecycleEvents = true,
    this.typedFailures = false,
  });

  final bool requireHttps;
  final bool followRedirects;

  /// A 200 answer to a Range request restarts the file from byte 0 instead
  /// of failing.
  final bool restartIgnoredRange;

  /// Resume with `If-Range` on a strong ETag and restart when it changes.
  final bool useStrongETag;
  final bool exponentialBackoff;
  final Duration maxRetryDelay;

  /// Hash while writing (re-hashing only a resumed prefix) instead of reading
  /// the finished file again.
  final bool incrementalHash;

  /// Delete bytes that fail verification instead of keeping a quarantined
  /// copy.
  final bool deleteInvalid;

  /// Emit the whole-model download events (started, completed, failed).
  final bool lifecycleEvents;

  /// Throw [ModelPackageException] for rejected responses and failed
  /// integrity instead of [StateError].
  final bool typedFailures;

  static const legacy = ResumableTransferPolicy();

  static const packageChunk = ResumableTransferPolicy(
    requireHttps: true,
    followRedirects: false,
    restartIgnoredRange: true,
    useStrongETag: true,
    exponentialBackoff: true,
    incrementalHash: true,
    deleteInvalid: true,
    lifecycleEvents: false,
    typedFailures: true,
  );

  ResumableTransferPolicy copyWith({bool? requireHttps}) =>
      ResumableTransferPolicy(
        requireHttps: requireHttps ?? this.requireHttps,
        followRedirects: followRedirects,
        restartIgnoredRange: restartIgnoredRange,
        useStrongETag: useStrongETag,
        exponentialBackoff: exponentialBackoff,
        maxRetryDelay: maxRetryDelay,
        incrementalHash: incrementalHash,
        deleteInvalid: deleteInvalid,
        lifecycleEvents: lifecycleEvents,
        typedFailures: typedFailures,
      );
}

/// App-owned transfer state, independent of URL, signed redirects and plugin
/// task lifetimes. Only a fully hashed artifact is handed to the installer.
class ResumableModelDownload {
  ResumableModelDownload({
    required this.directory,
    required this.fileName,
    required this.expectedBytes,
    required this.expectedSha256,
    this.completedFile,
    this.maxAttempts = 5,
    this.idleTimeout = const Duration(seconds: 60),
    this.retryDelay = const Duration(seconds: 3),
    this.policy = ResumableTransferPolicy.legacy,
  });

  final Directory directory;
  final String fileName;
  final int expectedBytes;
  final String expectedSha256;
  final File? completedFile;
  final int maxAttempts;
  final Duration idleTimeout;
  final Duration retryDelay;
  final ResumableTransferPolicy policy;
  static final Set<String> _active = {};

  Future<File> download({
    required Uri url,
    required void Function(int percent) onProgress,
    void Function(String message)? log,
    bool Function()? shouldAbort,
    void Function(int bytesDone)? onBytes,
  }) async {
    void checkAbort() {
      if (shouldAbort?.call() ?? false) {
        throw const ModelDownloadPausedException();
      }
    }

    if (expectedBytes <= 0 ||
        !RegExp(r'^[a-f0-9]{64}$').hasMatch(expectedSha256) ||
        maxAttempts < 1 ||
        File(fileName).uri.pathSegments.last != fileName) {
      throw ArgumentError(
        'A pinned artifact identity and file name are required',
      );
    }
    if (policy.requireHttps && url.scheme != 'https') {
      _reject(
        'PACKAGE_URL_INVALID',
        'Model package downloads require https',
        kind: ModelPackageFailureKind.configuration,
      );
    }
    final artifactDir = Directory('${directory.path}/$expectedSha256');
    final key = artifactDir.absolute.path;
    if (!_active.add(key)) {
      throw StateError('Model transfer is already in progress');
    }
    final started = Stopwatch()..start();
    final milestones = ModelDownloadProgressMilestones(bytesTotal: expectedBytes);
    void reportProgress(int percent) {
      if (policy.lifecycleEvents) milestones.observe(percent);
      onProgress(percent);
    }

    var bytesDone = 0;
    final hash = policy.incrementalHash ? _IncrementalSha256() : null;
    try {
      await artifactDir.create(recursive: true);
      final ready = completedFile ?? File('${artifactDir.path}/$fileName');
      final partial = File('${artifactDir.path}/$fileName.part');
      final etagFile = File('${partial.path}.etag');
      // An interrupted activation can reuse the completed transfer too.
      if (await ready.exists()) {
        await _verify(ready);
        onBytes?.call(expectedBytes);
        onProgress(100);
        return ready;
      }
      var failures = 0;
      var announced = false;
      while (true) {
        checkAbort();
        final offset = await partial.exists() ? await partial.length() : 0;
        bytesDone = offset;
        if (!announced) {
          announced = true;
          if (policy.lifecycleEvents) _recordStart(offset);
        }
        reportProgress(_percent(offset));
        onBytes?.call(offset);
        if (offset > expectedBytes) {
          throw StateError('Partial model is larger than the pinned artifact');
        }
        if (offset == expectedBytes) break;
        log?.call('Model transfer: continuing at $offset/$expectedBytes bytes');
        try {
          if (hash != null && hash.bytes != offset) {
            await hash.resetTo(partial, offset);
          }
          await _transfer(
            url,
            partial,
            offset,
            reportProgress,
            shouldAbort: shouldAbort,
            onBytes: onBytes,
            hash: hash,
            etagFile: etagFile,
          );
        } on Object catch (error) {
          if (error is ModelDownloadPausedException ||
              (shouldAbort?.call() ?? false)) {
            throw const ModelDownloadPausedException();
          }
          final retryable =
              error is SocketException ||
              error is HttpException ||
              error is TimeoutException;
          failures++;
          if (!retryable || failures >= maxAttempts) rethrow;
          log?.call(
            'Model connection interrupted; saved bytes retained. '
            'Retry $failures/${maxAttempts - 1}',
          );
          WorkerPipelineLog.warn(
            WorkerPipelineLog.model,
            ModelEventCodes.downloadRetry,
            'Model connection interrupted; retrying with saved bytes',
            error: error,
            attributes: {
              if (!policy.lifecycleEvents) 'artifactName': fileName,
              'attempt': failures,
              'bytesDone': await partial.exists() ? await partial.length() : 0,
              'bytesTotal': expectedBytes,
            },
          );
          await _sleepUnlessAborted(_retryDelay(failures), shouldAbort);
        }
      }
      if (!await partial.exists() || await partial.length() != expectedBytes) {
        throw const HttpException(
          'Model transfer incomplete; retry to continue',
        );
      }
      if (hash != null && hash.bytes == expectedBytes) {
        await _checkDigest(partial, hash.close(), Stopwatch()..start());
      } else {
        await _verify(partial);
      }
      await ready.parent.create(recursive: true);
      final result = await partial.rename(ready.path);
      if (await etagFile.exists()) await etagFile.delete();
      onProgress(100);
      if (policy.lifecycleEvents) {
        WorkerPipelineLog.success(
          WorkerPipelineLog.model,
          ModelEventCodes.downloadCompleted,
          'Model download completed',
          duration: started.elapsed,
          attributes: {'artifactName': fileName, 'bytesTotal': expectedBytes},
        );
      }
      return result;
    } on Object catch (error, stackTrace) {
      if (error is! _VerifyFailure && policy.lifecycleEvents) {
        WorkerModelEvents.recordFailure(
          'Model download failed',
          error,
          stackTrace: stackTrace,
          duration: started.elapsed,
          attributes: {
            'artifactName': fileName,
            'bytesDone': bytesDone,
            'bytesTotal': expectedBytes,
          },
        );
      }
      if (error is _VerifyFailure) {
        WorkerModelEvents.markRecorded(error.cause);
        Error.throwWithStackTrace(error.cause, stackTrace);
      }
      rethrow;
    } finally {
      hash?.discard();
      _active.remove(key);
    }
  }

  Duration _retryDelay(int failures) {
    if (!policy.exponentialBackoff) return retryDelay * failures;
    final delay = retryDelay * (1 << (failures - 1).clamp(0, 16));
    return delay > policy.maxRetryDelay ? policy.maxRetryDelay : delay;
  }

  Never _reject(
    String code,
    String legacyMessage, {
    ModelPackageFailureKind kind = ModelPackageFailureKind.security,
  }) {
    if (policy.typedFailures) {
      throw ModelPackageException(kind, code, legacyMessage);
    }
    throw StateError(legacyMessage);
  }

  void _recordStart(int offset) {
    final resumed = offset > 0;
    WorkerPipelineLog.event(
      WorkerPipelineLog.model,
      resumed ? ModelEventCodes.downloadResumed : ModelEventCodes.downloadStarted,
      resumed ? 'Model download resumed from saved bytes' : 'Model download started',
      attributes: {
        'artifactName': fileName,
        'bytesTotal': expectedBytes,
        if (resumed) 'resumeOffset': offset,
        if (resumed) 'percent': _percent(offset),
      },
    );
  }

  int _percent(int bytes) => ((bytes * 100) ~/ expectedBytes).clamp(0, 99);

  Future<void> _sleepUnlessAborted(
    Duration duration,
    bool Function()? shouldAbort,
  ) async {
    if (duration <= Duration.zero) {
      await Future<void>.delayed(Duration.zero);
      if (shouldAbort?.call() ?? false) {
        throw const ModelDownloadPausedException();
      }
      return;
    }
    const step = Duration(milliseconds: 100);
    var elapsed = Duration.zero;
    while (elapsed < duration) {
      if (shouldAbort?.call() ?? false) {
        throw const ModelDownloadPausedException();
      }
      final remaining = duration - elapsed;
      final slice = remaining < step ? remaining : step;
      await Future<void>.delayed(slice);
      elapsed += slice;
    }
  }

  static String? _strongETag(HttpClientResponse response) {
    final etag = response.headers.value(HttpHeaders.etagHeader);
    if (etag == null || etag.startsWith('W/') || !etag.startsWith('"')) {
      return null;
    }
    return etag;
  }

  Future<void> _transfer(
    Uri url,
    File partial,
    int offset,
    void Function(int) onProgress, {
    bool Function()? shouldAbort,
    void Function(int bytesDone)? onBytes,
    _IncrementalSha256? hash,
    required File etagFile,
  }) async {
    final client = HttpClient()..autoUncompress = false;
    var clientClosed = false;
    void closeClient() {
      if (clientClosed) return;
      clientClosed = true;
      client.close(force: true);
    }

    StreamIterator<List<int>>? body;
    Timer? abortWatch;
    if (shouldAbort != null) {
      abortWatch = Timer.periodic(const Duration(milliseconds: 100), (_) {
        if (clientClosed || !shouldAbort()) return;
        closeClient();
        final active = body;
        if (active != null) {
          unawaited(
            active.cancel().then<void>(
              (_) {},
              onError: (Object _, StackTrace _) {},
            ),
          );
        }
      });
    }
    RandomAccessFile? output;
    try {
      if (shouldAbort?.call() ?? false) {
        throw const ModelDownloadPausedException();
      }
      final savedETag = policy.useStrongETag && offset > 0 && await etagFile.exists()
          ? (await etagFile.readAsString()).trim()
          : null;
      client.connectionTimeout = idleTimeout;
      final request = await client.getUrl(url).timeout(idleTimeout);
      request.followRedirects = policy.followRedirects;
      request.headers.set(HttpHeaders.acceptEncodingHeader, 'identity');
      if (offset > 0) {
        request.headers.set(HttpHeaders.rangeHeader, 'bytes=$offset-');
        if (savedETag != null && savedETag.isNotEmpty) {
          request.headers.set(HttpHeaders.ifRangeHeader, savedETag);
        }
      }
      final response = await request.close().timeout(idleTimeout);
      final status = response.statusCode;
      if (status == 408 || status == 429 || status >= 500) {
        throw HttpException(
          'Model server temporarily unavailable: HTTP $status',
        );
      }
      if (!policy.followRedirects && status >= 300 && status < 400) {
        _reject('PACKAGE_REDIRECT_REFUSED', 'Model package server redirected');
      }
      if (policy.restartIgnoredRange && offset > 0 && status == 416) {
        // The server's copy is shorter than the saved bytes: start over.
        await partial.delete();
        if (await etagFile.exists()) await etagFile.delete();
        throw const HttpException('Saved bytes do not match the server; restarting');
      }
      var start = offset;
      if (offset > 0 && status == 200) {
        if (!policy.restartIgnoredRange) {
          throw StateError(
            'Server did not accept resume. Saved model bytes kept; '
            'use a download server that supports byte ranges.',
          );
        }
        start = 0;
      }
      if (status != 200 && status != 206) {
        _reject(
          'PACKAGE_HTTP_STATUS',
          'Model download rejected: HTTP $status; saved bytes kept',
        );
      }
      final encoding = response.headers.value(
        HttpHeaders.contentEncodingHeader,
      );
      if (encoding != null && encoding != 'identity') {
        _reject(
          'PACKAGE_CONTENT_ENCODING',
          'Encoded model response cannot be safely resumed',
        );
      }
      var end = expectedBytes - 1;
      if (status == 206) {
        if (offset == 0 && policy.restartIgnoredRange) {
          _reject('PACKAGE_CONTENT_RANGE', 'Unexpected partial model response');
        }
        final range = RegExp(r'^bytes (\d+)-(\d+)/(\d+)$').firstMatch(
          response.headers.value(HttpHeaders.contentRangeHeader) ?? '',
        );
        if (range == null ||
            int.parse(range[1]!) != offset ||
            int.parse(range[3]!) != expectedBytes) {
          _reject(
            'PACKAGE_CONTENT_RANGE',
            'Invalid model Content-Range; saved bytes kept',
          );
        }
        end = int.parse(range[2]!);
        if (end < offset || end >= expectedBytes) {
          _reject(
            'PACKAGE_CONTENT_RANGE',
            'Invalid model range end; saved bytes kept',
          );
        }
        final etag = _strongETag(response);
        if (savedETag != null && etag != null && etag != savedETag) {
          await partial.delete();
          await etagFile.delete();
          throw const HttpException('Model file changed on the server; restarting');
        }
      }
      final bodyLength = end - start + 1;
      if (response.contentLength >= 0 && response.contentLength != bodyLength) {
        _reject(
          'PACKAGE_CONTENT_LENGTH',
          'Model response size differs from pinned artifact',
        );
      }
      if (start == 0 && offset > 0) {
        hash?.reset();
        output = await partial.open(mode: FileMode.write);
      } else {
        output = await partial.open(mode: FileMode.append);
      }
      if (policy.useStrongETag && start == 0) {
        final etag = _strongETag(response);
        if (etag != null) {
          await etagFile.writeAsString(etag, flush: true);
        } else if (await etagFile.exists()) {
          await etagFile.delete();
        }
      }
      var received = start;
      var lastPercent = _percent(start);
      final iterator = StreamIterator<List<int>>(response.timeout(idleTimeout));
      body = iterator;
      while (await iterator.moveNext()) {
        if ((shouldAbort?.call() ?? false) || clientClosed) {
          throw const ModelDownloadPausedException();
        }
        final bytes = iterator.current;
        if (received + bytes.length > end + 1) {
          _reject(
            'PACKAGE_CONTENT_LENGTH',
            'Model response exceeded declared range',
          );
        }
        await output.writeFrom(bytes);
        hash?.add(bytes);
        received += bytes.length;
        onBytes?.call(received);
        final percent = _percent(received);
        if (percent != lastPercent) {
          onProgress(percent);
          lastPercent = percent;
        }
      }
      if (received != end + 1) {
        throw const HttpException(
          'Model connection closed before range completed',
        );
      }
    } on ModelDownloadPausedException {
      rethrow;
    } on Object {
      if ((shouldAbort?.call() ?? false) || clientClosed) {
        throw const ModelDownloadPausedException();
      }
      rethrow;
    } finally {
      abortWatch?.cancel();
      final activeBody = body;
      body = null;
      try {
        await activeBody?.cancel();
      } catch (_) {
        // The response is already being torn down.
      }
      try {
        if (output != null) {
          try {
            await output.flush();
          } finally {
            await output.close();
          }
        }
      } finally {
        closeClient();
      }
    }
  }

  Future<void> _verify(File file) async {
    final started = Stopwatch()..start();
    final length = await file.length();
    final digest = length == expectedBytes
        ? (await sha256.bind(file.openRead()).first).toString()
        : null;
    await _checkDigest(file, digest, started, length: length);
  }

  Future<void> _checkDigest(
    File file,
    String? digest,
    Stopwatch started, {
    int? length,
  }) async {
    final actualBytes = length ?? await file.length();
    if (digest != expectedSha256) {
      // Never activate corrupt bytes or silently splice a changed remote file.
      if (policy.deleteInvalid) {
        await file.delete();
        final etagFile = File('${file.path}.etag');
        if (await etagFile.exists()) await etagFile.delete();
      } else {
        await file.rename(
          '${file.path}.invalid-${DateTime.now().microsecondsSinceEpoch}',
        );
      }
      final Object cause = policy.typedFailures
          ? ModelPackageException(
              ModelPackageFailureKind.integrity,
              digest == null ? 'CHUNK_SIZE_MISMATCH' : 'CHUNK_SHA256_MISMATCH',
              '$fileName failed verification and was deleted',
            )
          : _LegacyIntegrityError();
      WorkerPipelineLog.failure(
        WorkerPipelineLog.model,
        ModelEventCodes.verifyFailed,
        policy.deleteInvalid
            ? 'Model package chunk failed verification and was deleted'
            : 'Model artifact failed verification and was quarantined',
        errorCode: digest == null
            ? 'MODEL_INTEGRITY_SIZE_MISMATCH'
            : 'MODEL_INTEGRITY_SHA_MISMATCH',
        duration: started.elapsed,
        attributes: {
          'artifactName': fileName,
          'expectedBytes': expectedBytes,
          'actualBytes': actualBytes,
          if (digest != null) 'hashPrefix': digest.substring(0, 8),
        },
      );
      throw _VerifyFailure(cause);
    }
    WorkerPipelineLog.success(
      WorkerPipelineLog.model,
      ModelEventCodes.verifyPassed,
      'Model artifact verified',
      duration: started.elapsed,
      attributes: {'artifactName': fileName, 'bytesTotal': actualBytes},
    );
  }
}

class _LegacyIntegrityError extends StateError {
  _LegacyIntegrityError()
      : super(
          'Model integrity check failed. Invalid file quarantined; '
          'a fresh download is required.',
        );
}

/// SHA-256 of the bytes written so far; a resumed prefix is hashed once from
/// disk with a bounded stream.
class _IncrementalSha256 {
  AccumulatorSink<Digest>? _out;
  ByteConversionSink? _sink;
  int bytes = 0;

  void reset() {
    discard();
    final out = AccumulatorSink<Digest>();
    _out = out;
    _sink = sha256.startChunkedConversion(out);
    bytes = 0;
  }

  Future<void> resetTo(File partial, int length) async {
    reset();
    if (length == 0) return;
    await for (final block in partial.openRead(0, length)) {
      add(block);
    }
  }

  void add(List<int> block) {
    final sink = _sink;
    if (sink == null) reset();
    _sink!.add(block);
    bytes += block.length;
  }

  String close() {
    final sink = _sink!;
    sink.close();
    final digest = _out!.events.single.toString();
    _sink = null;
    _out = null;
    return digest;
  }

  void discard() {
    try {
      _sink?.close();
    } catch (_) {
      // Abandoned hash state.
    }
    _sink = null;
    _out = null;
  }
}

/// Wraps a verification failure that was already recorded, so the outer
/// handler does not record it a second time as a download failure.
class _VerifyFailure implements Exception {
  const _VerifyFailure(this.cause);

  final Object cause;
}
