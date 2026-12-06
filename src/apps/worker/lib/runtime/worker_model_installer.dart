import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_gemma/core/di/service_registry.dart';
import 'package:flutter_gemma/flutter_gemma.dart';

import '../config/model_package_config.dart';
import '../models/model_package_manifest.dart';
import '../models/worker_model_catalog.dart';
import '../platform/model_package_native.dart';
import 'artifact_install_coordinator.dart';
import 'model_package_installer.dart';
import 'model_package_state.dart';
import 'gemma_bootstrap.dart';
import 'identity_lifecycle_tracer.dart';
import 'model_download_verify_hook.dart';
import 'resumable_model_download.dart';
import 'worker_model_format_gate.dart';
import 'worker_model_events.dart';
import 'worker_pipeline_log.dart';
import 'runtime_exceptions.dart';

/// Installs, restores, and registers the EdgeMint on-device model.
///
/// IMPORTANT:
///
/// This class manages:
/// - model file existence
/// - model installation
/// - model registration
/// - active model identity
///
/// This class MUST NOT:
/// - create an inference model instance
/// - call FlutterGemma.getActiveModel()
/// - close an inference model instance
///
/// Runtime model ownership belongs to GemmaLiteRtInferenceAdapter.
abstract final class WorkerModelInstaller {
  static const _runtimeChannel = MethodChannel('io.edgemint/worker_runtime');

  static const legacyMisnamedId = 'artifact';

  static const externalSideloadPaths = [
    '/sdcard/Edgemint/models/${WorkerModelCatalog.fileName}',
    '/storage/emulated/0/Edgemint/models/${WorkerModelCatalog.fileName}',
    '/sdcard/Download/${WorkerModelCatalog.fileName}',
    '/storage/emulated/0/Download/${WorkerModelCatalog.fileName}',
    '/sdcard/Edgemint/models/${WorkerModelCatalog.gpuFileName}',
    '/storage/emulated/0/Edgemint/models/${WorkerModelCatalog.gpuFileName}',
    '/sdcard/Download/${WorkerModelCatalog.gpuFileName}',
    '/storage/emulated/0/Download/${WorkerModelCatalog.gpuFileName}',
  ];

  static List<String> externalSideloadPathsFor(String fileName) => [
    '/sdcard/Edgemint/models/$fileName',
    '/storage/emulated/0/Edgemint/models/$fileName',
    '/sdcard/Download/$fileName',
    '/storage/emulated/0/Download/$fileName',
  ];

  /// Installs a validated `.litertlm` bundled asset when configured.
  static Future<bool> installBundledAsset({
    void Function(String message)? log,
  }) async {
    final assetPath = WorkerModelCatalog.bundledAssetFromEnvironment();
    if (assetPath == null) {
      return false;
    }

    final validation = await WorkerModelFormatGate.validateBundledAssetPath(
      assetPath,
    );
    if (!validation.accepted) {
      log?.call('${validation.reasonCode}: ${validation.detail}');
      return false;
    }

    await GemmaBootstrap.ensureInitialized();

    try {
      await WorkerModelCatalog.installBuilder().fromAsset(assetPath).install();
    } catch (error) {
      log?.call('Bundled model registration failed: $error');
      return false;
    }

    final path = await _installedModelPath(WorkerModelCatalog.fileName);
    if (path == null) {
      return false;
    }
    return _activateExistingFile(path, log: log);
  }

  // ---------------------------------------------------------------------------
  // Ensure ready
  // ---------------------------------------------------------------------------

