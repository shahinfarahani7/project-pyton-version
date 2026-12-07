import '../models/model_package_manifest.dart';
import '../runtime/model_package_signature.dart';

class ModelPackageSettings {
  const ModelPackageSettings({
    required this.baseUrl,
    required this.trust,
    required this.minimumPackageVersion,
  });

  /// HTTPS directory that holds `manifest.json`, `manifest.sig` and the
  /// chunk files of one package version; always ends with `/`.
  final Uri baseUrl;
  final ModelPackageTrust trust;
  final int minimumPackageVersion;
}

/// Signed chunked model package delivery. Off unless the build sets
/// `WORKER_MODEL_PACKAGE_ENABLED=true`; when off, the existing single-file
/// download is used unchanged.
abstract final class ModelPackageConfig {
  static const enabledFromEnvironment = bool.fromEnvironment(
    'WORKER_MODEL_PACKAGE_ENABLED',
  );

  static const baseUrlFromEnvironment = String.fromEnvironment(
    'WORKER_MODEL_PACKAGE_BASE_URL',
  );

  /// Raw 32-byte Ed25519 public keys (lowercase hex) of the production
  /// package signer. There is deliberately no build-time or runtime way to
  /// add keys; keep the previous key listed while rotating.
  static const List<String> productionTrustedKeys = <String>[
    '33be4999f7b8709a6d68743d6136f21a8b5f97b8c6a6de8a0b2d483f3fca1862',
  ];

  static const minimumPackageVersion = 1;

  static ModelPackageSettings? fromEnvironment() => resolve(
        enabled: enabledFromEnvironment,
        baseUrl: baseUrlFromEnvironment,
      );

  /// Returns null when the package path is disabled. When enabled, returns
  /// complete settings or throws a configuration [ModelPackageException].
  static ModelPackageSettings? resolve({
    required bool enabled,
    required String baseUrl,
  }) {
    if (!enabled) return null;
    return ModelPackageSettings(
      baseUrl: _baseUrl(baseUrl),
      trust: ModelPackageTrust.fromHex(productionTrustedKeys),
      minimumPackageVersion: minimumPackageVersion,
    );
  }

  static Uri _baseUrl(String value) {
    if (value.isEmpty) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'PACKAGE_URL_MISSING',
        'WORKER_MODEL_PACKAGE_BASE_URL is not set',
      );
    }
    final uri = Uri.tryParse(value);
    if (uri == null ||
        uri.scheme != 'https' ||
        uri.host.isEmpty ||
        uri.userInfo.isNotEmpty ||
        uri.hasQuery ||
        uri.hasFragment) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'PACKAGE_URL_INVALID',
        'The model package URL must be a plain https URL',
      );
    }
    return uri.path.endsWith('/') ? uri : uri.replace(path: '${uri.path}/');
  }
}
