import '../models/model_package_manifest.dart';

/// Durable progress of one package install: chunks before [nextChunkIndex]
/// are decoded, hash-checked and synced in the temporary model file, which
/// holds exactly [committedOffset] valid bytes. It is written only after the
/// decoded bytes are synced, and the compressed chunk is deleted only after
/// it is written.
class ModelPackageCheckpoint {
  const ModelPackageCheckpoint({
    required this.modelId,
    required this.packageVersion,
    required this.manifestSha256,
    required this.nextChunkIndex,
    required this.committedOffset,
  });

  static const schemaVersion = 1;

  final String modelId;
  final int packageVersion;
  final String manifestSha256;
  final int nextChunkIndex;
  final int committedOffset;

  factory ModelPackageCheckpoint.start(
    ModelPackageManifest manifest,
    String manifestSha256,
  ) =>
      ModelPackageCheckpoint(
        modelId: manifest.modelId,
        packageVersion: manifest.packageVersion,
        manifestSha256: manifestSha256,
        nextChunkIndex: 0,
        committedOffset: 0,
      );

  ModelPackageCheckpoint advance(ModelPackageChunk chunk) => ModelPackageCheckpoint(
        modelId: modelId,
        packageVersion: packageVersion,
        manifestSha256: manifestSha256,
        nextChunkIndex: chunk.index + 1,
        committedOffset: chunk.end,
      );

  /// True when this checkpoint belongs to exactly this authenticated
  /// manifest and its offset agrees with the chunk table.
  bool belongsTo(ModelPackageManifest manifest, String sha256) {
    if (modelId != manifest.modelId ||
        packageVersion != manifest.packageVersion ||
        manifestSha256 != sha256 ||
        nextChunkIndex < 0 ||
        nextChunkIndex > manifest.chunkCount) {
      return false;
    }
    final expectedOffset = nextChunkIndex == manifest.chunkCount
        ? manifest.originalSize
        : manifest.chunks[nextChunkIndex].offset;
    return committedOffset == expectedOffset;
  }

  Map<String, Object?> toJson() => {
        'schemaVersion': schemaVersion,
        'modelId': modelId,
        'packageVersion': packageVersion,
        'manifestSha256': manifestSha256,
        'nextChunkIndex': nextChunkIndex,
        'committedOffset': committedOffset,
      };

  /// Returns null for anything that is not a well-formed checkpoint.
  static ModelPackageCheckpoint? tryParse(Object? json) {
    if (json is! Map<String, Object?> ||
        json.length != 6 ||
        json['schemaVersion'] != schemaVersion) {
      return null;
    }
    final modelId = json['modelId'];
    final version = json['packageVersion'];
    final sha = json['manifestSha256'];
    final next = json['nextChunkIndex'];
    final offset = json['committedOffset'];
    if (modelId is! String ||
        version is! int ||
        sha is! String ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(sha) ||
        next is! int ||
        offset is! int ||
        next < 0 ||
        offset < 0) {
      return null;
    }
    return ModelPackageCheckpoint(
      modelId: modelId,
      packageVersion: version,
      manifestSha256: sha,
      nextChunkIndex: next,
      committedOffset: offset,
    );
  }
}
