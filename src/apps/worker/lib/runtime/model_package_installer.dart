import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import '../config/model_package_config.dart';
import '../models/model_package_manifest.dart';
import '../platform/model_package_native.dart';
import 'model_package_checkpoint.dart';
import 'model_package_signature.dart';
import 'model_package_state.dart';
import 'resumable_model_download.dart';
import 'runtime_exceptions.dart';
import 'worker_pipeline_log.dart';

enum ModelPackageStage { checking, downloading, installing, verifying, activating }

class ModelPackageProgress {
  const ModelPackageProgress({
    required this.stage,
    required this.downloadedBytes,
    required this.totalBytes,
  });

  final ModelPackageStage stage;

  /// Compressed bytes on disk or already installed, out of [totalBytes].
  final int downloadedBytes;
  final int totalBytes;
}

enum ModelPackageOutcome { alreadyInstalled, installed }

/// Installs the catalog model from a signed chunked zstd package.
///
/// One compressed chunk at a time is downloaded, verified, decoded into a
/// temporary model file and committed through a durable checkpoint; the full
/// file is hashed before an atomic rename activates it. An existing verified
/// model is never downloaded again, and an existing model is only replaced
/// once a verified replacement is ready.
class ModelPackageInstaller {
  ModelPackageInstaller({
    required this.settings,
    required this.fileSystem,
    required this.stateStore,
    required this.modelFile,
    required this.workDirectory,
    required this.register,
    required this.isRuntimeResident,
    this.identity = ModelPackageIdentity.catalogGeneral,
    this.transferPolicy = ResumableTransferPolicy.packageChunk,
    this.storageReserveBytes = 512 * 1024 * 1024,
    this.chunkAttempts = 3,
    this.transferAttempts = 5,
    this.retryDelay = const Duration(seconds: 3),
    this.idleTimeout = const Duration(seconds: 60),
  });

  final ModelPackageSettings settings;
  final ModelPackageFileSystem fileSystem;
  final ModelPackageStateStore stateStore;

  /// The runtime's model path (`app_flutter/gemma-4-E4B-it.litertlm`).
  final File modelFile;

  /// `app_flutter/model-packages/<modelId>`, on the same filesystem as
  /// [modelFile] so activation is a rename.
  final Directory workDirectory;

  /// Registers [modelFile] with the existing runtime (FlutterGemma).
  final Future<void> Function(String path) register;
  final bool Function() isRuntimeResident;
  final ModelPackageIdentity identity;
  final ResumableTransferPolicy transferPolicy;
  final int storageReserveBytes;
  final int chunkAttempts;
  final int transferAttempts;
  final Duration retryDelay;
  final Duration idleTimeout;

  static const signatureFetchLimit = ModelPackageAuthenticator.signatureLength + 1;
  static bool _running = false;
  static var _jobCounter = 0;