  static Future<bool> ensureReady({void Function(String message)? log}) async {
    await GemmaBootstrap.ensureInitialized();

    IdentityLifecycleTracer.instance.recordMutation(
      kind: 'ensureReady',
      caller: 'WorkerModelInstaller.ensureReady',
      beforeState: {'hasActiveModel': FlutterGemma.hasActiveModel()},
    );

    log?.call('Checking ${WorkerModelCatalog.displayName} installation');

    // -------------------------------------------------------------------------
    // 1. Check canonical installed model
    // -------------------------------------------------------------------------

    final registered = await FlutterGemma.isModelInstalled(
      WorkerModelCatalog.fileName,
    );

    if (registered) {
      log?.call('${WorkerModelCatalog.displayName} is registered on device');

      final path = await _installedModelPath(WorkerModelCatalog.fileName);

      if (path != null) {
        log?.call('Installed model file exists: $path');

        // If an active identity already exists, do NOT instantiate
        // the model here. The inference adapter will do that.
        if (FlutterGemma.hasActiveModel()) {
          if (_isExternalSharedStoragePath(path)) {
            log?.call(
              'Active model identity uses shared storage; '
              're-registering from app-private copy',
            );
            final privatePath = await _resolvePathForNativeInference(
              path,
              log: log,
            );
            if (privatePath != path) {
              await _activateExistingFile(privatePath, log: log);
            }
          }
          log?.call(
            '${WorkerModelCatalog.displayName} '
            'has an active inference identity',
          );

          return true;
        }

        // File exists but no active identity.
        // Re-register the same physical file.
        log?.call(
          'Model file exists but active identity is missing; '
          'restoring registration',
        );

        final activated = await _activateExistingFile(path, log: log);

        if (activated) {
          return true;
        }

        // IMPORTANT:
        // Never delete the physical model merely because activation failed.
        log?.call(
          'Model file is present but registration activation failed. '
          'Keeping model on disk.',
        );

        return false;
      }

      // Registered metadata exists but physical file is gone.
      log?.call('Model registry exists but physical file is missing');

      await _removeMissingFileRegistration(
        WorkerModelCatalog.fileName,
        log: log,
      );
    }

    // -------------------------------------------------------------------------
    // 2. Android-managed sideload import
    // -------------------------------------------------------------------------

    final importedPath = await _importViaPlatform(log: log);

    if (importedPath != null) {
      final installed = await _installFromExternalFile(importedPath, log: log);

      if (installed) {
        return true;
      }
    }

    // -------------------------------------------------------------------------
    // 3. Explicit external sideload locations
    // -------------------------------------------------------------------------

    final sideloadPath = await _findExternalSideload();

    if (sideloadPath != null) {
      log?.call('External model found: $sideloadPath');

      final installed = await _installFromExternalFile(sideloadPath, log: log);

      if (installed) {
        return true;
      }
    }

    // -------------------------------------------------------------------------
    // 4. Legacy registration migration
    // -------------------------------------------------------------------------

    if (await FlutterGemma.isModelInstalled(legacyMisnamedId)) {
      log?.call('Legacy model registration found: $legacyMisnamedId');

      final migrated = await _migrateLegacyArtifact(log: log);

      if (migrated) {
        return true;
      }
    }

    // -------------------------------------------------------------------------
    // 5. Diagnostics only
    // -------------------------------------------------------------------------

    final installedModels = await FlutterGemma.listInstalledModels();

    if (installedModels.isNotEmpty) {
      log?.call(
        'Installed model registry: '
        '${installedModels.join(", ")}',
      );
    } else {
      log?.call('No installed inference model found');
    }

    return false;
  }

  // ---------------------------------------------------------------------------
  // Verify active identity
  // ---------------------------------------------------------------------------

  static Future<bool> verifyActive({void Function(String message)? log}) async {
    await GemmaBootstrap.ensureInitialized();

    IdentityLifecycleTracer.instance.recordMutation(
      kind: 'verifyActive',
      caller: 'WorkerModelInstaller.verifyActive',
      beforeState: {'hasActiveModel': FlutterGemma.hasActiveModel()},
    );

    final registered = await FlutterGemma.isModelInstalled(
      WorkerModelCatalog.fileName,
    );

    if (!registered) {
      log?.call(
        '${WorkerModelCatalog.displayName} '
        'is not registered',
      );

      return false;
    }

    final path = await _installedModelPath(WorkerModelCatalog.fileName);

    if (path == null) {
      log?.call(
        '${WorkerModelCatalog.displayName} '
        'registration exists but model file is missing',
      );

      return false;
    }

    if (!FlutterGemma.hasActiveModel()) {
      log?.call('No active inference model identity');

      return false;
    }

    // IMPORTANT:
    // Do NOT call getActiveModel() here.
    //
    // Runtime loading is intentionally delegated to
    // GemmaLiteRtInferenceAdapter.
    log?.call(
      '${WorkerModelCatalog.displayName} '
      'registration and active identity verified',
    );

    return true;
  }

