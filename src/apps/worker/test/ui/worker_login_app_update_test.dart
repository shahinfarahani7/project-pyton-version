import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:edgemint_worker/config/worker_config.dart';
import 'package:edgemint_worker/platform/worker_runtime_channel.dart';
import 'package:edgemint_worker/runtime/encrypted_store.dart';
import 'package:edgemint_worker/runtime/worker_app_update.dart';
import 'package:edgemint_worker/ui/worker_login_screen.dart';
import 'package:edgemint_worker/ui/worker_theme.dart';
import 'package:edgemint_worker/worker_app_controller.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

void main() {
  const installed = InstalledAppVersion(
    versionName: '5.0.12',
    versionCode: 40112,
  );

  (WorkerAppController, NoopWorkerRuntimeChannel) signedOutController({
    required int publishedVersionCode,
  }) {
    final bytes = utf8.encode('worker-apk');
    final dir = Directory.systemTemp.createTempSync('worker-login-update');
    addTearDown(() {
      if (dir.existsSync()) {
        dir.deleteSync(recursive: true);
      }
    });
    final platform = NoopWorkerRuntimeChannel(
      installedAppVersion: installed,
      storePath: dir.path,
    );
    final client = MockClient((request) async {
      if (request.url.path == '/worker-app/release') {
        return http.Response(
          jsonEncode({
            'versionName': '5.0.13',
            'versionCode': publishedVersionCode,
            'downloadPath': '/worker-app/release/apk',
            'sha256': sha256.convert(bytes).toString(),
            'sizeBytes': bytes.length,
            'mandatory': false,
          }),
          200,
        );
      }
      if (request.url.path == '/worker-app/release/apk') {
        return http.Response.bytes(bytes, 200);
      }
      return http.Response('missing', 404);
    });
    final controller = WorkerAppController(
      config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:8081')),
      httpClient: client,
      platform: platform,
      encryptedStore: InMemoryEncryptedStore(),
    );
    addTearDown(controller.dispose);
    return (controller, platform);
  }

  Future<void> pumpLogin(WidgetTester tester, WorkerAppController controller) {
    tester.view.physicalSize = const Size(390, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    return tester.pumpWidget(
      MaterialApp(
        theme: buildWorkerTheme(),
        home: ListenableBuilder(
          listenable: controller,
          builder: (context, _) => WorkerLoginScreen(controller: controller),
        ),
      ),
    );
  }

  testWidgets(
    'a signed-out phone can install a newer app from the sign-in screen',
    (tester) async {
      final (controller, platform) = signedOutController(
        publishedVersionCode: 40113,
      );
      await tester.runAsync(controller.refreshAppUpdate);
      expect(controller.needsEmailSignIn, isTrue);

      await pumpLogin(tester, controller);
      expect(find.text('Required app update'), findsOneWidget);
      expect(find.text('Version 5.0.13'), findsOneWidget);

      await tester.runAsync(() async {
        await tester.tap(find.text('Update app'));
        for (var i = 0; i < 50 && platform.installedApkPath == null; i++) {
          await Future<void>.delayed(const Duration(milliseconds: 20));
        }
      });
      await tester.pump();
      expect(platform.installedApkPath, endsWith('worker-update.apk'));
      expect(controller.needsEmailSignIn, isTrue);
    },
  );

  testWidgets(
    'the sign-in screen shows no update card when the app is current',
    (tester) async {
      final (controller, _) = signedOutController(publishedVersionCode: 40112);
      await tester.runAsync(controller.refreshAppUpdate);

      await pumpLogin(tester, controller);
      expect(controller.showsAppUpdateCard, isFalse);
      expect(find.text('Update app'), findsNothing);
      expect(find.text('Sign in'), findsWidgets);
    },
  );
}
