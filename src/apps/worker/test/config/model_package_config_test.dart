import 'dart:io';
import 'dart:typed_data';

import 'package:edgemint_worker/config/model_package_config.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/runtime/model_package_signature.dart';
import 'package:edgemint_worker/runtime/model_package_state.dart';
import 'package:flutter_test/flutter_test.dart';

Matcher _configurationFailure(String code) => throwsA(
      isA<ModelPackageException>()
          .having((e) => e.kind, 'kind', ModelPackageFailureKind.configuration)
          .having((e) => e.code, 'code', code),
    );

void main() {
  test('the package path is disabled by default', () {
    expect(ModelPackageConfig.enabledFromEnvironment, isFalse);
    expect(ModelPackageConfig.fromEnvironment(), isNull);
  });

  test('disabled resolves to null whatever the URL', () {
    expect(ModelPackageConfig.resolve(enabled: false, baseUrl: ''), isNull);
    expect(
      ModelPackageConfig.resolve(enabled: false, baseUrl: 'http://bad'),
      isNull,
    );
  });

  test('exactly one well-formed production signing key is embedded', () {
    expect(ModelPackageConfig.productionTrustedKeys, [
      '33be4999f7b8709a6d68743d6136f21a8b5f97b8c6a6de8a0b2d483f3fca1862',
    ]);
    expect(
      ModelPackageTrust.fromHex(ModelPackageConfig.productionTrustedKeys)
          .keys
          .single,
      hasLength(ModelPackageTrust.publicKeyLength),
    );
  });

  group('published v1 package signature', () {
    final manifest = File(
      'test/fixtures/model_package/gemma-4-e4b-it-v1.manifest.json',
    ).readAsBytesSync();
    final signature = File(
      'test/fixtures/model_package/production/gemma-4-e4b-it-v1.manifest.sig',
    ).readAsBytesSync();

    Future<AuthenticatedModelPackage> authenticate(Uint8List bytes) =>
        ModelPackageAuthenticator(
          trust: ModelPackageTrust.fromHex(
            ModelPackageConfig.productionTrustedKeys,
          ),
        ).authenticate(
          manifestBytes: bytes,
          signature: signature,
          identity: ModelPackageIdentity.catalogGeneral,
          versionState: ModelPackageVersionState(
            modelId: ModelPackageIdentity.catalogGeneral.modelId,
          ),
          minimumPackageVersion: ModelPackageConfig.minimumPackageVersion,
        );

    test('verifies under the embedded production key', () async {
      final result = await authenticate(manifest);
      expect(result.trustedKeyIndex, 0);
      expect(result.manifest.packageVersion, 1);
      expect(result.manifest.chunkCount, 55);
    });

    test('rejects the published signature over one changed byte', () async {
      final modified = Uint8List.fromList(manifest);
      modified[100] ^= 0x01;
      await expectLater(
        authenticate(modified),
        throwsA(
          isA<ModelPackageException>()
              .having((e) => e.kind, 'kind', ModelPackageFailureKind.security)
              .having((e) => e.code, 'code', 'SIGNATURE_INVALID'),
        ),
      );
    });
  });

  test('enabled without a URL is a configuration failure', () {
    expect(
      () => ModelPackageConfig.resolve(enabled: true, baseUrl: ''),
      _configurationFailure('PACKAGE_URL_MISSING'),
    );
  });

  test('enabled with a non-https or unsafe URL is a configuration failure', () {
    for (final url in [
      'http://cdn.example.test/gemma-4-e4b-it/v1/',
      'ftp://cdn.example.test/v1/',
      'https:///v1/',
      'https://user:pass@cdn.example.test/v1/',
      'https://cdn.example.test/v1/?token=x',
      'https://cdn.example.test/v1/#x',
      'not a url',
    ]) {
      expect(
        () => ModelPackageConfig.resolve(enabled: true, baseUrl: url),
        _configurationFailure('PACKAGE_URL_INVALID'),
        reason: url,
      );
    }
  });

  test('enabled with a valid URL resolves with the production key', () {
    final settings = ModelPackageConfig.resolve(
      enabled: true,
      baseUrl: 'https://cdn.example.test/gemma-4-e4b-it/v1',
    )!;
    expect(
      settings.baseUrl.toString(),
      'https://cdn.example.test/gemma-4-e4b-it/v1/',
    );
    expect(settings.trust.keys, hasLength(1));
    expect(settings.minimumPackageVersion, 1);
  });

  test('an empty trusted key list is a configuration failure', () {
    expect(
      () => ModelPackageTrust.fromHex(const <String>[]),
      _configurationFailure('PACKAGE_TRUST_MISSING'),
    );
  });
}