  // ---------------------------------------------------------------------------
  // Resolve installed model path
  // ---------------------------------------------------------------------------

  static Future<String?> installedModelPathForVerification() =>
      _installedModelPath(WorkerModelCatalog.fileName);

  static Future<String?> _installedModelPath(String modelId) async {
    try {
      final path = await ServiceRegistry.instance.fileSystemService
          .getReadTargetPath(modelId);

      final file = File(path);

      if (await file.exists()) {
        return path;
      }
    } catch (_) {
      // Missing/unreadable registration is handled by caller.
    }

    return null;
  }

  static bool _isExternalSharedStoragePath(String path) {
    final normalized = path.replaceAll('\\', '/').toLowerCase();
    if (normalized.startsWith('/data/')) {
      return false;
    }
    return normalized.startsWith('/sdcard/') ||
        normalized.startsWith('/storage/emulated/') ||
        normalized.contains('/download/');
  }

  /// Native LiteRT opens the model with POSIX `open()`; shared storage paths
  /// often fail even when Dart `File.exists()` succeeds on Android 10+.
  static Future<String> _resolvePathForNativeInference(
    String path, {
    void Function(String message)? log,
  }) async {
    if (kIsWeb || !Platform.isAndroid || !_isExternalSharedStoragePath(path)) {
      return path;
    }
    final fileName = path.replaceAll('\\', '/').split('/').last;
    if (fileName.isEmpty) {
      return path;
    }
    log?.call(
      'Model on shared storage ($path); '
      'importing to app-private storage for native inference',
    );
    final imported = await importSideloadedArtifact(
      fileName: fileName,
      log: log,
    );
    if (imported != null && imported.isNotEmpty) {
      return imported;
    }
    final dartCopy = await _copySharedStorageModelToAppPrivate(
      sourcePath: path,
      fileName: fileName,
      log: log,
    );
    if (dartCopy != null && dartCopy.isNotEmpty) {
      return dartCopy;
    }
    log?.call('Shared-storage import failed; native engine may not open $path');
    return path;
  }

  static Future<String?> _copySharedStorageModelToAppPrivate({
    required String sourcePath,
    required String fileName,
    void Function(String message)? log,
  }) async {
    if (kIsWeb || !Platform.isAndroid) {
      return null;
    }
    try {
      final source = File(sourcePath);
      if (!await source.exists()) {
        return null;
      }
      final filesDir = await _runtimeChannel.invokeMethod<String>(
        'localStorePath',
      );
      if (filesDir == null || filesDir.isEmpty) {
        return null;
      }
      final destDir = Directory('${File(filesDir).parent.path}/app_flutter');
      if (!await destDir.exists()) {
        await destDir.create(recursive: true);
      }
      final dest = File('${destDir.path}/$fileName');
      if (await dest.exists() && await dest.length() >= await source.length()) {
        log?.call('Using existing app-private model copy at ${dest.path}');
        return dest.path;
      }
      log?.call('Copying model from $sourcePath to ${dest.path}');
      await dest.writeAsBytes(await source.readAsBytes(), flush: true);
      return dest.path;
    } catch (error) {
      log?.call('App-private model copy failed: $error');
      return null;
    }
  }

  /// Call before [FlutterGemma.getActiveModel] so LiteRT opens an app-private path.
  static Future<void> prepareForNativeInference({
    void Function(String message)? log,
  }) async {
    if (kIsWeb || !Platform.isAndroid) {
      return;
    }
    await GemmaBootstrap.ensureInitialized();
    final path = await _installedModelPath(WorkerModelCatalog.fileName);
    if (path == null) {
      return;
    }
    if (!_isExternalSharedStoragePath(path)) {
      return;
    }
    log?.call(
      'Model registry uses shared storage ($path); '
      're-registering from app-private copy before native load',
    );
    final privatePath = await _resolvePathForNativeInference(path, log: log);
    if (_isExternalSharedStoragePath(privatePath)) {
      log?.call(
        'Still on shared storage after import/copy; '
        'LiteRT inference will likely fail',
      );
      return;
    }
    await _activateExistingFile(privatePath, log: log);
  }

