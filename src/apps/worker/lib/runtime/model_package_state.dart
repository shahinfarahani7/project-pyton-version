import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import '../models/model_package_manifest.dart';
import '../platform/model_package_native.dart';
import 'worker_pipeline_log.dart';

/// Anti-rollback state for one catalog model.
///
/// A package version is immutable: the first authenticated manifest seen for
/// a version is bound to it ([recordAttempt]), and any other manifest under
/// that version is rejected, before or after activation. Only a successful
/// activation raises the floor ([recordActivation]), so fetching,
/// authenticating or a failed install never blocks a retry of the same
/// package.
class ModelPackageVersionState {
  ModelPackageVersionState({
    required this.modelId,
    this.highestActivatedVersion = 0,
    Map<int, String> manifestSha256ByVersion = const {},
  }) : manifestSha256ByVersion = Map.unmodifiable(manifestSha256ByVersion);

  static const schemaVersion = 1;
  static const maxBoundVersions = 16;

  final String modelId;
  final int highestActivatedVersion;
  final Map<int, String> manifestSha256ByVersion;

  /// Throws unless [manifest] (whose raw bytes hash to [manifestSha256]) may
  /// be installed.
  void requireInstallable(
    ModelPackageManifest manifest,
    String manifestSha256, {
    required int minimumPackageVersion,
  }) =>
      requireVersion(
        manifest.modelId,
        manifest.packageVersion,
        manifestSha256,
        minimumPackageVersion: minimumPackageVersion,
      );

  void requireVersion(
    String packageModelId,
    int version,
    String manifestSha256, {
    required int minimumPackageVersion,
  }) {
    if (packageModelId != modelId) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'VERSION_STATE_MODEL_MISMATCH',
        'Version state belongs to $modelId, not $packageModelId',
      );
    }
    if (version < minimumPackageVersion) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'ROLLBACK_REJECTED',
        'Package version $version is below the supported minimum '
            '$minimumPackageVersion',
      );
    }
    if (version < highestActivatedVersion) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'ROLLBACK_REJECTED',
        'Package version $version is older than the activated version '
            '$highestActivatedVersion',
      );
    }
    final bound = manifestSha256ByVersion[version];
    if (bound != null && bound != manifestSha256) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'VERSION_DIGEST_CONFLICT',
        'Package version $version was already published with a different '
            'manifest',
      );
    }
  }

  /// Binds [manifestSha256] to the manifest's version without moving the
  /// floor.
  ModelPackageVersionState recordAttempt(
    ModelPackageManifest manifest,
    String manifestSha256, {
    required int minimumPackageVersion,
  }) {
    requireInstallable(
      manifest,
      manifestSha256,
      minimumPackageVersion: minimumPackageVersion,
    );
    return _with(highestActivatedVersion, manifest.packageVersion, manifestSha256);
  }

  ModelPackageVersionState recordActivation(
    ModelPackageManifest manifest,
    String manifestSha256, {
    required int minimumPackageVersion,
  }) =>
      recordActivationOf(
        manifest.packageVersion,
        manifestSha256,
        minimumPackageVersion: minimumPackageVersion,
      );

  ModelPackageVersionState recordActivationOf(
    int version,
    String manifestSha256, {
    required int minimumPackageVersion,
  }) {
    requireVersion(
      modelId,
      version,
      manifestSha256,
      minimumPackageVersion: minimumPackageVersion,
    );
    return _with(version, version, manifestSha256);
  }

  ModelPackageVersionState _with(int highest, int version, String digest) {
    final bound = <int, String>{
      for (final entry in manifestSha256ByVersion.entries)
        if (entry.key >= highest) entry.key: entry.value,
      version: digest,
    };
    // Versions below the floor are rejected anyway; keep the newest few.
    final kept = (bound.keys.toList()..sort()).reversed.take(maxBoundVersions);
    return ModelPackageVersionState(
      modelId: modelId,
      highestActivatedVersion: highest,
      manifestSha256ByVersion: {for (final v in kept) v: bound[v]!},
    );
  }

  Map<String, Object?> toJson() => {
        'schemaVersion': schemaVersion,
        'modelId': modelId,
        'highestActivatedVersion': highestActivatedVersion,
        'manifestSha256ByVersion': {
          for (final entry in manifestSha256ByVersion.entries)
            '${entry.key}': entry.value,
        },
      };

  static final _sha256Pattern = RegExp(r'^[0-9a-f]{64}$');
  static final _versionPattern = RegExp(r'^[1-9][0-9]{0,8}$');

  factory ModelPackageVersionState.fromJson(Object? json) {
    Never corrupt(String why) => throw ModelPackageException(
          ModelPackageFailureKind.integrity,
          'VERSION_STATE_CORRUPT',
          why,
        );
    if (json is! Map<String, Object?> ||
        json.length != 4 ||
        json['schemaVersion'] != schemaVersion) {
      corrupt('Unsupported version state');
    }
    final modelId = json['modelId'];
    final highest = json['highestActivatedVersion'];
    final digests = json['manifestSha256ByVersion'];
    if (modelId is! String || modelId.isEmpty) corrupt('Missing modelId');
    if (highest is! int || highest < 0) corrupt('Invalid highest version');
    if (digests is! Map<String, Object?> || digests.length > maxBoundVersions) {
      corrupt('Invalid digest history');
    }
    final parsed = <int, String>{};
    for (final entry in digests.entries) {
      final digest = entry.value;
      if (!_versionPattern.hasMatch(entry.key) ||
          digest is! String ||
          !_sha256Pattern.hasMatch(digest)) {
        corrupt('Invalid digest history entry');
      }
      parsed[int.parse(entry.key)] = digest;
    }
    if ((highest != 0 && !parsed.containsKey(highest)) ||
        parsed.keys.any((version) => version < highest)) {
      corrupt('Digest history does not match the highest version');
    }
    return ModelPackageVersionState(
      modelId: modelId,
      highestActivatedVersion: highest,
      manifestSha256ByVersion: parsed,
    );
  }
}

