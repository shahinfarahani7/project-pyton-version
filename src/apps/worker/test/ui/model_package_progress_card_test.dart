import 'package:edgemint_worker/config/worker_config.dart';
import 'package:edgemint_worker/runtime/encrypted_store.dart';
import 'package:edgemint_worker/runtime/model_package_installer.dart';
import 'package:edgemint_worker/ui/tabs/worker_models_tab.dart';
import 'package:edgemint_worker/ui/worker_theme.dart';
import 'package:edgemint_worker/worker_app_controller.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  WorkerAppController controllerFor({
    ModelPackageStage? stage,
    double progress = 0,
    int done = 0,
    int total = 0,
    double? rate,
    ModelInstallPhase phase = ModelInstallPhase.downloading,
  }) {
    final controller = WorkerAppController(
      config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:65535')),
      encryptedStore: InMemoryEncryptedStore(),
    );
    controller
      ..modelPhase = phase
      ..modelProgress = progress
      ..modelPackageStage = stage
      ..modelBytesDone = done
      ..modelBytesTotal = total
      ..modelBytesPerSecond = rate;
    return controller;
  }

  Future<void> pump(WidgetTester tester, WorkerAppController controller) async {
    addTearDown(controller.dispose);
    await tester.pumpWidget(MaterialApp(
      theme: buildWorkerTheme(),
      home: Scaffold(body: WorkerModelDownloadProgressCard(controller: controller)),
    ));
  }

  LinearProgressIndicator bar(WidgetTester tester) =>
      tester.widget<LinearProgressIndicator>(find.byType(LinearProgressIndicator));

  testWidgets('legacy download rendering is unchanged', (tester) async {
    await pump(tester, controllerFor(progress: 0.5));
    expect(find.text('Downloading 50%'), findsOneWidget);
    expect(bar(tester).value, 0.5);
    expect(find.text('Pause'), findsOneWidget);
    expect(find.textContaining('MB'), findsNothing);
  });

  testWidgets('package download shows bytes, speed and time left', (tester) async {
    await pump(
      tester,
      controllerFor(
        stage: ModelPackageStage.downloading,
        progress: 0.4,
        done: 1230000000,
        total: 3076471470,
        rate: 5000000,
      ),
    );
    expect(find.text('Downloading 40%'), findsOneWidget);
    expect(find.text('1230 of 3076 MB · 5.0 MB/s · about 6 min left'), findsOneWidget);
    expect(bar(tester).value, 0.4);
    expect(find.text('Pause'), findsOneWidget);
  });

  testWidgets('after the last byte the card names the step instead of 99%', (tester) async {
    await pump(
      tester,
      controllerFor(
        stage: ModelPackageStage.verifying,
        progress: 1,
        done: 3076471470,
        total: 3076471470,
      ),
    );
    expect(find.text('Verifying model…'), findsOneWidget);
    expect(find.text('Download complete · 3076 of 3076 MB'), findsOneWidget);
    expect(bar(tester).value, isNull);
    expect(find.textContaining('%'), findsNothing);
  });

  testWidgets('activation hides pause', (tester) async {
    await pump(
      tester,
      controllerFor(stage: ModelPackageStage.activating, progress: 1, done: 10, total: 10),
    );
    expect(find.text('Activating…'), findsOneWidget);
    expect(find.text('Pause'), findsNothing);
  });

  testWidgets('a paused package download shows where it stopped', (tester) async {
    await pump(
      tester,
      controllerFor(
        stage: ModelPackageStage.downloading,
        progress: 0.25,
        done: 769000000,
        total: 3076471470,
        rate: 5000000,
        phase: ModelInstallPhase.paused,
      ),
    );
    expect(find.text('Paused at 25%'), findsOneWidget);
    expect(find.text('769 of 3076 MB'), findsOneWidget);
    expect(find.text('Resume'), findsOneWidget);
  });
}
