import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/runtime/model_package_state.dart';
import 'package:flutter_test/flutter_test.dart';

const _modelId = 'gemma-4-e4b-it';
final _digestA = 'a' * 64;
final _digestB = 'b' * 64;

ModelPackageManifest _manifest(int version, {String modelId = _modelId}) {
  final text = File('test/fixtures/model_package/gemma-4-e4b-it-v1.manifest.json')
      .readAsStringSync()
      .replaceFirst('"packageVersion": "1"', '"packageVersion": "$version"')
      .replaceFirst('"modelId": "$_modelId"', '"modelId": "$modelId"');
  return ModelPackageManifest.parse(Uint8List.fromList(utf8.encode(text)));
}

Matcher _rejected(String code) => throwsA(
      isA<ModelPackageException>()
          .having((e) => e.kind, 'kind', ModelPackageFailureKind.security)
          .having((e) => e.code, 'code', code),
    );

void main() {
  final fresh = ModelPackageVersionState(modelId: _modelId);

  void allowed(ModelPackageVersionState state, int version, String digest, {int minimum = 1}) {
    state.requireInstallable(_manifest(version), digest, minimumPackageVersion: minimum);
  }

  test('fresh state accepts the minimum version and above', () {
    allowed(fresh, 1, _digestA);
    allowed(fresh, 7, _digestA);
  });

  test('MDL-033 versions below the trusted minimum are rejected', () {
    expect(
      () => fresh.requireInstallable(_manifest(1), _digestA, minimumPackageVersion: 2),
      _rejected('ROLLBACK_REJECTED'),
    );
  });

  test('versions compare numerically, not as text', () {
    final at9 = fresh.recordActivation(_manifest(9), _digestA, minimumPackageVersion: 1);
    allowed(at9, 10, _digestB);
    allowed(at9, 100, _digestB);
    expect(
      () => at9.requireInstallable(_manifest(8), _digestB, minimumPackageVersion: 1),
      _rejected('ROLLBACK_REJECTED'),
    );
  });

  test('authenticating or failing an install does not advance the state', () {
    allowed(fresh, 5, _digestA);
    expect(fresh.highestActivatedVersion, 0);
    // A later retry of the same package, or a lower one, is still allowed.
    allowed(fresh, 5, _digestA);
    allowed(fresh, 2, _digestB);
  });

  test('only activation advances the floor and binds the digest', () {
    final at3 = fresh.recordActivation(_manifest(3), _digestA, minimumPackageVersion: 1);
    expect(at3.highestActivatedVersion, 3);
    expect(at3.manifestSha256ByVersion, {3: _digestA});
    expect(
      () => at3.requireInstallable(_manifest(2), _digestA, minimumPackageVersion: 1),
      _rejected('ROLLBACK_REJECTED'),
    );
  });

  test('the same activated version with a different manifest is rejected', () {
    final at3 = fresh.recordActivation(_manifest(3), _digestA, minimumPackageVersion: 1);
    expect(
      () => at3.requireInstallable(_manifest(3), _digestB, minimumPackageVersion: 1),
      _rejected('VERSION_DIGEST_CONFLICT'),
    );
    expect(
      () => at3.recordActivation(_manifest(3), _digestB, minimumPackageVersion: 1),
      _rejected('VERSION_DIGEST_CONFLICT'),
    );
  });

  test('re-installing the activated package is allowed', () {
    final at3 = fresh.recordActivation(_manifest(3), _digestA, minimumPackageVersion: 1);
    allowed(at3, 3, _digestA);
    final again = at3.recordActivation(_manifest(3), _digestA, minimumPackageVersion: 1);
    expect(again.manifestSha256ByVersion, {3: _digestA});
  });

  test('a version is immutable before activation too', () {
    final attempted = fresh.recordAttempt(_manifest(5), _digestA, minimumPackageVersion: 1);
    expect(attempted.highestActivatedVersion, 0, reason: 'an attempt never raises the floor');
    allowed(attempted, 5, _digestA);
    allowed(attempted, 2, _digestB);
    expect(
      () => attempted.requireInstallable(_manifest(5), _digestB, minimumPackageVersion: 1),
      _rejected('VERSION_DIGEST_CONFLICT'),
    );
    final activated = attempted.recordActivation(_manifest(6), _digestB, minimumPackageVersion: 1);
    expect(activated.manifestSha256ByVersion, {6: _digestB});
  });

  test('the bound history is capped at the newest versions', () {
    var state = fresh;
    for (var v = 1; v <= 20; v++) {
      state = state.recordAttempt(_manifest(v), _digestA, minimumPackageVersion: 1);
    }
    expect(state.manifestSha256ByVersion.keys.toList()..sort(), [for (var v = 5; v <= 20; v++) v]);
    expect(
      () => ModelPackageVersionState.fromJson(jsonDecode(jsonEncode(state.toJson()))),
      returnsNormally,
    );
  });

  test('state for one model does not authorize another', () {
    expect(
      () => fresh.requireInstallable(
        _manifest(1, modelId: 'other-model'),
        _digestA,
        minimumPackageVersion: 1,
      ),
      _rejected('VERSION_STATE_MODEL_MISMATCH'),
    );
  });

  test('state survives a JSON round trip and rejects corruption', () {
    final state = fresh
        .recordActivation(_manifest(2), _digestA, minimumPackageVersion: 1)
        .recordActivation(_manifest(4), _digestB, minimumPackageVersion: 1);
    final restored = ModelPackageVersionState.fromJson(
      jsonDecode(jsonEncode(state.toJson())),
    );
    expect(restored.modelId, _modelId);
    expect(restored.highestActivatedVersion, 4);
    // Versions below the floor are rejected anyway, so they are not kept.
    expect(restored.manifestSha256ByVersion, {4: _digestB});

    for (final mutate in <void Function(Map<String, Object?>)>[
      (j) => j['schemaVersion'] = 2,
      (j) => j['highestActivatedVersion'] = 3,
      (j) => j['highestActivatedVersion'] = -1,
      (j) => j['modelId'] = '',
      (j) => j['extra'] = 1,
      (j) => (j['manifestSha256ByVersion']! as Map)['01'] = _digestA,
      (j) => (j['manifestSha256ByVersion']! as Map)['2'] = _digestA,
      (j) => j['manifestSha256ByVersion'] = {
            for (var v = 4; v < 21; v++) '$v': _digestB,
          },
      (j) => (j['manifestSha256ByVersion']! as Map)['2'] = 'x',
    ]) {
      final json = jsonDecode(jsonEncode(state.toJson())) as Map<String, Object?>;
      mutate(json);
      expect(
        () => ModelPackageVersionState.fromJson(json),
        throwsA(isA<ModelPackageException>()
            .having((e) => e.code, 'code', 'VERSION_STATE_CORRUPT')),
      );
    }
  });
}
