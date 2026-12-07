import 'package:edgemint_worker/config/model_package_config.dart';
import 'package:edgemint_worker/config/worker_config.dart';
import 'package:edgemint_worker/runtime/encrypted_store.dart';
import 'package:edgemint_worker/worker_app_controller.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;

/// Controller behaviour with the package path enabled. Run with
/// `--dart-define=WORKER_MODEL_PACKAGE_ENABLED=true
///  --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://cdn.example.test/gemma-4-e4b-it/v1/`;
/// without those defines the tests are reported as skipped.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const enabled = ModelPackageConfig.enabledFromEnvironment;
  const skip = enabled ? false : 'needs --dart-define=WORKER_MODEL_PACKAGE_ENABLED=true';

  WorkerAppController controller(_CountingClient client) => WorkerAppController(
        config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:65535')),
        httpClient: client,
        encryptedStore: InMemoryEncryptedStore(),
      );

  test('a failed package install is an explicit failure, not a fallback', () async {
    final client = _CountingClient();
    final worker = controller(client);
    addTearDown(worker.dispose);
    worker.backendOnline = true;

    await worker.downloadGemmaModel();

    expect(worker.modelPhase, ModelInstallPhase.failed);
    expect(worker.modelError, isNotNull);
    expect(worker.modelError, isNot('No trusted model package signing key is configured'));
    expect(client.urls.where((u) => u.contains('huggingface')), isEmpty);
    expect(client.urls.where((u) => u.contains('artifact-delivery')), isEmpty);
  }, skip: skip);

  test('a task never starts a package install', () async {
    final client = _CountingClient();
    final worker = controller(client);
    addTearDown(worker.dispose);
    worker.backendOnline = true;

    await worker.downloadGemmaModel(triggeredByTask: true);

    expect(worker.modelPhase, ModelInstallPhase.idle);
    expect(worker.modelError, isNull);
    expect(client.urls, isEmpty);
  }, skip: skip);
}

class _CountingClient extends http.BaseClient {
  final List<String> urls = [];

  @override
  Future<http.StreamedResponse> send(http.BaseRequest request) async {
    urls.add(request.url.toString());
    return http.StreamedResponse(const Stream.empty(), 503, request: request);
  }
}
