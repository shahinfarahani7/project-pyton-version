import 'package:edgemint_worker/config/model_package_config.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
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

  test('no production signing key is embedded yet', () {
    expect(ModelPackageConfig.productionTrustedKeys, isEmpty);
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

  test('enabled with a valid URL but no trusted key is a configuration failure', () {
    expect(
      () => ModelPackageConfig.resolve(
        enabled: true,
        baseUrl: 'https://cdn.example.test/gemma-4-e4b-it/v1',
      ),
      _configurationFailure('PACKAGE_TRUST_MISSING'),
    );
  });
}
