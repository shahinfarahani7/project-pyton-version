import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/runtime/model_package_signature.dart';
import 'package:edgemint_worker/runtime/model_package_state.dart';
import 'package:flutter_test/flutter_test.dart';

/// Signatures in `signed/` were made by OpenSSL 3 with throwaway keys
/// (`generate_signed_fixtures.sh`); the private keys were deleted.
const _dir = 'test/fixtures/model_package';

Uint8List _read(String name) => File('$_dir/$name').readAsBytesSync();

Map<String, Object?> _json(String name) =>
    jsonDecode(File('$_dir/$name').readAsStringSync()) as Map<String, Object?>;

Uint8List _hex(String hex) => Uint8List.fromList([
      for (var i = 0; i < hex.length; i += 2)
        int.parse(hex.substring(i, i + 2), radix: 16),
    ]);

void main() {
  late String keyA;
  late String keyB;
  late Uint8List reference;

  setUpAll(() {
    final keys = _json('signed/keys.json');
    keyA = keys['keyA']! as String;
    keyB = keys['keyB']! as String;
    reference = _read('gemma-4-e4b-it-v1.manifest.json');
  });

  ModelPackageVersionState freshState() =>
      ModelPackageVersionState(modelId: ModelPackageIdentity.catalogGeneral.modelId);

  Future<AuthenticatedModelPackage> authenticate(
    Uint8List manifest,
    Uint8List signature, {
    List<String>? keys,
    ModelPackageVersionState? state,
  }) {
    return ModelPackageAuthenticator(
      trust: ModelPackageTrust.fromHex(keys ?? [keyA]),
    ).authenticate(
      manifestBytes: manifest,
      signature: signature,
      identity: ModelPackageIdentity.catalogGeneral,
      versionState: state ?? freshState(),
      minimumPackageVersion: 1,
    );
  }

  Matcher rejectedWith(ModelPackageFailureKind kind, String code) => throwsA(
        isA<ModelPackageException>()
            .having((e) => e.kind, 'kind', kind)
            .having((e) => e.code, 'code', code),
      );

  Matcher securityFailure(String code) =>
      rejectedWith(ModelPackageFailureKind.security, code);

  group('OpenSSL-signed reference manifest', () {
    test('MDL-001 valid signature over the exact reference bytes', () async {
      final result = await authenticate(reference, _read('signed/reference.a.sig'));
      expect(result.trustedKeyIndex, 0);
      expect(result.manifest.chunkCount, 55);
      expect(result.manifestSha256, sha256.convert(reference).toString());
    });

    test('MDL-002 one changed byte is rejected', () async {
      final modified = Uint8List.fromList(reference);
      modified[100] ^= 0x01;
      await expectLater(
        authenticate(modified, _read('signed/reference.a.sig')),
        securityFailure('SIGNATURE_INVALID'),
      );
    });

    test('whitespace-only change is rejected (no normalization)', () async {
      final spaced = Uint8List.fromList([...reference, 0x0a]);
      await expectLater(
        authenticate(spaced, _read('signed/reference.a.sig')),
        securityFailure('SIGNATURE_INVALID'),
      );
      final reindented = Uint8List.fromList(
        utf8.encode(utf8.decode(reference).replaceAll('  ', '\t')),
      );
      await expectLater(
        authenticate(reindented, _read('signed/reference.a.sig')),
        securityFailure('SIGNATURE_INVALID'),
      );
    });

    test('MDL-003 wrong signature is rejected', () async {
      final wrong = Uint8List.fromList(_read('signed/reference.a.sig'));
      wrong[10] ^= 0x80;
      await expectLater(authenticate(reference, wrong), securityFailure('SIGNATURE_INVALID'));
      await expectLater(
        authenticate(reference, _read('signed/identity.a.sig')),
        securityFailure('SIGNATURE_INVALID'),
      );
    });

    test('MDL-004 signature by a key that is not trusted is rejected', () async {
      await expectLater(
        authenticate(reference, _read('signed/reference.b.sig')),
        securityFailure('SIGNATURE_INVALID'),
      );
    });

    test('multiple trusted keys: any listed key verifies', () async {
      final viaB = await authenticate(
        reference,
        _read('signed/reference.b.sig'),
        keys: [keyA, keyB],
      );
      expect(viaB.trustedKeyIndex, 1);
      final viaA = await authenticate(
        reference,
        _read('signed/reference.a.sig'),
        keys: [keyB, keyA],
      );
      expect(viaA.trustedKeyIndex, 1);
    });

    test('a retired key (removed from the list) no longer verifies', () async {
      await expectLater(
        authenticate(reference, _read('signed/reference.a.sig'), keys: [keyB]),
        securityFailure('SIGNATURE_INVALID'),
      );
    });

    test('signature length must be exactly 64 bytes', () async {
      final sig = _read('signed/reference.a.sig');
      for (final bad in [
        Uint8List(0),
        Uint8List.sublistView(sig, 0, 63),
        Uint8List.fromList([...sig, 0]),
      ]) {
        await expectLater(authenticate(reference, bad), securityFailure('SIGNATURE_LENGTH'));
      }
    });

    test('oversized manifest is rejected before signature work', () async {
      final oversized = Uint8List(512 * 1024 + 1);
      await expectLater(
        authenticate(oversized, Uint8List(3)),
        securityFailure('MANIFEST_SIZE'),
      );
      await expectLater(authenticate(Uint8List(0), _read('signed/reference.a.sig')),
          securityFailure('MANIFEST_SIZE'));
    });
  });

  group('validly signed but unacceptable manifests', () {
    test('malformed JSON', () async {
      await expectLater(
        authenticate(_read('signed/malformed.json'), _read('signed/malformed.a.sig')),
        securityFailure('MANIFEST_NOT_JSON'),
      );
    });

    test('duplicate field with an identical value', () async {
      await expectLater(
        authenticate(
          _read('signed/duplicate-identical.json'),
          _read('signed/duplicate-identical.a.sig'),
        ),
        securityFailure('MANIFEST_DUPLICATE_KEY'),
      );
    });

    test('duplicate field spelled with a Unicode escape', () async {
      await expectLater(
        authenticate(
          _read('signed/duplicate-escaped.json'),
          _read('signed/duplicate-escaped.a.sig'),
        ),
        securityFailure('MANIFEST_DUPLICATE_KEY'),
      );
    });

    test('unexpected model identity', () async {
      await expectLater(
        authenticate(_read('signed/identity.json'), _read('signed/identity.a.sig')),
        securityFailure('IDENTITY_MISMATCH'),
      );
    });

    test('MDL-005 unsupported schema', () async {
      await expectLater(
        authenticate(_read('signed/schema.json'), _read('signed/schema.a.sig')),
        securityFailure('UNSUPPORTED_SCHEMA'),
      );
    });

    test('version policy runs after authentication', () async {
      final activated = freshState().recordActivation(
        ModelPackageManifest.parse(reference),
        'f' * 64,
        minimumPackageVersion: 1,
      );
      await expectLater(
        authenticate(reference, _read('signed/reference.a.sig'), state: activated),
        securityFailure('VERSION_DIGEST_CONFLICT'),
      );
    });
  });

  group('trust configuration', () {
    test('empty trust list is a configuration failure', () {
      expect(
        () => ModelPackageTrust.fromHex(const []),
        throwsA(isA<ModelPackageException>()
            .having((e) => e.kind, 'kind', ModelPackageFailureKind.configuration)
            .having((e) => e.code, 'code', 'PACKAGE_TRUST_MISSING')),
      );
    });

    test('malformed public keys are rejected', () {
      for (final bad in [
        '',
        'abc',
        keyA.substring(2),
        '${keyA}00',
        keyA.toUpperCase(),
        'zz${keyA.substring(2)}',
      ]) {
        expect(
          () => ModelPackageTrust.fromHex([bad]),
          throwsA(isA<ModelPackageException>()
              .having((e) => e.code, 'code', 'TRUST_KEY_MALFORMED')),
          reason: bad,
        );
      }
      expect(
        () => ModelPackageTrust.fromHex([keyA, keyB, keyA, keyB]),
        throwsA(isA<ModelPackageException>()
            .having((e) => e.code, 'code', 'TRUST_TOO_MANY_KEYS')),
      );
    });

    test('a 32-byte key that is not a curve point never verifies', () async {
      // y = p (non-canonical) cannot be decoded.
      final notAPoint = 'ed${'f' * 60}7f';
      final result = await authenticate(
        reference,
        _read('signed/reference.a.sig'),
        keys: [notAPoint, keyA],
      );
      expect(result.trustedKeyIndex, 1);
      expect(
        await ModelPackageAuthenticator.verifyEd25519(
          message: reference,
          signature: _read('signed/reference.a.sig'),
          publicKey: _hex(notAPoint),
        ),
        isFalse,
      );
    });
  });

  group('RFC 8032 section 7.1 vectors', () {
    final vectors = (_json('vectors/rfc8032_ed25519.json')['vectors']! as List)
        .cast<Map<String, Object?>>();

    test('all five pure Ed25519 vectors are present', () {
      expect(vectors.map((v) => v['name']), [
        'TEST 1',
        'TEST 2',
        'TEST 3',
        'TEST 1024',
        'TEST SHA(abc)',
      ]);
    });

    for (final vector in vectors) {
      test('${vector['name']} verifies and rejects a flipped bit', () async {
        final message = _hex(vector['message']! as String);
        final signature = _hex(vector['signature']! as String);
        final publicKey = _hex(vector['publicKey']! as String);
        expect(
          await ModelPackageAuthenticator.verifyEd25519(
            message: message,
            signature: signature,
            publicKey: publicKey,
          ),
          isTrue,
        );
        final flipped = Uint8List.fromList(signature)..[63] ^= 0x01;
        expect(
          await ModelPackageAuthenticator.verifyEd25519(
            message: message,
            signature: flipped,
            publicKey: publicKey,
          ),
          isFalse,
        );
      });
    }
  });

  group('Wycheproof ed25519_test.json', () {
    // C2SP/wycheproof testvectors_v1/ed25519_test.json at commit
    // a3d5d1423f2592d6646836a45a21a1b209da9f4d.
    test('valid vectors verify, invalid vectors are rejected', () async {
      final suite = _json('vectors/wycheproof_ed25519_test.json');
      expect(suite['algorithm'], 'EDDSA');
      final counts = <String, int>{};
      final failures = <String>[];
      final acceptableAccepted = <int>[];
      for (final group in (suite['testGroups']! as List).cast<Map<String, Object?>>()) {
        final key = group['publicKey']! as Map<String, Object?>;
        expect(key['curve'], 'edwards25519');
        final publicKey = _hex(key['pk']! as String);
        for (final t in (group['tests']! as List).cast<Map<String, Object?>>()) {
          final result = t['result']! as String;
          counts[result] = (counts[result] ?? 0) + 1;
          final verified = await ModelPackageAuthenticator.verifyEd25519(
            message: _hex(t['msg']! as String),
            signature: _hex(t['sig']! as String),
            publicKey: publicKey,
          );
          final id = t['tcId']! as int;
          if (result == 'valid' && !verified) failures.add('tcId $id valid but rejected');
          if (result == 'invalid' && verified) failures.add('tcId $id invalid but accepted');
          if (result == 'acceptable' && verified) acceptableAccepted.add(id);
        }
      }
      expect(failures, isEmpty);
      expect(counts, {'valid': 117, 'invalid': 64, 'acceptable': 29});
      // Recorded, not asserted as policy: which "acceptable" (small or mixed
      // order key) cases this cofactorless verifier accepts.
      printOnFailure('acceptable accepted: $acceptableAccepted');
      // ignore: avoid_print
      print('Wycheproof: ${counts['valid']} valid, ${counts['invalid']} invalid, '
          '${counts['acceptable']} acceptable (${acceptableAccepted.length} accepted)');
    });
  });
}
