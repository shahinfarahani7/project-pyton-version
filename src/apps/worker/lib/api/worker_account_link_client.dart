import 'dart:convert';

import 'package:http/http.dart' as http;

import 'worker_email_auth_client.dart';

/// Links this phone to the app account signed in on it
/// (`POST /v1/worker/account-link`).
///
/// The server needs both the worker bearer token (which phone) and the email
/// session cookie (which app account). Portal accounts are rejected.
class WorkerAccountLinkClient {
  WorkerAccountLinkClient({required this.endpoint, http.Client? httpClient})
    : _http = httpClient ?? http.Client();

  final Uri endpoint;
  final http.Client _http;

  /// Returns the account balance map, or throws [WorkerAccountLinkException].
  Future<Map<String, Object?>> link({
    required String accessToken,
    required String sessionCookie,
  }) async {
    if (accessToken.isEmpty || sessionCookie.isEmpty) {
      throw const WorkerAccountLinkException(
        'ACCOUNT_LINK_CREDENTIALS_MISSING',
      );
    }
    final response = await _http
        .post(
          endpoint,
          headers: {
            'Accept': 'application/json',
            'Authorization': 'Bearer $accessToken',
            'Cookie': sessionCookie,
            'Idempotency-Key':
                'account-link-${DateTime.now().toUtc().microsecondsSinceEpoch}',
            WorkerEmailAuthClient.clientHeaderName:
                WorkerEmailAuthClient.clientHeaderValue,
          },
        )
        .timeout(const Duration(seconds: 10));
    final Object? decoded;
    try {
      decoded = jsonDecode(response.body);
    } catch (_) {
      throw WorkerAccountLinkException('HTTP_${response.statusCode}');
    }
    if (response.statusCode != 200) {
      final code = decoded is Map ? decoded['code'] : null;
      throw WorkerAccountLinkException(
        code is String && code.isNotEmpty
            ? code
            : 'HTTP_${response.statusCode}',
      );
    }
    final account = decoded is Map ? decoded['account'] : null;
    if (account is! Map || account['linked'] != true) {
      throw const WorkerAccountLinkException('ACCOUNT_LINK_MALFORMED');
    }
    return account.cast<String, Object?>();
  }
}

class WorkerAccountLinkException implements Exception {
  const WorkerAccountLinkException(this.code);

  final String code;

  @override
  String toString() => 'WorkerAccountLinkException($code)';
}