  // ---------------------------------------------------------------------------
  // Activate an already-existing file
  // ---------------------------------------------------------------------------

  static Future<bool> _activateExistingFile(
    String path, {
    void Function(String message)? log,
  }) async {
    path = await _resolvePathForNativeInference(path, log: log);
    final file = File(path);

    if (!await file.exists()) {
      log?.call('Cannot activate missing model file: $path');

      return false;
    }

    final size = await file.length();

    final format = await WorkerModelFormatGate.validateFileOnDisk(
      expected: WorkerModelCatalog.activeRuntimeDescriptor,
      filePath: path,
    );
    if (!format.accepted) {
      log?.call('${format.reasonCode}: ${format.detail}');
      final error = ModelFormatUnsupportedException(format.reasonCode, format.detail);
      WorkerModelEvents.recordFailure(
        'Model file format is not supported by the runtime',
        error,
        attributes: {'artifactName': WorkerModelCatalog.fileName, 'bytesTotal': size},
      );
      throw error;
    }

    log?.call(
      'Activating ${WorkerModelCatalog.displayName} '
      'from existing file '
      '(${(size / 1024 / 1024).toStringAsFixed(1)} MB)',
    );

    final activation = Stopwatch()..start();
    final activationAttributes = <String, Object?>{
      'artifactName': WorkerModelCatalog.fileName,
      'bytesTotal': size,
    };
    WorkerPipelineLog.event(
      WorkerPipelineLog.model,
      ModelEventCodes.activateStarted,
      'Model activation started',
      attributes: activationAttributes,
    );
    try {
      await WorkerModelCatalog.installBuilder().fromFile(path).install();

      if (!FlutterGemma.hasActiveModel()) {
        log?.call(
          '${WorkerModelCatalog.displayName} was registered '
          'but active identity was not created',
        );
        WorkerPipelineLog.failure(
          WorkerPipelineLog.model,
          ModelEventCodes.activateFailed,
          'Model registered but no active inference identity was created',
          errorCode: 'MODEL_ACTIVATION_NO_IDENTITY',
          duration: activation.elapsed,
          attributes: activationAttributes,
        );

        return false;
      }

      log?.call(
        '${WorkerModelCatalog.displayName} '
        'registration activation successful',
      );
      WorkerPipelineLog.success(
        WorkerPipelineLog.model,
        ModelEventCodes.activateSucceeded,
        'Model activated',
        duration: activation.elapsed,
        attributes: activationAttributes,
      );

      return true;
    } catch (error, stackTrace) {
      log?.call(
        '${WorkerModelCatalog.displayName} '
        'registration activation failed: $error',
      );
      WorkerPipelineLog.failure(
        WorkerPipelineLog.model,
        ModelEventCodes.activateFailed,
        'Model activation failed in the native runtime',
        error: error,
        stackTrace: stackTrace,
        errorCode: 'MODEL_ACTIVATION_NATIVE_ERROR',
        duration: activation.elapsed,
        attributes: activationAttributes,
      );

      // IMPORTANT:
      // Never uninstall here.
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // Remove stale metadata only when physical file is missing
  // ---------------------------------------------------------------------------

  static Future<void> _removeMissingFileRegistration(
    String modelId, {
    void Function(String message)? log,
  }) async {
    IdentityLifecycleTracer.instance.recordIdentityClear(
      caller: 'WorkerModelInstaller._removeMissingFileRegistration',
      reason: 'physical_model_file_missing',
    );
    try {
      await FlutterGemma.clearActiveInferenceIdentity();
    } catch (_) {
      // Best-effort cleanup.
    }

    try {
      await FlutterGemma.uninstallModel(modelId);
    } catch (_) {
      // Best-effort cleanup.
    }

    log?.call(
      'Removed stale model metadata because '
      'the physical model file was missing',
    );
  }

  // ---------------------------------------------------------------------------
  // Android sideload import
  // ---------------------------------------------------------------------------

  static Future<String?> importSideloadedArtifact({
    required String fileName,
    void Function(String message)? log,
  }) async {
    if (kIsWeb || !Platform.isAndroid) {
      return null;
    }
    try {
      log?.call('Checking Android sideload locations for $fileName');
      final raw = await _runtimeChannel.invokeMethod<Map<Object?, Object?>>(
        'importSideloadedModel',
        {'fileName': fileName},
      );
      final path = raw?['path'] as String?;
      if (path == null || path.isEmpty) {
        log?.call('No sideloaded $fileName found');
        return null;
      }
      return path;
    } catch (error) {
      log?.call('Native sideload import failed for $fileName: $error');
      return null;
    }
  }

  /// Benchmark-only activation for an alternate `.litertlm` artifact.
  static Future<bool> activateBenchmarkArtifactFile(
    String path, {
    void Function(String message)? log,
  }) async {
    final file = File(path);
    if (!await file.exists()) {
      return false;
    }
    final fileName = file.uri.pathSegments.isNotEmpty
        ? file.uri.pathSegments.last
        : WorkerModelCatalog.fileName;
    final expected = WorkerModelCatalog.descriptorForArtifactFileName(fileName);
    final format = await WorkerModelFormatGate.validateFileOnDisk(
      expected: expected,
      filePath: path,
    );
    if (!format.accepted) {
      log?.call('${format.reasonCode}: ${format.detail}');
      return false;
    }
    try {
      await WorkerModelCatalog.installBuilder().fromFile(path).install();
      return FlutterGemma.hasActiveModel();
    } catch (error) {
      log?.call('Benchmark artifact activation failed: $error');
      return false;
    }
  }

  static Future<String?> _importViaPlatform({
    void Function(String message)? log,
  }) async {
    if (kIsWeb || !Platform.isAndroid) {
      return null;
    }

    try {
      log?.call('Checking Android sideload locations');

      final raw = await _runtimeChannel.invokeMethod<Map<Object?, Object?>>(
        'importSideloadedModel',
        {'fileName': WorkerModelCatalog.fileName},
      );

      final path = raw?['path'] as String?;

      if (path == null || path.isEmpty) {
        log?.call('No sideloaded model found');

        return null;
      }

      final copiedFrom = raw?['copiedFrom'] as String?;

      if (copiedFrom != null && copiedFrom.isNotEmpty) {
        log?.call('Imported sideloaded model from $copiedFrom');
      } else {
        log?.call('Using model already available at $path');
      }

      return path;
    } catch (error) {
      log?.call('Native sideload import failed: $error');

      return null;
    }
  }

  // ---------------------------------------------------------------------------
  // Find external sideload
  // ---------------------------------------------------------------------------

  static Future<String?> _findExternalSideload() async {
    if (kIsWeb || !Platform.isAndroid) {
      return null;
    }

    for (final candidate in externalSideloadPaths) {
      final file = File(candidate);

      if (await file.exists()) {
        return candidate;
      }
    }

    return null;
  }

  // ---------------------------------------------------------------------------
  // Legacy migration
  // ---------------------------------------------------------------------------

  static Future<bool> _migrateLegacyArtifact({
    void Function(String message)? log,
  }) async {
    final legacyPath = await _installedModelPath(legacyMisnamedId);

    if (legacyPath == null) {
      log?.call('Legacy registration exists but physical file is missing');

      return false;
    }

    final ok = await _installFromExternalFile(legacyPath, log: log);

    // Only remove the legacy registration after
    // the canonical registration succeeds.
    if (ok) {
      try {
        await FlutterGemma.uninstallModel(legacyMisnamedId);
      } catch (_) {
        // Migration itself already succeeded.
      }
    }

    return ok;
  }

  // ---------------------------------------------------------------------------
  // Install from local/external file
  // ---------------------------------------------------------------------------

  static Future<bool> _installFromExternalFile(
    String path, {
    void Function(String message)? log,
  }) async {
    try {
      path = await _resolvePathForNativeInference(path, log: log);
      final file = File(path);

      if (!await file.exists()) {
        log?.call('External model file does not exist: $path');

        return false;
      }

      final size = await file.length();

      log?.call(
        'Installing ${WorkerModelCatalog.displayName} '
        'from local file: $path '
        '(${(size / 1024 / 1024).toStringAsFixed(1)} MB)',
      );

      await WorkerModelCatalog.installBuilder().fromFile(path).install();

      if (!FlutterGemma.hasActiveModel()) {
        log?.call(
          '${WorkerModelCatalog.displayName} installed '
          'but active identity is missing',
        );

        return false;
      }

      log?.call(
        '${WorkerModelCatalog.displayName} '
        'ready from local file',
      );

      return true;
    } catch (error) {
      log?.call('Local model installation/registration failed: $error');

      // IMPORTANT:
      // Keep source/downloaded file.
      return false;
    }
  }

  // ---------------------------------------------------------------------------
  // Network install
  // ---------------------------------------------------------------------------

  static Future<void> installFromNetwork({
    required String downloadUrl,
    required void Function(int progress) onProgress,
    void Function(String message)? log,
    String? signingKey,
    ModelDownloadVerifyHook? verifyHook,
    bool Function()? shouldAbortDownload,
  }) async {
    await ArtifactInstallCoordinator.instance.runExclusiveInstall<void>(
      modelVersionId: WorkerModelCatalog.modelVersionId,
      operation: (installGeneration) async {
        await GemmaBootstrap.ensureInitialized();

        log?.call(
          'Starting network install: $downloadUrl (generation=$installGeneration)',
        );

        final storage = await ServiceRegistry.instance.fileSystemService
            .getModelStorageDirectory();
        var foregroundStarted = false;
        Object? failure;
        StackTrace? failureStack;
        try {
          if (Platform.isAndroid) {
            await _runtimeChannel.invokeMethod<void>('startForegroundService', {
              'assignmentId': WorkerModelCatalog.modelVersionId,
              'taskType': 'model.download',
            });
            foregroundStarted = true;
          }
          final file =
              await ResumableModelDownload(
                directory: Directory('$storage/resumable-models'),
                fileName: WorkerModelCatalog.fileName,
                completedFile: File(
                  await ServiceRegistry.instance.fileSystemService
                      .getWriteTargetPath(WorkerModelCatalog.fileName),
                ),
                expectedBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
                expectedSha256: WorkerModelCatalog.knownGeneralArtifactSha256,
              ).download(
                url: Uri.parse(downloadUrl),
                onProgress: onProgress,
                log: log,
                shouldAbort: shouldAbortDownload,
              );
          await _activateDownloadedFile(file.path);
        } catch (error, stackTrace) {
          failure = error;
          failureStack = stackTrace;
        } finally {
          if (foregroundStarted) {
            try {
              await _runtimeChannel.invokeMethod<void>('stopForegroundService');
            } catch (error, stackTrace) {
              log?.call(
                'Could not stop model download foreground service: $error',
              );
              failure ??= error;
              failureStack ??= stackTrace;
            }
          }
        }
        if (failure != null) {
          Error.throwWithStackTrace(failure, failureStack ?? StackTrace.empty);
        }

        log?.call(
          '${WorkerModelCatalog.displayName} '
          'download/install completed',
        );

        final registered = await FlutterGemma.isModelInstalled(
          WorkerModelCatalog.fileName,
        );

        if (!registered) {
          throw StateError(
            '${WorkerModelCatalog.displayName} '
            'download completed but registration is missing',
          );
        }

        if (!FlutterGemma.hasActiveModel()) {
          throw StateError(
            '${WorkerModelCatalog.displayName} '
            'download completed but active identity is missing',
          );
        }

        if (signingKey != null) {
          ArtifactInstallCoordinator.instance.markVerifying();
          final path = await _installedModelPath(WorkerModelCatalog.fileName);
          if (path != null) {
            await (verifyHook ?? const ModelDownloadVerifyHook())
                .verifyInstalledFileIfPinned(
                  path: path,
                  signingKey: signingKey,
                  modelVersionId: WorkerModelCatalog.modelVersionId,
                );
            log?.call(
              '${WorkerModelCatalog.displayName} '
              'post-download digest/signature verification passed',
            );
          }
        }

        ArtifactInstallCoordinator.instance.markActivating();
        log?.call(
          '${WorkerModelCatalog.displayName} '
          'installed and active identity is ready',
        );
      },
    );
  }

  static Future<void> _activateDownloadedFile(String path) async {
    final activation = Stopwatch()..start();
    WorkerPipelineLog.event(
      WorkerPipelineLog.model,
      ModelEventCodes.activateStarted,
      'Model activation started after download',
      attributes: {'artifactName': WorkerModelCatalog.fileName},
    );
    try {
      await WorkerModelCatalog.installBuilder().fromFile(path).install();
    } catch (error, stackTrace) {
      WorkerPipelineLog.failure(
        WorkerPipelineLog.model,
        ModelEventCodes.activateFailed,
        'Model activation failed in the native runtime',
        error: error,
        stackTrace: stackTrace,
        errorCode: 'MODEL_ACTIVATION_NATIVE_ERROR',
        duration: activation.elapsed,
        attributes: {'artifactName': WorkerModelCatalog.fileName},
      );
      WorkerModelEvents.markRecorded(error);
      rethrow;
    }
    WorkerPipelineLog.success(
      WorkerPipelineLog.model,
      ModelEventCodes.activateSucceeded,
      'Model activated after download',
      duration: activation.elapsed,
      attributes: {'artifactName': WorkerModelCatalog.fileName},
    );
  }

  // ---------------------------------------------------------------------------
  // Signed chunked package install
  // ---------------------------------------------------------------------------

  /// Installs the catalog model from a signed zstd package. Failures are
  /// [ModelPackageException]s (or a pause); there is no fallback to another
  /// source.
  static Future<ModelPackageOutcome> installFromPackage({
    required ModelPackageSettings settings,
    required bool Function() isRuntimeResident,
    void Function(ModelPackageProgress progress)? onProgress,
    bool Function()? shouldAbort,
    void Function(String message)? log,
    ModelPackageFileSystem? fileSystem,
  }) {
    return ArtifactInstallCoordinator.instance.runExclusiveInstall<ModelPackageOutcome>(
      modelVersionId: WorkerModelCatalog.modelVersionId,
      operation: (installGeneration) async {
        await GemmaBootstrap.ensureInitialized();
        final native = fileSystem ?? ChannelModelPackageFileSystem();
        final modelFile = File(
          await ServiceRegistry.instance.fileSystemService
              .getWriteTargetPath(WorkerModelCatalog.fileName),
        );
        final filesDir = await _runtimeChannel.invokeMethod<String>('localStorePath');
        if (filesDir == null || filesDir.isEmpty) {
          throw const ModelPackageException(
            ModelPackageFailureKind.storage,
            'APP_STORAGE_UNAVAILABLE',
            'App storage directory is not available',
          );
        }
        final installer = ModelPackageInstaller(
          settings: settings,
          fileSystem: native,
          stateStore: ModelPackageStateStore(
            directory: Directory('$filesDir/model-package-state'),
            modelId: WorkerModelCatalog.profileId,
            fileSystem: native,
          ),
          modelFile: modelFile,
          workDirectory: Directory(
            '${modelFile.parent.path}/model-packages/${WorkerModelCatalog.profileId}',
          ),
          register: _activateDownloadedFile,
          isRuntimeResident: isRuntimeResident,
        );
        log?.call('Starting model package install (generation=$installGeneration)');

        var foregroundStarted = false;
        try {
          if (Platform.isAndroid) {
            await _runtimeChannel.invokeMethod<void>('startForegroundService', {
              'assignmentId': WorkerModelCatalog.modelVersionId,
              'taskType': 'model.download',
            });
            foregroundStarted = true;
          }
          final outcome = await installer.install(
            onProgress: onProgress,
            shouldAbort: shouldAbort,
          );
          if (!await FlutterGemma.isModelInstalled(WorkerModelCatalog.fileName) ||
              !FlutterGemma.hasActiveModel()) {
            throw const ModelPackageException(
              ModelPackageFailureKind.activation,
              'REGISTRATION_MISSING',
              'Model installed but the runtime registration is missing',
            );
          }
          ArtifactInstallCoordinator.instance.markActivating();
          log?.call(
            outcome == ModelPackageOutcome.alreadyInstalled
                ? 'Verified ${WorkerModelCatalog.displayName} already installed'
                : '${WorkerModelCatalog.displayName} installed from package',
          );
          return outcome;
        } finally {
          if (foregroundStarted) {
            try {
              await _runtimeChannel.invokeMethod<void>('stopForegroundService');
            } catch (error) {
              log?.call('Could not stop model download foreground service: $error');
            }
          }
        }
      },
    );
  }
}