  Future<ModelPackageOutcome> install({
    void Function(ModelPackageProgress progress)? onProgress,
    bool Function()? shouldAbort,
  }) async {
    if (_running) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'INSTALL_IN_PROGRESS',
        'A model package install is already running',
      );
    }
    _running = true;
    final started = Stopwatch()..start();
    final reporter = _ProgressReporter(onProgress);
    try {
      reporter.report(ModelPackageStage.checking, 0, 0, force: true);
      var versions = await stateStore.loadVersions();
      var activation = await stateStore.loadActivation();

      if (activation?.state == ModelPackageActivationState.activating) {
        if (await _resumeActivation(activation!, versions, reporter)) {
          return ModelPackageOutcome.installed;
        }
        activation = null;
      }
      if (await _verifiedModelPresent(activation)) {
        await register(modelFile.path);
        _event('model.package.already_installed', 'Verified model already installed');
        return ModelPackageOutcome.alreadyInstalled;
      }
      _checkAbort(shouldAbort);

      final manifestBytes = await _fetchBounded(
        settings.baseUrl.resolve('manifest.json'),
        ModelPackagePolicy.standard.maxManifestBytes + 1,
        shouldAbort,
      );
      final signature = await _fetchBounded(
        settings.baseUrl.resolve('manifest.sig'),
        signatureFetchLimit,
        shouldAbort,
      );
      final package = await ModelPackageAuthenticator(trust: settings.trust).authenticate(
        manifestBytes: manifestBytes,
        signature: signature,
        identity: identity,
        versionState: versions,
        minimumPackageVersion: settings.minimumPackageVersion,
      );
      final manifest = package.manifest;
      _event('model.package.authenticated', 'Model package manifest authenticated', {
        'packageVersion': manifest.packageVersion,
        'trustedKeyIndex': package.trustedKeyIndex,
      });
      final bound = versions.recordAttempt(
        manifest,
        package.manifestSha256,
        minimumPackageVersion: settings.minimumPackageVersion,
      );
      if (bound.manifestSha256ByVersion[manifest.packageVersion] !=
          versions.manifestSha256ByVersion[manifest.packageVersion]) {
        await stateStore.saveVersions(bound);
      }
      versions = bound;

      final layout = _Layout(workDirectory, manifest.packageVersion);
      await _reconcileOtherVersions(layout);
      await layout.chunks.create(recursive: true);

      var checkpoint = await _loadCheckpoint(layout, manifest, package.manifestSha256);
      await _requireStorage(manifest, checkpoint.committedOffset);

      var downloaded = 0;
      for (final chunk in manifest.chunks.take(checkpoint.nextChunkIndex)) {
        downloaded += chunk.compressedSize;
      }
      reporter.report(ModelPackageStage.downloading, downloaded, manifest.downloadSize, force: true);
      for (final chunk in manifest.chunks.skip(checkpoint.nextChunkIndex)) {
        _checkAbort(shouldAbort);
        await _requireStorage(manifest, checkpoint.committedOffset);
        final base = downloaded;
        await _installChunk(
          manifest,
          chunk,
          layout,
          shouldAbort,
          onBytes: (bytes) => reporter.report(
            ModelPackageStage.downloading,
            base + bytes,
            manifest.downloadSize,
          ),
        );
        checkpoint = checkpoint.advance(chunk);
        await _saveCheckpoint(layout, checkpoint);
        await _deleteChunk(layout, chunk);
        downloaded += chunk.compressedSize;
        reporter.report(ModelPackageStage.downloading, downloaded, manifest.downloadSize, force: true);
      }

      reporter.report(ModelPackageStage.verifying, downloaded, manifest.downloadSize, force: true);
      await _verifyAndRepair(manifest, layout, shouldAbort, reporter);

      reporter.report(ModelPackageStage.activating, downloaded, manifest.downloadSize, force: true);
      await _activate(
        layout: layout,
        packageVersion: manifest.packageVersion,
        manifestSha256: package.manifestSha256,
        versions: versions,
      );
      WorkerPipelineLog.success(
        WorkerPipelineLog.model,
        'model.package.installed',
        'Model installed from package',
        duration: started.elapsed,
        attributes: {
          'packageVersion': manifest.packageVersion,
          'downloadBytes': manifest.downloadSize,
          'modelBytes': manifest.originalSize,
        },
      );
      return ModelPackageOutcome.installed;
    } finally {
      _running = false;
    }
  }

  // ---------------------------------------------------------------------------
  // Existing model

  /// True if [modelFile] is the catalog model. Trusts a recorded full hash
  /// while size and modification time are unchanged; otherwise hashes the
  /// file once and records the result.
  Future<bool> _verifiedModelPresent(ModelPackageActivation? record) async {
    if (!await modelFile.exists()) return false;
    final size = await modelFile.length();
    final modified = (await modelFile.lastModified()).millisecondsSinceEpoch;
    if (record != null &&
        record.state == ModelPackageActivationState.activated &&
        record.modelSha256 == identity.sha256 &&
        record.sizeBytes == size &&
        record.modifiedMs == modified) {
      return true;
    }
    if (size == identity.sizeBytes) {
      final digest = await _sha256(modelFile.path, 0, size);
      if (digest == identity.sha256) {
        await stateStore.saveActivation(ModelPackageActivation(
          state: ModelPackageActivationState.activated,
          packageVersion: record?.packageVersion ?? 0,
          manifestSha256: record?.packageVersion == 0 ? null : record?.manifestSha256,
          modelSha256: digest,
          sizeBytes: size,
          modifiedMs: modified,
        ));
        return true;
      }
    }
    // Not the catalog model, so it cannot be a working model. Replacing it
    // is only safe while the runtime does not hold it.
    if (isRuntimeResident()) {
      throw const ModelPackageException(
        ModelPackageFailureKind.activation,
        'RUNTIME_RESIDENT',
        'The model in use does not match the catalog and cannot be replaced now',
      );
    }
    WorkerPipelineLog.warn(
      WorkerPipelineLog.model,
      'model.package.invalid_model_removed',
      'Installed model file does not match the catalog and was removed',
      attributes: {'sizeBytes': size},
    );
    await modelFile.delete();
    return false;
  }

  // ---------------------------------------------------------------------------
  // Chunks

  Future<void> _installChunk(
    ModelPackageManifest manifest,
    ModelPackageChunk chunk,
    _Layout layout,
    bool Function()? shouldAbort, {
    required void Function(int bytes) onBytes,
  }) async {
    for (var attempt = 1; ; attempt++) {
      final File compressed;
      try {
        compressed = await ResumableModelDownload(
          directory: layout.chunks,
          fileName: chunk.file,
          expectedBytes: chunk.compressedSize,
          expectedSha256: chunk.compressedSha256,
          maxAttempts: transferAttempts,
          retryDelay: retryDelay,
          idleTimeout: idleTimeout,
          policy: transferPolicy,
        ).download(
          url: settings.baseUrl.resolve(chunk.file),
          onProgress: (_) {},
          onBytes: onBytes,
          shouldAbort: shouldAbort,
        );
      } on ModelPackageException catch (error) {
        if (error.kind == ModelPackageFailureKind.integrity && attempt < chunkAttempts) {
          _retryEvent(chunk, attempt, error.code);
          continue;
        }
        rethrow;
      } on ModelDownloadPausedException {
        rethrow;
      } on Object catch (error) {
        throw _typed(error);
      }

      await fileSystem.truncate(layout.model.path, chunk.offset);
      final decoded = await _cancellable(
        shouldAbort,
        (jobId) => fileSystem.decodeChunk(
          jobId: jobId,
          source: compressed.path,
          target: layout.model.path,
          offset: chunk.offset,
          expectedSize: chunk.uncompressedSize,
          windowLogMax: manifest.compression.windowLog,
        ),
      );
      if (decoded.bytesWritten == chunk.uncompressedSize &&
          decoded.sha256 == chunk.uncompressedSha256) {
        return;
      }
      // The compressed bytes matched the signed hash, so the package itself
      // is inconsistent; one fresh download rules out a local disk fault.
      await _deleteChunk(layout, chunk);
      await fileSystem.truncate(layout.model.path, chunk.offset);
      if (attempt >= chunkAttempts) {
        throw ModelPackageException(
          ModelPackageFailureKind.integrity,
          'CHUNK_OUTPUT_MISMATCH',
          '${chunk.file} decoded to bytes that do not match the manifest',
        );
      }
      _retryEvent(chunk, attempt, 'CHUNK_OUTPUT_MISMATCH');
    }
  }

  Future<void> _deleteChunk(_Layout layout, ModelPackageChunk chunk) async {
    final dir = Directory('${layout.chunks.path}/${chunk.compressedSha256}');
    if (await dir.exists()) await dir.delete(recursive: true);
  }

  // ---------------------------------------------------------------------------
  // Checkpoint and recovery

  Future<ModelPackageCheckpoint> _loadCheckpoint(
    _Layout layout,
    ModelPackageManifest manifest,
    String manifestSha256,
  ) async {
    final fresh = ModelPackageCheckpoint.start(manifest, manifestSha256);
    ModelPackageCheckpoint? saved;
    if (await layout.checkpoint.exists()) {
      try {
        saved = ModelPackageCheckpoint.tryParse(
          jsonDecode(await layout.checkpoint.readAsString()),
        );
      } on FormatException {
        saved = null;
      }
    }
    if (saved == null || !saved.belongsTo(manifest, manifestSha256)) {
      if (saved != null || await layout.model.exists()) {
        _event('model.package.reconciled', 'Unusable checkpoint discarded; restarting', {
          'packageVersion': manifest.packageVersion,
        });
      }
      await _resetProgress(layout, fresh);
      return fresh;
    }
    var checkpoint = saved;
    final length = await layout.model.exists() ? await layout.model.length() : -1;
    if (length < checkpoint.committedOffset) {
      _event('model.package.reconciled', 'Committed model bytes are missing; restarting');
      await _resetProgress(layout, fresh);
      return fresh;
    }
    if (checkpoint.nextChunkIndex > 0) {
      final last = manifest.chunks[checkpoint.nextChunkIndex - 1];
      final digest = await _sha256(layout.model.path, last.offset, last.uncompressedSize);
      if (digest != last.uncompressedSha256) {
        _event('model.package.reconciled', 'Last committed chunk is damaged; redoing it', {
          'chunk': last.index,
        });
        checkpoint = ModelPackageCheckpoint(
          modelId: checkpoint.modelId,
          packageVersion: checkpoint.packageVersion,
          manifestSha256: checkpoint.manifestSha256,
          nextChunkIndex: last.index,
          committedOffset: last.offset,
        );
        await _saveCheckpoint(layout, checkpoint);
      }
    }
    // Drop anything written after the last commit.
    await fileSystem.truncate(layout.model.path, checkpoint.committedOffset);
    if (checkpoint.nextChunkIndex > 0) {
      _event('model.package.resumed', 'Model package install resumed', {
        'nextChunk': checkpoint.nextChunkIndex,
        'committedBytes': checkpoint.committedOffset,
      });
    }
    return checkpoint;
  }

  Future<void> _resetProgress(_Layout layout, ModelPackageCheckpoint fresh) async {
    await layout.directory.create(recursive: true);
    await fileSystem.truncate(layout.model.path, 0);
    await _saveCheckpoint(layout, fresh);
  }

  Future<void> _saveCheckpoint(_Layout layout, ModelPackageCheckpoint checkpoint) =>
      fileSystem.writeFileDurably(
        layout.checkpoint.path,
        Uint8List.fromList(utf8.encode(jsonEncode(checkpoint.toJson()))),
      );

  /// Removes partial installs of other package versions (one install at a
  /// time keeps temporary storage bounded).
  Future<void> _reconcileOtherVersions(_Layout layout) async {
    if (!await workDirectory.exists()) return;
    await for (final entry in workDirectory.list()) {
      if (entry.path == layout.directory.path) continue;
      _event('model.package.reconciled', 'Removed a partial install of another package version', {
        'path': entry.uri.pathSegments.where((s) => s.isNotEmpty).last,
      });
      await entry.delete(recursive: true);
    }
  }

  Future<void> _requireStorage(ModelPackageManifest manifest, int committed) async {
    await workDirectory.create(recursive: true);
    final required = (manifest.originalSize - committed) +
        manifest.largestCompressedChunk +
        storageReserveBytes;
    final available = await fileSystem.availableBytes(workDirectory.path);
    if (available < required) {
      throw ModelPackageException(
        ModelPackageFailureKind.storage,
        'INSUFFICIENT_STORAGE',
        'Model install needs ${_mb(required)} MB free, ${_mb(available)} MB available',
      );
    }
  }

  // ---------------------------------------------------------------------------
  // Verification and activation

  Future<void> _verifyAndRepair(
    ModelPackageManifest manifest,
    _Layout layout,
    bool Function()? shouldAbort,
    _ProgressReporter reporter,
  ) async {
    for (var pass = 0; ; pass++) {
      _checkAbort(shouldAbort);
      if (await layout.model.length() == manifest.originalSize &&
          await _sha256(layout.model.path, 0, manifest.originalSize, shouldAbort) ==
              manifest.sha256) {
        _event('model.package.verified', 'Reconstructed model matches the catalog SHA-256');
        return;
      }
      final damaged = <ModelPackageChunk>[];
      for (final chunk in manifest.chunks) {
        String digest;
        try {
          digest = await _sha256(
            layout.model.path,
            chunk.offset,
            chunk.uncompressedSize,
            shouldAbort,
          );
        } on ModelPackageException catch (error) {
          if (error.kind != ModelPackageFailureKind.integrity) rethrow;
          digest = '';
        }
        if (digest != chunk.uncompressedSha256) damaged.add(chunk);
      }
      if (pass > 0 || damaged.isEmpty) {
        await layout.directory.delete(recursive: true);
        throw ModelPackageException(
          ModelPackageFailureKind.integrity,
          'MODEL_SHA256_MISMATCH',
          'Reconstructed model failed final verification; activation blocked',
        );
      }
      _event('model.package.repairing', 'Re-installing damaged model regions', {
        'chunks': damaged.map((c) => c.index).toList(),
      });
      reporter.report(ModelPackageStage.installing, 0, manifest.downloadSize, force: true);
      for (final chunk in damaged) {
        await _repairChunk(manifest, chunk, layout, shouldAbort);
      }
      reporter.report(ModelPackageStage.verifying, manifest.downloadSize, manifest.downloadSize, force: true);
    }
  }

  /// Rewrites one region in place (no truncation: later regions stay).
  Future<void> _repairChunk(
    ModelPackageManifest manifest,
    ModelPackageChunk chunk,
    _Layout layout,
    bool Function()? shouldAbort,
  ) async {
    final compressed = await ResumableModelDownload(
      directory: layout.chunks,
      fileName: chunk.file,
      expectedBytes: chunk.compressedSize,
      expectedSha256: chunk.compressedSha256,
      maxAttempts: transferAttempts,
      retryDelay: retryDelay,
      idleTimeout: idleTimeout,
      policy: transferPolicy,
    ).download(
      url: settings.baseUrl.resolve(chunk.file),
      onProgress: (_) {},
      shouldAbort: shouldAbort,
    );
    final decoded = await _cancellable(
      shouldAbort,
      (jobId) => fileSystem.decodeChunk(
        jobId: jobId,
        source: compressed.path,
        target: layout.model.path,
        offset: chunk.offset,
        expectedSize: chunk.uncompressedSize,
        windowLogMax: manifest.compression.windowLog,
      ),
    );
    await _deleteChunk(layout, chunk);
    if (decoded.sha256 != chunk.uncompressedSha256) {
      throw ModelPackageException(
        ModelPackageFailureKind.integrity,
        'CHUNK_OUTPUT_MISMATCH',
        '${chunk.file} decoded to bytes that do not match the manifest',
      );
    }
  }

  /// Rename the verified file into place, register it, then record the new
  /// version. Each step is recoverable from the durable activation record.
  Future<void> _activate({
    required _Layout layout,
    required int packageVersion,
    required String manifestSha256,
    required ModelPackageVersionState versions,
  }) async {
    if (isRuntimeResident()) {
      throw const ModelPackageException(
        ModelPackageFailureKind.activation,
        'RUNTIME_RESIDENT',
        'The runtime holds the current model; activation will run when it is unloaded',
      );
    }
    await stateStore.saveActivation(ModelPackageActivation(
      state: ModelPackageActivationState.activating,
      packageVersion: packageVersion,
      manifestSha256: manifestSha256,
      modelSha256: identity.sha256,
      sizeBytes: identity.sizeBytes,
    ));
    await fileSystem.renameDurably(layout.model.path, modelFile.path);
    await _finishActivation(layout, packageVersion, manifestSha256, versions);
  }

  Future<void> _finishActivation(
    _Layout layout,
    int packageVersion,
    String manifestSha256,
    ModelPackageVersionState versions,
  ) async {
    await register(modelFile.path);
    await stateStore.saveVersions(versions.recordActivationOf(
      packageVersion,
      manifestSha256,
      minimumPackageVersion: settings.minimumPackageVersion,
    ));
    await stateStore.saveActivation(ModelPackageActivation(
      state: ModelPackageActivationState.activated,
      packageVersion: packageVersion,
      manifestSha256: manifestSha256,
      modelSha256: identity.sha256,
      sizeBytes: identity.sizeBytes,
      modifiedMs: (await modelFile.lastModified()).millisecondsSinceEpoch,
    ));
    if (await layout.directory.exists()) await layout.directory.delete(recursive: true);
    _event('model.package.activated', 'Model package activated', {
      'packageVersion': packageVersion,
    });
  }

  /// Completes an activation interrupted by a crash, from whichever side of
  /// the rename the verified file is on. Returns false if neither is usable.
  Future<bool> _resumeActivation(
    ModelPackageActivation record,
    ModelPackageVersionState versions,
    _ProgressReporter reporter,
  ) async {
    reporter.report(ModelPackageStage.installing, 0, 0, force: true);
    final layout = _Layout(workDirectory, record.packageVersion);
    final manifestSha256 = record.manifestSha256!;
    if (await layout.model.exists() &&
        await layout.model.length() == identity.sizeBytes &&
        await _sha256(layout.model.path, 0, identity.sizeBytes) == identity.sha256) {
      if (isRuntimeResident()) {
        throw const ModelPackageException(
          ModelPackageFailureKind.activation,
          'RUNTIME_RESIDENT',
          'The runtime holds the current model; activation will run when it is unloaded',
        );
      }
      await fileSystem.renameDurably(layout.model.path, modelFile.path);
      await _finishActivation(layout, record.packageVersion, manifestSha256, versions);
      _event('model.package.recovered', 'Interrupted activation completed after the rename');
      return true;
    }
    if (await modelFile.exists() &&
        await modelFile.length() == identity.sizeBytes &&
        await _sha256(modelFile.path, 0, identity.sizeBytes) == identity.sha256) {
      await _finishActivation(layout, record.packageVersion, manifestSha256, versions);
      _event('model.package.recovered', 'Interrupted activation completed');
      return true;
    }
    _event('model.package.reconciled', 'Interrupted activation had no verified file; reinstalling');
    return false;
  }

  // ---------------------------------------------------------------------------
  // Helpers

  Future<String> _sha256(String path, int offset, int length, [bool Function()? shouldAbort]) =>
      _cancellable(
        shouldAbort,
        (jobId) => fileSystem.sha256Range(jobId: jobId, path: path, offset: offset, length: length),
      );

  /// Runs native work that the user can pause: the pause request cancels it.
  Future<T> _cancellable<T>(
    bool Function()? shouldAbort,
    Future<T> Function(String jobId) work,
  ) async {
    final jobId = 'model-package-${++_jobCounter}';
    Timer? watch;
    if (shouldAbort != null) {
      watch = Timer.periodic(const Duration(milliseconds: 100), (_) {
        if (shouldAbort()) unawaited(fileSystem.cancel(jobId).catchError((Object _) {}));
      });
    }
    try {
      return await work(jobId);
    } on ModelPackageException catch (error) {
      if (error.kind == ModelPackageFailureKind.cancelled) {
        throw const ModelDownloadPausedException();
      }
      rethrow;
    } finally {
      watch?.cancel();
    }
  }

  void _checkAbort(bool Function()? shouldAbort) {
    if (shouldAbort?.call() ?? false) throw const ModelDownloadPausedException();
  }

  /// GET with a hard size cap, https only and no redirects.
  Future<Uint8List> _fetchBounded(Uri url, int maxBytes, bool Function()? shouldAbort) async {
    if (transferPolicy.requireHttps && url.scheme != 'https') {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'PACKAGE_URL_INVALID',
        'Model package downloads require https',
      );
    }
    for (var attempt = 1; ; attempt++) {
      _checkAbort(shouldAbort);
      final client = HttpClient()
        ..autoUncompress = false
        ..connectionTimeout = idleTimeout;
      try {
        final request = await client.getUrl(url).timeout(idleTimeout);
        request.followRedirects = false;
        request.headers.set(HttpHeaders.acceptEncodingHeader, 'identity');
        final response = await request.close().timeout(idleTimeout);
        final status = response.statusCode;
        if (status == 408 || status == 429 || status >= 500) {
          throw HttpException('Model package server unavailable: HTTP $status');
        }
        if (status != 200) {
          throw ModelPackageException(
            status >= 300 && status < 400
                ? ModelPackageFailureKind.security
                : ModelPackageFailureKind.transport,
            status >= 300 && status < 400 ? 'PACKAGE_REDIRECT_REFUSED' : 'PACKAGE_UNAVAILABLE',
            '${url.pathSegments.last}: HTTP $status',
          );
        }
        final encoding = response.headers.value(HttpHeaders.contentEncodingHeader);
        if (encoding != null && encoding != 'identity') {
          throw const ModelPackageException(
            ModelPackageFailureKind.security,
            'PACKAGE_CONTENT_ENCODING',
            'Model package metadata must not be content-encoded',
          );
        }
        final body = BytesBuilder(copy: false);
        await for (final block in response.timeout(idleTimeout)) {
          body.add(block);
          if (body.length > maxBytes) break;
        }
        return body.takeBytes();
      } on ModelPackageException {
        rethrow;
      } on Object catch (error) {
        final typed = _typed(error);
        if (typed is! ModelPackageException ||
            typed.kind != ModelPackageFailureKind.transport ||
            attempt >= transferAttempts) {
          throw typed;
        }
        await Future<void>.delayed(retryDelay * (1 << (attempt - 1)));
      } finally {
        client.close(force: true);
      }
    }
  }

  /// Network and TLS errors as typed failures; anything else unchanged.
  static Object _typed(Object error) {
    if (error is TlsException) {
      return ModelPackageException(
        ModelPackageFailureKind.security,
        'TLS_FAILED',
        'Secure connection to the model package server failed: ${error.message}',
      );
    }
    if (error is SocketException || error is HttpException || error is TimeoutException) {
      return ModelPackageException(
        ModelPackageFailureKind.transport,
        'NETWORK',
        'Model package download interrupted: $error',
      );
    }
    return error;
  }

  void _retryEvent(ModelPackageChunk chunk, int attempt, String code) {
    WorkerPipelineLog.warn(
      WorkerPipelineLog.model,
      'model.package.chunk_retry',
      'Model package chunk failed verification; downloading it again',
      attributes: {'chunk': chunk.index, 'attempt': attempt, 'reason': code},
    );
  }

  void _event(String code, String message, [Map<String, Object?> attributes = const {}]) {
    WorkerPipelineLog.event(WorkerPipelineLog.model, code, message, attributes: attributes);
  }

  static int _mb(int bytes) => bytes ~/ (1024 * 1024);
}

class _Layout {
  _Layout(Directory work, int version) : directory = Directory('${work.path}/v$version');

  final Directory directory;

  Directory get chunks => Directory('${directory.path}/chunks');
  File get model => File('${directory.path}/model.installing');
  File get checkpoint => File('${directory.path}/checkpoint.json');
}

/// Rate-limits progress callbacks; a stage change is always reported.
class _ProgressReporter {
  _ProgressReporter(this._sink);

  final void Function(ModelPackageProgress)? _sink;
  ModelPackageStage? _stage;
  final _clock = Stopwatch()..start();
  var _last = Duration.zero;

  void report(ModelPackageStage stage, int done, int total, {bool force = false}) {
    final sink = _sink;
    if (sink == null) return;
    final now = _clock.elapsed;
    if (!force && stage == _stage && now - _last < const Duration(milliseconds: 250)) return;
    _stage = stage;
    _last = now;
    sink(ModelPackageProgress(stage: stage, downloadedBytes: done, totalBytes: total));
  }
}
