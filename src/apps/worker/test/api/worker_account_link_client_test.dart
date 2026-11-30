import 'dart:convert';

import 'package:edgemint_worker/api/worker_account_link_client.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  final endpoint = Uri.parse(
    'https://fibonai.app/worker/v1/worker/account-link',
  );

  test(
    'sends the worker token, the app session cookie and the app header',
    () async {
      late http.Request seen;
      final client = WorkerAccountLinkClient(
        endpoint: endpoint,
        httpClient: MockClient((request) async {
          seen = request;
          return http.Response(
            jsonEncode({
              'deviceId': 'dev_1',
              'account': {'linked': true, 'points': 1600000, 'deviceCount': 2},
            }),
            200,
          );
        }),
      );

      final account = await client.link(
        accessToken: 'tok',
        sessionCookie: 'edgemint_session=abc',
      );

      expect(seen.method, 'POST');
      expect(seen.url, endpoint);
      expect(seen.headers['Authorization'], 'Bearer tok');
      expect(seen.headers['Cookie'], 'edgemint_session=abc');
      expect(seen.headers['X-Edgemint-Client'], 'worker');
      expect(seen.headers['Idempotency-Key'], startsWith('account-link-'));
      expect(account['points'], 1600000);
    },
  );

  test('a portal account is rejected with the server code', () async {
    final client = WorkerAccountLinkClient(
      endpoint: endpoint,
      httpClient: MockClient(
        (_) async => http.Response(
          jsonEncode({'code': 'ACCOUNT_AUDIENCE_MISMATCH'}),
          403,
        ),
      ),
    );

    await expectLater(
      client.link(accessToken: 'tok', sessionCookie: 'c=1'),
      throwsA(
        isA<WorkerAccountLinkException>().having(
          (e) => e.code,
          'code',
          'ACCOUNT_AUDIENCE_MISMATCH',
        ),
      ),
    );
  });

  test('missing credentials never call the server', () async {
    var calls = 0;
    final client = WorkerAccountLinkClient(
      endpoint: endpoint,
      httpClient: MockClient((_) async {
        calls += 1;
        return http.Response('{}', 200);
      }),
    );

    await expectLater(
      client.link(accessToken: '', sessionCookie: 'c=1'),
      throwsA(isA<WorkerAccountLinkException>()),
    );
    expect(calls, 0);
  });

  test(
    'an unlinked or malformed answer is an error, not a zero balance',
    () async {
      for (final body in ['{"account":{"linked":false}}', 'not json']) {
        final client = WorkerAccountLinkClient(
          endpoint: endpoint,
          httpClient: MockClient((_) async => http.Response(body, 200)),
        );
        await expectLater(
          client.link(accessToken: 'tok', sessionCookie: 'c=1'),
          throwsA(isA<WorkerAccountLinkException>()),
        );
      }
    },
  );
}