enum ModelPackageActivationState { activating, activated }

/// Where an activation stands, plus evidence that the active file was hashed
/// in full: size and modification time let a later check trust the hash
/// without reading 3.66 GB again.
///
/// A model that was already present (for example from the single-file
/// download) and verified here has [packageVersion] 0 and no manifest.
class ModelPackageActivation {
  const ModelPackageActivation({
    required this.state,
    required this.packageVersion,
    required this.manifestSha256,
    required this.modelSha256,
    required this.sizeBytes,
    this.modifiedMs,
  });

  static const schemaVersion = 1;

  final ModelPackageActivationState state;
  final int packageVersion;
  final String? manifestSha256;
  final String modelSha256;
  final int sizeBytes;

  /// Modification time of the active file when its hash was verified.
  final int? modifiedMs;

  Map<String, Object?> toJson() => {
        'schemaVersion': schemaVersion,
        'state': state.name,
        'packageVersion': packageVersion,
        'manifestSha256': manifestSha256,
        'modelSha256': modelSha256,
        'sizeBytes': sizeBytes,
        'modifiedMs': modifiedMs,
      };

  factory ModelPackageActivation.fromJson(Object? json) {
    Never corrupt() => throw const ModelPackageException(
          ModelPackageFailureKind.integrity,
          'ACTIVATION_STATE_CORRUPT',
          'Activation record is unreadable',
        );
    if (json is! Map<String, Object?> || json['schemaVersion'] != schemaVersion) {
      corrupt();
    }
    final state = ModelPackageActivationState.values
        .where((value) => value.name == json['state'])
        .firstOrNull;
    final version = json['packageVersion'];
    final manifest = json['manifestSha256'];
    final model = json['modelSha256'];
    final size = json['sizeBytes'];
    final modified = json['modifiedMs'];
    final fromPackage = version is int && version >= 1;
    if (state == null ||
        version is! int ||
        version < 0 ||
        (fromPackage &&
            (manifest is! String ||
                !ModelPackageVersionState._sha256Pattern.hasMatch(manifest))) ||
        (!fromPackage &&
            (manifest != null || state != ModelPackageActivationState.activated)) ||
        model is! String ||
        !ModelPackageVersionState._sha256Pattern.hasMatch(model) ||
        size is! int ||
        size < 1 ||
        (modified != null && modified is! int)) {
      corrupt();
    }
    return ModelPackageActivation(
      state: state,
      packageVersion: version,
      manifestSha256: manifest as String?,
      modelSha256: model,
      sizeBytes: size,
      modifiedMs: modified as int?,
    );
  }
}

/// Durable storage for [ModelPackageVersionState] and [ModelPackageActivation]
/// under app-private `files/model-package-state/`, which package cleanup never
/// touches and backups exclude.
///
/// An unreadable file is moved aside and logged, and the policy falls back to
/// the compiled minimum version: the same protection as after clearing app
/// data, which an attacker able to corrupt app-private files could do anyway.
class ModelPackageStateStore {
  ModelPackageStateStore({
    required this.directory,
    required this.modelId,
    required this.fileSystem,
  });

  final Directory directory;
  final String modelId;
  final ModelPackageFileSystem fileSystem;

  File get versionsFile => File('${directory.path}/$modelId.versions.json');
  File get activationFile => File('${directory.path}/$modelId.activation.json');

  Future<ModelPackageVersionState> loadVersions() async {
    final json = await _read(versionsFile);
    if (json == null) return ModelPackageVersionState(modelId: modelId);
    try {
      final state = ModelPackageVersionState.fromJson(json);
      if (state.modelId == modelId) return state;
    } on ModelPackageException {
      // Handled below.
    }
    await _setAside(versionsFile);
    return ModelPackageVersionState(modelId: modelId);
  }

  Future<void> saveVersions(ModelPackageVersionState state) =>
      _write(versionsFile, state.toJson());

  Future<ModelPackageActivation?> loadActivation() async {
    final json = await _read(activationFile);
    if (json == null) return null;
    try {
      return ModelPackageActivation.fromJson(json);
    } on ModelPackageException {
      await _setAside(activationFile);
      return null;
    }
  }

  Future<void> saveActivation(ModelPackageActivation record) =>
      _write(activationFile, record.toJson());

  Future<Object?> _read(File file) async {
    if (!await file.exists()) return null;
    try {
      final bytes = await file.readAsBytes();
      if (bytes.length > 64 * 1024) return const _Unreadable();
      return jsonDecode(utf8.decode(bytes));
    } on FormatException {
      return const _Unreadable();
    }
  }

  Future<void> _write(File file, Map<String, Object?> json) async {
    await directory.create(recursive: true);
    await fileSystem.writeFileDurably(
      file.path,
      Uint8List.fromList(utf8.encode(jsonEncode(json))),
    );
  }

  Future<void> _setAside(File file) async {
    WorkerPipelineLog.failure(
      WorkerPipelineLog.model,
      'model.package.state_unreadable',
      'Model package state was unreadable and was set aside',
      errorCode: 'MODEL_PACKAGE_STATE_CORRUPT',
      attributes: {'file': file.uri.pathSegments.last},
    );
    await file.rename('${file.path}.corrupt');
  }
}

class _Unreadable {
  const _Unreadable();
}
