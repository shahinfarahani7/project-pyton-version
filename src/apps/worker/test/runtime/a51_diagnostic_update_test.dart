import 'dart:io';

import 'package:edgemint_worker/models/worker_model_catalog.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_containment.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_diagnostic_page.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_export.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_harness.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_journal.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_plan.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  late Directory temp;

  setUp(() {
    temp = Directory.systemTemp.createTempSync('a51-update-');
    A51RcaJournal.active = null;
  });

  tearDown(() {
    A51RcaJournal.active = null;
    if (temp.existsSync()) {
      temp.deleteSync(recursive: true);
    }
  });

  test('the journal survives a new process and redacts secrets', () {
    final first = A51RcaJournal(temp);
    first.bindIdentity(appVersion: '5.0.16', buildNumber: '40116');
    first.write(
      'NOTE',
      fields: {
        'password': 'hunter2-secret',
        'note': 'bearer abcdefghijklmnop',
      },
    );
    final second = A51RcaJournal(temp);
    expect(second.sequence, first.sequence);
    expect(second.eventLines().join('\n'), contains('APP_START'));
    final stored = second.eventLines().join('\n');
    expect(stored.contains('hunter2-secret'), isFalse);
    expect(stored.contains('abcdefghijklmnop'), isFalse);
    expect(stored.contains('[redacted]'), isTrue);
  });

  test('export contains the required files and not the secret', () {
    final journal = A51RcaJournal(temp);
    journal.write('APP_START', fields: {'note': 'bearer abcdefghijklmnop'});
    final archive = A51RcaExport.build(journal);
    final bytes = archive.readAsBytesSync();
    final text = String.fromCharCodes(bytes);
    for (final name in A51RcaExport.requiredNames) {
      expect(text.contains(name), isTrue, reason: name);
    }
    expect(text.contains('abcdefghijklmnop'), isFalse);
    expect(text.contains('T04'), isTrue);
  });

  test('a wrong-sized model is kept and not described as a reinstall', () async {
    final missing = File('${temp.path}/missing.litertlm');
    expect(await A51InstalledModel.describe(missing), 'missing');
    final wrong = File('${temp.path}/partial.litertlm')..writeAsStringSync('x');
    expect(await A51InstalledModel.describe(wrong), 'size-mismatch');
  });

  test('runtime comparison stays blocked and home is unchanged', () {
    final page = File(
      'lib/runtime/diagnostics/a51_rca_diagnostic_page.dart',
    ).readAsStringSync();
    expect(page.contains('BLOCKED'), isTrue);
    expect(page.contains('WorkerApiClient'), isFalse);
    expect(page.contains('completeAssignment'), isFalse);
    expect(page.contains('claim'), isFalse);
    final mainSource = File('lib/main.dart').readAsStringSync();
    expect(mainSource.contains('home: const WorkerHomePage()'), isTrue);
  });

  test('model load is recorded before the native call returns', () async {
    final journal = A51RcaJournal(temp);
    A51RcaJournal.active = journal;
    final native = _RecordingNative(journal);
    final report = await A51RcaHarness.execute(
      cell: const A51RcaCell(
        contextTokens: 1536,
        outputTokens: 1,
        mode: A51RcaMode.syncPrefillDecode,
      ),
      modelBytes: WorkerModelCatalog.knownGeneralArtifactSizeBytes,
      modelSha256: WorkerModelCatalog.knownGeneralArtifactSha256,
      modelPath: '${temp.path}/model.litertlm',
      cacheDir: '${temp.path}/cache',
      native: native,
      containment: A51RcaContainment(enabled: true),
    );
    expect(report.status, A51RcaStatus.completed);
    expect(native.loadStartBeforeReturn, isTrue);
    final events = journal.eventLines().join('\n');
    expect(events.contains('FIRST_RAW_TOKEN'), isTrue);
    expect(events.contains('NOT_EXPOSED'), isTrue);
    expect(events.contains('INFERENCE_COMPLETED'), isTrue);
    final restarted = A51RcaJournal(temp);
    expect(restarted.eventLines().join('\n'), contains('MODEL_LOAD_START'));
  });

  testWidgets('the diagnostic page stays idle until a button is pressed', (
    tester,
  ) async {
    var started = false;
    await tester.pumpWidget(
      MaterialApp(
        home: A51RcaDiagnosticPage(
          journalDirectory: temp,
          readIdentity: () async => {
            'versionName': '5.0.16',
            'versionCode': '40116',
            'model': 'SM-A515F',
          },
          resolveModelPath: () async => null,
          readSample: () async => null,
          exclusive: (body) async {
            started = true;
            return body();
          },
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Run CPU baseline'), findsOneWidget);
    expect(find.text('Runtime comparison blocked'), findsOneWidget);
    expect(started, isFalse);
    expect(File('${temp.path}/events.jsonl').existsSync(), isTrue);
  });
}

class _RecordingNative implements A51RcaNative {
  _RecordingNative(this.journal);

  final A51RcaJournal journal;
  var loadStartBeforeReturn = false;

  @override
  bool engineOpen = false;

  @override
  Future<void> openEngine({
    required String modelPath,
    required int contextTokens,
    required String cacheDir,
    required String backend,
    required bool speculativeDecoding,
    String? visionBackend,
    String? audioBackend,
    int? prefillChunkSize,
  }) async {
    final text = journal.eventLines().join('\n');
    loadStartBeforeReturn =
        text.contains('MODEL_LOAD_START') && !text.contains('MODEL_LOAD_END');
    engineOpen = true;
  }

  @override
  Future<List<int>> tokenize(String text) async => const [1];

  @override
  Future<void> openSession({required int maxOutputTokens}) async {}

  @override
  Future<void> openConversation({required int maxOutputTokens}) async {}

  @override
  Future<void> runPrefill(String text) async {}

  @override
  Future<String> runDecode() async => 'ok';

  @override
  Future<String> sendBlocking(String messageJson) async => '';

  @override
  Future<void> sendStream(
    String messageJson,
    void Function(String chunk) onChunk,
  ) async {}

  @override
  Future<void> requestCancel() async {}

  @override
  Future<void> closeSession() async {}

  @override
  Future<void> closeEngine() async {
    engineOpen = false;
  }

  @override
  double? timeToFirstTokenSeconds() => null;
}
