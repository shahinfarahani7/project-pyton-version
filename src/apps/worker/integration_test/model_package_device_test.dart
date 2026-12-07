import 'dart:convert';
import 'dart:io';

import 'package:edgemint_worker/config/model_package_config.dart';
import 'package:edgemint_worker/models/model_package_manifest.dart';
import 'package:edgemint_worker/models/worker_model_catalog.dart';
import 'package:edgemint_worker/platform/model_package_native.dart';
import 'package:edgemint_worker/runtime/gemma_bootstrap.dart';
import 'package:edgemint_worker/runtime/model_package_installer.dart';
import 'package:edgemint_worker/runtime/model_package_signature.dart';
import 'package:edgemint_worker/runtime/model_package_state.dart';
import 'package:flutter/services.dart';
import 'package:flutter_gemma/core/di/service_registry.dart';
import 'package:flutter_gemma/flutter_gemma.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:integration_test/integration_test.dart';

/// Physical-device acceptance for the signed chunked package (runbook in
/// docs/modules/model-package-delivery.md). Installs the real 55-chunk
/// reference package from a test HTTPS server with the real native decoder,
/// then loads it through the existing LiteRT-LM runtime and runs one prompt.
///
/// Test trust lives only here, in an integration test build:
/// `--dart-define=PACKAGE_TEST_BASE_URL=https://HOST:PORT/gemma-4-e4b-it/v1/`,
/// `--dart-define=PACKAGE_TEST_PUBLIC_KEY=HEX` (64 hex characters) and
/// `--dart-define=PACKAGE_TEST_CA_PEM_BASE64=BASE64` (the test CA PEM).
/// Without them the test is reported as skipped.
void main() {
  IntegrationTestWidgetsFlutterBinding.ensureInitialized();
  const baseUrl = String.fromEnvironment('PACKAGE_TEST_BASE_URL');
  const publicKey = String.fromEnvironment('PACKAGE_TEST_PUBLIC_KEY');
  const caPem = String.fromEnvironment('PACKAGE_TEST_CA_PEM_BASE64');
  const configured = baseUrl != '' && publicKey != '' && caPem != '';

  testWidgets('MDL-042 reference package installs, verifies and runs', (tester) async {
    // Certificate validation stays on; only the test CA is trusted.
    HttpOverrides.global = _TestCaOverrides(base64Decode(caPem));
    await GemmaBootstrap.ensureInitialized();
    final native = ChannelModelPackageFileSystem();
    final modelFile = File(
      await ServiceRegistry.instance.fileSystemService
          .getWriteTargetPath(WorkerModelCatalog.fileName),
    );
    final filesDir = await const MethodChannel('io.edgemint/worker_runtime')
        .invokeMethod<String>('localStorePath');
    final stages = <ModelPackageStage, Stopwatch>{};
    ModelPackageStage? current;
    final installer = ModelPackageInstaller(
      settings: ModelPackageSettings(
        baseUrl: Uri.parse(baseUrl),
        trust: ModelPackageTrust.fromHex([publicKey]),
        minimumPackageVersion: 1,
      ),
      fileSystem: native,
      stateStore: ModelPackageStateStore(
        directory: Directory('$filesDir/model-package-state'),
        modelId: WorkerModelCatalog.profileId,
        fileSystem: native,
      ),
      modelFile: modelFile,
      workDirectory: Directory('${modelFile.parent.path}/model-packages/${WorkerModelCatalog.profileId}'),
      register: (path) => WorkerModelCatalog.installBuilder().fromFile(path).install(),
      isRuntimeResident: () => false,
    );
    final total = Stopwatch()..start();
    final outcome = await installer.install(onProgress: (p) {
      if (p.stage != current) {
        stages[current]?.stop();
        current = p.stage;
        stages[p.stage] = Stopwatch()..start();
      }
    });
    stages[current]?.stop();
    total.stop();
    final rssAfterInstall = ProcessInfo.currentRss;

    final runtime = Stopwatch()..start();
    final model = await FlutterGemma.getActiveModel(
      maxTokens: 1024,
      preferredBackend: PreferredBackend.cpu,
    );
    runtime.stop();
    final chat = await model.createChat();
    await chat.addQueryChunk(const Message(text: 'Reply with the single word OK.', isUser: true));
    final reply = await chat.generateChatResponse();
    await model.close();

    // ignore: avoid_print
    print('MODEL_PACKAGE_DEVICE_RESULT ${jsonEncode({
      'outcome': outcome.name,
      'totalMs': total.elapsedMilliseconds,
      for (final e in stages.entries) '${e.key.name}Ms': e.value.elapsedMilliseconds,
      'runtimeInitMs': runtime.elapsedMilliseconds,
      'processRssAfterInstall': rssAfterInstall,
      'processMaxRss': ProcessInfo.maxRss,
      'modelBytes': await modelFile.length(),
      'reply': '$reply',
    })}');
    expect(await modelFile.length(), ModelPackageIdentity.catalogGeneral.sizeBytes);
    expect('$reply'.trim(), isNotEmpty);
  }, skip: !configured, timeout: const Timeout(Duration(hours: 2)));
}

class _TestCaOverrides extends HttpOverrides {
  _TestCaOverrides(this._ca);

  final List<int> _ca;

  @override
  HttpClient createHttpClient(SecurityContext? context) =>
      super.createHttpClient(SecurityContext(withTrustedRoots: false)..setTrustedCertificatesBytes(_ca));
}
