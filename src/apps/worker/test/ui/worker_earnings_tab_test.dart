import 'package:edgemint_worker/config/worker_config.dart';
import 'package:edgemint_worker/runtime/encrypted_store.dart';
import 'package:edgemint_worker/runtime/worker_fibonai_earnings.dart';
import 'package:edgemint_worker/runtime/worker_payout_wallet_store.dart';
import 'package:edgemint_worker/ui/tabs/worker_earnings_tab.dart';
import 'package:edgemint_worker/ui/worker_theme.dart';
import 'package:edgemint_worker/ui/worker_widgets.dart';
import 'package:edgemint_worker/worker_app_controller.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('earnings tab shows balance and a FIBON chart, no payout wallets', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(390, 1200);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    final controller = WorkerAppController(
      config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:65535')),
      encryptedStore: InMemoryEncryptedStore(),
    );
    addTearDown(controller.dispose);

    await tester.pumpWidget(
      MaterialApp(
        theme: buildWorkerTheme(),
        home: ListenableBuilder(
          listenable: controller,
          builder: (context, _) =>
              Scaffold(body: WorkerEarningsTab(controller: controller)),
        ),
      ),
    );

    expect(find.text('Payout wallets'), findsNothing);
    expect(find.text('Add wallet'), findsNothing);
    expect(find.text('0 FIBON'), findsOneWidget);
    expect(find.textContaining('€'), findsNothing);
    expect(find.textContaining('EUR'), findsNothing);
    expect(find.textContaining('No FIBON earned in the last 7 days'), findsOneWidget);
    expect(
      tester.widget<WorkerLineChart>(find.byType(WorkerLineChart)).values,
      const [0, 0, 0, 0, 0, 0, 0],
    );

    // The server's payload for one accepted task on 2026-12-07:
    // {"recentCredits":[{"points":300000,...}]}, i.e. 30 FIBON.
    final daily = fibonaiDailyPointsFromBalance(
      {
        'knownDevice': true,
        'points': 300000,
        'tasksCompleted': 1,
        'recentCredits': [
          {'points': 300000, 'creditedAtUtc': '2026-12-07T08:44:23.520453Z'},
        ],
      },
      now: DateTime.utc(2026, 12, 7, 12),
      localOffset: Duration.zero,
    )!;
    controller.fibonaiDailyPoints = daily;
    controller.notifyListeners();
    await tester.pump();

    expect(
      tester.widget<WorkerLineChart>(find.byType(WorkerLineChart)).values,
      const [0, 0, 0, 0, 0, 0, 30],
    );
    expect(find.textContaining('30 FIBON over the last 7 days'), findsOneWidget);
    expect(find.textContaining('300000'), findsNothing);

    controller.fibonaiDailyPoints = const [0, 0, 0, 0, 300000, 0, 5000];
    controller.notifyListeners();
    await tester.pump();
    expect(
      tester.widget<WorkerLineChart>(find.byType(WorkerLineChart)).values,
      const [0, 0, 0, 0, 30, 0, 0.5],
    );
    expect(find.textContaining('30.5 FIBON over the last 7 days'), findsOneWidget);

    controller.fibonaiBalanceFromServer = true;
    controller.fibonaiBalanceAtomic = fibonaiAtomicPerToken;
    controller.notifyListeners();
    await tester.pump();
    expect(find.text('1 FIBON'), findsOneWidget);
  });

  test('addPayoutWallet rejects short destinations', () async {
    final controller = WorkerAppController(
      config: WorkerConfig(baseUrl: Uri.parse('http://127.0.0.1:65535')),
      encryptedStore: InMemoryEncryptedStore(),
    );
    addTearDown(controller.dispose);
    final error = await controller.addPayoutWallet(
      kind: WorkerPayoutWalletKind.cryptoUsdtTrc20,
      destination: 'short',
      label: 'Test',
    );
    expect(error, isNotNull);
    expect(controller.payoutWallets, isEmpty);
  });
}
