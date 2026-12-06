import 'dart:typed_data';

import 'package:crypto/crypto.dart' as crypto;
import 'package:cryptography/cryptography.dart';
import 'package:cryptography/dart.dart';

import '../models/model_package_manifest.dart';
import 'model_package_state.dart';

/// Independently trusted raw Ed25519 public keys (32 bytes each). Never built
/// from anything the distribution server sends.
class ModelPackageTrust {
  ModelPackageTrust._(this.keys);

  static const publicKeyLength = 32;
  static const maxKeys = 3;

  final List<Uint8List> keys;

  factory ModelPackageTrust.fromHex(List<String> hexKeys) {
    if (hexKeys.isEmpty) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'PACKAGE_TRUST_MISSING',
        'No trusted model package signing key is configured',
      );
    }
    if (hexKeys.length > maxKeys) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'TRUST_TOO_MANY_KEYS',
        'At most $maxKeys trusted model package keys are allowed',
      );
    }
    final keys = <Uint8List>[];
    for (final hex in hexKeys) {
      final key = _decodeHex(hex);
      if (key == null || key.length != publicKeyLength) {
        throw const ModelPackageException(
          ModelPackageFailureKind.configuration,
          'TRUST_KEY_MALFORMED',
          'A trusted key is not 32 bytes of lowercase hex',
        );
      }
      keys.add(key);
    }
    return ModelPackageTrust._(List.unmodifiable(keys));
  }

  static Uint8List? _decodeHex(String hex) {
    if (hex.length.isOdd) return null;
    final out = Uint8List(hex.length ~/ 2);
    for (var i = 0; i < out.length; i++) {
      final high = _nibble(hex.codeUnitAt(2 * i));
      final low = _nibble(hex.codeUnitAt(2 * i + 1));
      if (high < 0 || low < 0) return null;
      out[i] = high << 4 | low;
    }
    return out;
  }

  static int _nibble(int c) {
    if (c >= 0x30 && c <= 0x39) return c - 0x30;
    if (c >= 0x61 && c <= 0x66) return c - 0x61 + 10;
    return -1;
  }
}

class AuthenticatedModelPackage {
  const AuthenticatedModelPackage({
    required this.manifest,
    required this.manifestSha256,
    required this.trustedKeyIndex,
  });

  final ModelPackageManifest manifest;

  /// SHA-256 of the exact signed manifest bytes, used for anti-rollback.
  final String manifestSha256;
  final int trustedKeyIndex;
}

/// Authenticates a detached Ed25519 (pure, RFC 8032) manifest signature, then
/// parses and checks the manifest. Nothing from the manifest is read before
/// the signature over its exact bytes has verified.
class ModelPackageAuthenticator {
  const ModelPackageAuthenticator({
    required this.trust,
    this.policy = ModelPackagePolicy.standard,
  });

  static const signatureLength = 64;

  // Explicit pure-Dart implementations so no platform plugin or global
  // Cryptography.instance override can replace the verifier.
  static final _ed25519 = DartEd25519(sha512: const DartSha512());

  final ModelPackageTrust trust;
  final ModelPackagePolicy policy;

  Future<AuthenticatedModelPackage> authenticate({
    required Uint8List manifestBytes,
    required Uint8List signature,
    required ModelPackageIdentity identity,
    required ModelPackageVersionState versionState,
    required int minimumPackageVersion,
  }) async {
    if (manifestBytes.isEmpty || manifestBytes.length > policy.maxManifestBytes) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'MANIFEST_SIZE',
        'Manifest is empty or larger than ${policy.maxManifestBytes} bytes',
      );
    }
    if (signature.length != signatureLength) {
      throw ModelPackageException(
        ModelPackageFailureKind.security,
        'SIGNATURE_LENGTH',
        'Signature is ${signature.length} bytes, expected $signatureLength',
      );
    }
    if (trust.keys.isEmpty) {
      throw const ModelPackageException(
        ModelPackageFailureKind.configuration,
        'PACKAGE_TRUST_MISSING',
        'No trusted model package signing key is configured',
      );
    }
    var trustedKeyIndex = -1;
    for (var i = 0; i < trust.keys.length; i++) {
      if (await verifyEd25519(
        message: manifestBytes,
        signature: signature,
        publicKey: trust.keys[i],
      )) {
        trustedKeyIndex = i;
        break;
      }
    }
    if (trustedKeyIndex < 0) {
      throw const ModelPackageException(
        ModelPackageFailureKind.security,
        'SIGNATURE_INVALID',
        'Manifest signature does not verify under any trusted key',
      );
    }

    final manifest = ModelPackageManifest.parse(manifestBytes, policy: policy);
    manifest.requireIdentity(identity);
    final manifestSha256 = crypto.sha256.convert(manifestBytes).toString();
    versionState.requireInstallable(
      manifest,
      manifestSha256,
      minimumPackageVersion: minimumPackageVersion,
    );
    return AuthenticatedModelPackage(
      manifest: manifest,
      manifestSha256: manifestSha256,
      trustedKeyIndex: trustedKeyIndex,
    );
  }

  /// True only when [signature] is a valid Ed25519 signature of [message]
  /// under [publicKey]. Any malformed input or library error is `false`.
  static Future<bool> verifyEd25519({
    required List<int> message,
    required List<int> signature,
    required List<int> publicKey,
  }) async {
    if (signature.length != signatureLength ||
        publicKey.length != ModelPackageTrust.publicKeyLength) {
      return false;
    }
    try {
      return await _ed25519.verify(
        message,
        signature: Signature(
          List<int>.unmodifiable(signature),
          publicKey: SimplePublicKey(
            List<int>.unmodifiable(publicKey),
            type: KeyPairType.ed25519,
          ),
        ),
      );
    } on Object {
      return false;
    }
  }
}
