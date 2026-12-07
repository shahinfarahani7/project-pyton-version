import 'dart:async';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/runtime/resumable_model_download.dart';
import 'package:edgemint_worker/runtime/runtime_exceptions.dart';
import 'package:test/test.dart';

/// [ResumableTransferPolicy.packageChunk] over a loopback server. Plain http
/// is allowed here only through `copyWith(requireHttps: false)`; the https
/// requirement itself is tested separately.
void main() {
  final bytes = List<int>.generate(40000, (i) => (i * 7) % 253);
  final digest = sha256.convert(bytes).toString();
  final policy = ResumableTransferPolicy.packageChunk.copyWith(requireHttps: false);
  late Directory directory;
  late List<Map<String, String?>> requests;

  setUp(() async {
    directory = await Directory.systemTemp.createTemp('package-chunk-test-');
    requests = [];
  });
  tearDown(() async => directory.delete(recursive: true));

  File partial() => File('${directory.path}/$digest/chunk-000.zst.part');
  File etagFile() => File('${partial().path}.etag');
  File ready() => File('${directory.path}/$digest/chunk-000.zst');

  ResumableModelDownload downloader({
    int attempts = 1,
    ResumableTransferPolicy? with_,
    List<int>? expected,
  }) =>
      ResumableModelDownload(
        directory: directory,
        fileName: 'chunk-000.zst',
        expectedBytes: (expected ?? bytes).length,
        expectedSha256: sha256.convert(expected ?? bytes).toString(),
        maxAttempts: attempts,
        retryDelay: Duration.zero,
        policy: with_ ?? policy,
      );

  Future<Uri> serve(Future<void> Function(HttpRequest) handler) async {
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(() => server.close(force: true));
    server.listen((request) async {
      requests.add({
        'range': request.headers.value(HttpHeaders.rangeHeader),
        'ifRange': request.headers.value(HttpHeaders.ifRangeHeader),
      });
      await handler(request);
    });
    return Uri.parse('http://127.0.0.1:${server.port}/v1/chunk-000.zst');
  }

  int? rangeStart(HttpRequest request) {
    final range = request.headers.value(HttpHeaders.rangeHeader);
    return range == null ? null : int.parse(range.substring(6).split('-').first);
  }

  Future<void> respond(
    HttpRequest request, {
    String etag = '"v1"',
    bool honourRange = true,
    int? contentRangeStart,
    int? contentRangeTotal,
    int? stopAfter,
    List<int>? extra,
  }) async {
    final start = honourRange ? (rangeStart(request) ?? 0) : 0;
    final partialResponse = honourRange && rangeStart(request) != null;
    request.response.statusCode = partialResponse ? 206 : 200;
    request.response.headers.set('ETag', etag);
    if (partialResponse) {
      request.response.headers.set(
        'Content-Range',
        'bytes ${contentRangeStart ?? start}-${bytes.length - 1}/'
            '${contentRangeTotal ?? bytes.length}',
      );
    }
    final body = [...bytes.sublist(start, stopAfter ?? bytes.length), ...?extra];
    if (stopAfter == null && extra == null) {
      request.response.contentLength = body.length;
    }
    request.response.add(body);
    await request.response.close();
  }

  Future<void> seed(int length, {String? etag}) async {
    await partial().parent.create(recursive: true);
    await partial().writeAsBytes(bytes.sublist(0, length), flush: true);
    if (etag != null) await etagFile().writeAsString(etag);
  }

  Matcher failure(ModelPackageFailureKind kind, String code) => throwsA(
        isA<ModelPackageException>()
            .having((e) => e.kind, 'kind', kind)
            .having((e) => e.code, 'code', code),
      );

  Future<File> run(Uri url, {ResumableModelDownload? with_, List<int>? seen}) =>
      (with_ ?? downloader()).download(
        url: url,
        onProgress: (_) {},
        onBytes: seen?.add,
      );

  test('fresh transfer stores a strong ETag only while partial', () async {
    final url = await serve((r) => respond(r));
    final file = await run(url);
    expect(await file.readAsBytes(), bytes);
    expect(file.path, ready().path);
    expect(await etagFile().exists(), isFalse);
  });

  test('MDL-014 206 resume continues at the saved byte with If-Range', () async {
    await seed(12345, etag: '"v1"');
    final url = await serve((r) => respond(r));
    final seen = <int>[];
    final file = await run(url, seen: seen);
    expect(await file.readAsBytes(), bytes);
    expect(requests.single['range'], 'bytes=12345-');
    expect(requests.single['ifRange'], '"v1"');
    expect(seen.first, 12345);
    expect(seen.last, bytes.length);
  });

  test('resumed prefix is hashed: a corrupted saved byte fails integrity', () async {
    await partial().parent.create(recursive: true);
    await partial().writeAsBytes(
      List<int>.from(bytes.sublist(0, 12345))..[100] ^= 0xff,
      flush: true,
    );
    final url = await serve((r) => respond(r));
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.integrity, 'CHUNK_SHA256_MISMATCH'),
    );
    expect(await partial().exists(), isFalse);
    expect(directory.listSync(recursive: true).whereType<File>(), isEmpty);
  });

  test('MDL-016 wrong Content-Range start, end or total is rejected', () async {
    for (final handler in <Future<void> Function(HttpRequest)>[
      (r) => respond(r, contentRangeStart: 0),
      (r) => respond(r, contentRangeTotal: bytes.length + 1),
    ]) {
      requests.clear();
      await seed(1000);
      final url = await serve(handler);
      await expectLater(
        run(url),
        failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_RANGE'),
      );
      expect(await partial().length(), 1000, reason: 'saved bytes kept');
    }
    await seed(1000);
    final badEnd = await serve((r) async {
      r.response.statusCode = 206;
      r.response.headers.set('Content-Range', 'bytes 1000-${bytes.length}/${bytes.length}');
      r.response.add(bytes.sublist(1000));
      await r.response.close();
    });
    await expectLater(
      run(badEnd),
      failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_RANGE'),
    );
  });

  test('206 to a request without Range is rejected', () async {
    final url = await serve((r) async {
      r.response.statusCode = 206;
      r.response.headers.set('Content-Range', 'bytes 0-${bytes.length - 1}/${bytes.length}');
      r.response.add(bytes);
      await r.response.close();
    });
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_RANGE'),
    );
  });

  test('MDL-015 200 to a Range request restarts the chunk from byte 0', () async {
    await seed(20000, etag: '"v1"');
    final url = await serve((r) => respond(r, honourRange: false));
    final file = await run(url);
    expect(await file.readAsBytes(), bytes);
    expect(requests.single['range'], 'bytes=20000-');
  });

  test('changed strong ETag on a 206 restarts instead of splicing', () async {
    await seed(20000, etag: '"v1"');
    final url = await serve((r) => respond(r, etag: '"v2"'));
    final file = await run(url, with_: downloader(attempts: 2));
    expect(await file.readAsBytes(), bytes);
    expect(requests.map((r) => r['range']), ['bytes=20000-', null]);
  });

  test('a weak ETag is never stored or sent', () async {
    final first = await serve((r) => respond(r, etag: 'W/"weak"', stopAfter: 9000));
    await expectLater(run(first), throwsA(isA<HttpException>()));
    expect(await etagFile().exists(), isFalse);
    final second = await serve((r) => respond(r, etag: 'W/"weak"'));
    await run(second);
    expect(requests.last['ifRange'], isNull);
  });

  test('HTTP 416 discards the saved bytes and restarts', () async {
    await seed(30000);
    final url = await serve((r) async {
      if (rangeStart(r) != null) {
        r.response.statusCode = 416;
        r.response.headers.set('Content-Range', 'bytes */${bytes.length}');
        await r.response.close();
        return;
      }
      await respond(r);
    });
    final file = await run(url, with_: downloader(attempts: 2));
    expect(await file.readAsBytes(), bytes);
    expect(requests.map((r) => r['range']), ['bytes=30000-', null]);
  });

  test('MDL-022 a complete cached chunk is verified and reused without a request', () async {
    await ready().parent.create(recursive: true);
    await ready().writeAsBytes(bytes);
    final url = await serve((r) => respond(r));
    expect(await (await run(url)).readAsBytes(), bytes);
    expect(requests, isEmpty);
  });

  test('missing Content-Length is accepted when the body is exact', () async {
    final url = await serve((r) async {
      r.response.statusCode = 200;
      r.response.add(bytes);
      await r.response.close();
    });
    expect(await (await run(url)).readAsBytes(), bytes);
  });

  test('MDL-012 short body keeps the bytes and resumes on retry', () async {
    var calls = 0;
    final url = await serve((r) async {
      calls++;
      await respond(r, stopAfter: calls == 1 ? 15000 : null);
    });
    final file = await run(url, with_: downloader(attempts: 3));
    expect(await file.readAsBytes(), bytes);
    expect(requests.map((r) => r['range']), [null, 'bytes=15000-']);
  });

  test('oversized body is rejected', () async {
    final url = await serve((r) => respond(r, extra: [1, 2, 3]));
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_LENGTH'),
    );
    final declared = await serve((r) async {
      r.response.statusCode = 200;
      r.response.contentLength = bytes.length + 1;
      r.response.add([...bytes, 0]);
      await r.response.close();
    });
    await expectLater(
      run(declared),
      failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_LENGTH'),
    );
  });

  test('unexpected Content-Encoding is rejected', () async {
    final url = await serve((r) async {
      r.response.statusCode = 200;
      r.response.headers.set('Content-Encoding', 'gzip');
      r.response.contentLength = bytes.length;
      r.response.add(bytes);
      await r.response.close();
    });
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.security, 'PACKAGE_CONTENT_ENCODING'),
    );
  });

  test('redirects are refused, not followed', () async {
    final target = await serve((r) => respond(r));
    final url = await serve((r) async {
      r.response.statusCode = 302;
      r.response.headers.set('Location', target.toString());
      await r.response.close();
    });
    requests.clear();
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.security, 'PACKAGE_REDIRECT_REFUSED'),
    );
    expect(requests, hasLength(1));
  });

  test('other HTTP errors are typed and not retried', () async {
    final url = await serve((r) async {
      r.response.statusCode = 404;
      await r.response.close();
    });
    await expectLater(
      run(url, with_: downloader(attempts: 3)),
      failure(ModelPackageFailureKind.security, 'PACKAGE_HTTP_STATUS'),
    );
    expect(requests, hasLength(1));
  });

  test('MDL-013 server errors are retried up to the limit, then surface', () async {
    final url = await serve((r) async {
      r.response.statusCode = 503;
      await r.response.close();
    });
    await expectLater(run(url, with_: downloader(attempts: 3)), throwsA(isA<HttpException>()));
    expect(requests, hasLength(3));
  });

  test('MDL-011 corrupted chunk is deleted, not quarantined', () async {
    final corrupted = List<int>.from(bytes)..[5] ^= 1;
    final url = await serve((r) async {
      r.response.statusCode = 200;
      r.response.contentLength = corrupted.length;
      r.response.add(corrupted);
      await r.response.close();
    });
    await expectLater(
      run(url),
      failure(ModelPackageFailureKind.integrity, 'CHUNK_SHA256_MISMATCH'),
    );
    expect(directory.listSync(recursive: true).whereType<File>(), isEmpty);
  });

  test('MDL-027 cancellation while the body is streaming keeps the bytes', () async {
    var abort = false;
    final url = await serve((r) async {
      r.response.statusCode = 200;
      r.response.contentLength = bytes.length;
      r.response.add(bytes.sublist(0, 10000));
      await r.response.flush();
      await Future<void>.delayed(const Duration(seconds: 2));
      r.response.add(bytes.sublist(10000));
      await r.response.close().catchError((Object _) {});
    });
    final stopwatch = Stopwatch()..start();
    await expectLater(
      downloader().download(
        url: url,
        onProgress: (_) {},
        onBytes: (done) => abort = abort || done > 0,
        shouldAbort: () => abort,
      ),
      throwsA(isA<ModelDownloadPausedException>()),
    );
    expect(stopwatch.elapsed, lessThan(const Duration(seconds: 2)));
    expect(await partial().length(), greaterThan(0));
    expect(await ready().exists(), isFalse);
  });

  test('the package policy requires https', () async {
    final strict = downloader(with_: ResumableTransferPolicy.packageChunk);
    await expectLater(
      strict.download(url: Uri.parse('http://127.0.0.1:1/x'), onProgress: (_) {}),
      failure(ModelPackageFailureKind.configuration, 'PACKAGE_URL_INVALID'),
    );
  });

  test('certificate validation stays on for https', () async {
    final work = await Directory.systemTemp.createTemp('tls-');
    addTearDown(() => work.delete(recursive: true));
    final openssl = await Process.run('openssl', [
      'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
      '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1',
      '-keyout', '${work.path}/key.pem', '-out', '${work.path}/cert.pem',
    ]);
    if (openssl.exitCode != 0) {
      markTestSkipped('openssl is not available to create a test certificate');
      return;
    }
    final context = SecurityContext()
      ..useCertificateChain('${work.path}/cert.pem')
      ..usePrivateKey('${work.path}/key.pem');
    final server = await HttpServer.bindSecure(InternetAddress.loopbackIPv4, 0, context);
    addTearDown(() => server.close(force: true));
    server.listen((r) => respond(r));
    final strict = downloader(with_: ResumableTransferPolicy.packageChunk);
    await expectLater(
      strict.download(
        url: Uri.parse('https://127.0.0.1:${server.port}/v1/chunk-000.zst'),
        onProgress: (_) {},
      ),
      throwsA(isA<HandshakeException>()),
    );
  });
}
