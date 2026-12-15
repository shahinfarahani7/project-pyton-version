import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../models/worker_model_catalog.dart';
import '../worker_event_recorder.dart';
import 'a51_rca_entry.dart';
import 'a51_rca_export.dart';
import 'a51_rca_harness.dart';
import 'a51_rca_host_sample.dart';
import 'a51_rca_journal.dart';
import 'a51_rca_litert_native.dart';
import 'a51_rca_monitor.dart';
import 'a51_rca_plan.dart';

/// Runs one diagnostic while the caller keeps production inference out.
typedef A51Exclusive = Future<Object?> Function(Future<Object?> Function() body);

/// Opt-in pilot screen. It is not the application home.
///
/// The production worker controller is not constructed here. This page does
/// not poll for tasks and does not create a financial transaction.
class A51RcaDiagnosticPage extends StatefulWidget {
  const A51RcaDiagnosticPage({
    super.key,
    this.exclusive,
    this.resolveModelPath,
    this.readIdentity,
    this.readSample,
    this.shareArchive,
    this.journalDirectory,
  });

  final A51Exclusive? exclusive;
  final Future<String?> Function()? resolveModelPath;
  final Future<Map<String, Object?>> Function()? readIdentity;
  final Future<A51RcaHostSample?> Function()? readSample;
  final Future<void> Function(File archive)? shareArchive;
  final Directory? journalDirectory;

  @override
  State<A51RcaDiagnosticPage> createState() => _A51RcaDiagnosticPageState();
}

class _A51RcaDiagnosticPageState extends State<A51RcaDiagnosticPage> {
  static const _channel = MethodChannel('io.edgemint/worker_runtime');

  A51RcaJournal? _journal;
  final A51RcaResourceMonitor _monitor = A51RcaResourceMonitor();
  A51RcaLitertNative? _native;
  var _running = false;
  var _baselineOk = false;
  String _status = 'Diagnostics stay idle until you start a test.';
  String _identity = 'Device identity is not loaded yet.';
  String _model = 'Model check has not run.';
  String? _modelPath;

  @override
  void initState() {
    super.initState();
    unawaited(_open());
  }

  @override
  void dispose() {
    _monitor.stop();
    if (identical(A51RcaJournal.active, _journal)) {
      A51RcaJournal.active = null;
    }
    super.dispose();
  }

  Future<void> _open() async {
    final directory = widget.journalDirectory ?? await _defaultDirectory();
    if (directory == null || !mounted) {
      return;
    }
    final journal = A51RcaJournal(directory);
    A51RcaJournal.active = journal;
    final identity = await _loadIdentity();
    journal.bindIdentity(
      appVersion: '${identity['versionName'] ?? ''}',
      buildNumber: '${identity['versionCode'] ?? ''}',
    );
    journal.writeJsonFile('device-profile.json', {
      'schema': A51RcaJournal.schema,
      'source': 'device',
      ...identity,
    });
    journal.write('DEVICE_PROFILE', fields: identity);
    final path = await widget.resolveModelPath?.call();
    if (!mounted) {
      return;
    }
    setState(() {
      _journal = journal;
      _identity = identity.entries.map((e) => '${e.key}: ${e.value}').join('\n');
      _modelPath = path;
      _model = path == null
          ? 'No installed model file. This screen does not start a download.'
          : 'Installed file: $path';
    });
    if (path != null) {
      final file = File(path);
      final length = await file.length();
      journal.write(
        'EXISTING_MODEL_FOUND',
        fields: {'bytes': length, 'fileName': WorkerModelCatalog.fileName},
      );
      if (length == WorkerModelCatalog.knownGeneralArtifactSizeBytes) {
        journal.write('EXISTING_MODEL_REUSED', fields: {'bytes': length});
        if (mounted) {
          setState(() => _model = 'Existing model kept ($length bytes).');
        }
      }
    }
  }

  Future<void> _run(int contextTokens) async {
    final journal = _journal;
    final path = _modelPath;
    if (_running || journal == null || path == null) {
      return;
    }
    setState(() {
      _running = true;
      _status = 'Running context $contextTokens.';
    });
    final native = A51RcaLitertNative();
    _native = native;
    _monitor.start(
      journal: journal,
      readSample: widget.readSample ?? _readSample,
      readPlatform: _readPlatform,
    );
    try {
      final body = () => runGalaxyA51Rca(
        cell: A51RcaCell(
          contextTokens: contextTokens,
          outputTokens: 1,
          mode: A51RcaMode.syncPrefillDecode,
        ),
        modelFile: File(path),
        native: native,
        baselineSucceeded: contextTokens == 2048 ? _baselineOk : false,
        readHost: widget.readSample ?? _readSample,
      );
      final report = widget.exclusive == null
          ? await body()
          : await widget.exclusive!(body) as A51RcaRunReport;
      if (report.status == A51RcaStatus.completed &&
          (contextTokens == 1024 || contextTokens == 1536)) {
        _baselineOk = true;
      }
      if (mounted) {
        setState(() => _status = report.toJson().toString());
      }
    } catch (error) {
      journal.write(
        'INFERENCE_FAILED',
        severity: 'error',
        errorCode: 'PAGE',
        fields: {'detail': '$error'},
      );
      if (mounted) {
        setState(() => _status = '$error');
      }
    } finally {
      _monitor.stop();
      _native = null;
      if (mounted) {
        setState(() => _running = false);
      }
    }
  }

  Future<void> _stop() async {
    _journal?.write('CANCEL_REQUESTED');
    await _native?.requestCancel();
  }

  Future<void> _export() async {
    final journal = _journal;
    if (journal == null) {
      return;
    }
    final archive = A51RcaExport.build(journal);
    WorkerEventRecorder.instance?.record(
      level: WorkerEventLevel.info,
      phase: 'DEVICE',
      message: 'A51 diagnostic report exported',
      eventCode: 'a51.diagnostic.exported',
      attributes: {
        'runtime': A51RcaFlags.pinnedNativeVersion,
        'modelId': WorkerModelCatalog.profileId,
      },
    );
    final share = widget.shareArchive;
    if (share != null) {
      await share(archive);
    } else {
      await _channel.invokeMethod<bool>('shareDiagnosticArchive', {
        'path': archive.path,
      });
    }
    if (mounted) {
      setState(() => _status = 'Report ready: ${archive.path}');
    }
  }

  Future<Directory?> _defaultDirectory() async {
    final root = await _channel.invokeMethod<String>('localStorePath');
    if (root == null || root.isEmpty) {
      return null;
    }
    return Directory('$root/a51-diagnostics');
  }

  Future<Map<String, Object?>> _loadIdentity() async {
    if (widget.readIdentity != null) {
      return widget.readIdentity!();
    }
    final raw = await _channel.invokeMethod<Object?>('readAppIdentity');
    if (raw is Map) {
      return Map<String, Object?>.from(raw);
    }
    return const {};
  }

  Future<A51RcaHostSample?> _readSample() async {
    final raw = await _channel.invokeMethod<Object?>('readDiagnosticHostSample');
    if (raw is Map) {
      return A51RcaHostSample.fromChannel(Map<Object?, Object?>.from(raw));
    }
    return null;
  }

  Future<Map<String, Object?>> _readPlatform() async {
    final raw = await _channel.invokeMethod<Object?>('readDiagnosticHostSample');
    if (raw is! Map) {
      return const {'unavailable': <String>['hostSample']};
    }
    final map = Map<Object?, Object?>.from(raw);
    final meminfo = map['meminfo'] as String?;
    int? mem(String name) {
      if (meminfo == null) {
        return null;
      }
      final match = RegExp('$name:\\s+(\\d+)').firstMatch(meminfo);
      return match == null ? null : int.tryParse(match.group(1)!);
    }

    final stat = map['stat'] as String?;
    int? cpuTicks;
    if (stat != null) {
      final parts = stat.split(RegExp(r'\s+'));
      if (parts.length > 15) {
        final utime = int.tryParse(parts[13]);
        final stime = int.tryParse(parts[14]);
        if (utime != null && stime != null) {
          cpuTicks = utime + stime;
        }
      }
    }
    return {
      'memTotalKb': mem('MemTotal'),
      'memAvailableKb': mem('MemAvailable'),
      'batteryPercent': map['batteryPercent'],
      'charging': map['charging'],
      'thermal': map['thermal'],
      'storageFreeBytes': map['storageFreeBytes'],
      'cpuTimeTicks': cpuTicks,
    };
  }

  @override
  Widget build(BuildContext context) {
    final previous = _journal?.readJson('benchmark-results.json');
    final runs = previous?['runs'];
    return Scaffold(
      appBar: AppBar(title: const Text('Runtime diagnostics')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          const Text(
            'This pilot screen does not take work, open a lease, or create a financial transaction. '
            'LiteRT-LM stays on CPU 0.14.0. Runtime 0.20.2 is BLOCKED in this build.',
          ),
          const SizedBox(height: 12),
          Text(_identity),
          const SizedBox(height: 8),
          Text('Runtime ${A51RcaFlags.pinnedNativeVersion}'),
          const SizedBox(height: 8),
          Text(_model),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              FilledButton(
                onPressed: _running ? null : () => _run(1536),
                child: const Text('Run CPU baseline'),
              ),
              FilledButton(
                onPressed: _running ? null : () => _run(1024),
                child: const Text('Run reduced context'),
              ),
              const FilledButton(
                onPressed: null,
                child: Text('Runtime comparison blocked'),
              ),
              OutlinedButton(
                onPressed: _running ? _stop : null,
                child: const Text('Stop diagnostic'),
              ),
              OutlinedButton(
                onPressed: _journal == null ? null : _export,
                child: const Text('Export and share'),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Text(_status),
          const SizedBox(height: 12),
          Text(runs == null ? 'No previous diagnostic run.' : 'Previous runs: $runs'),
          const SizedBox(height: 8),
          Text(_timeline()),
        ],
      ),
    );
  }

  String _timeline() {
    final lines = _journal?.eventLines() ?? const <String>[];
    if (lines.isEmpty) {
      return 'No events yet.';
    }
    final tail = lines.length <= 12 ? lines : lines.sublist(lines.length - 12);
    return tail.map((line) {
      try {
        final decoded = jsonDecode(line);
        if (decoded is Map) {
          return '${decoded['sequence']} ${decoded['event']} ${decoded['severity']}';
        }
      } catch (_) {}
      return line;
    }).join('\n');
  }
}

/// Confirms the installed file is the canonical model before a diagnostic run.
/// A size mismatch does not delete or download anything.
abstract final class A51InstalledModel {
  static Future<String> describe(File file) async {
    if (!file.existsSync()) {
      return 'missing';
    }
    final length = await file.length();
    if (length != WorkerModelCatalog.knownGeneralArtifactSizeBytes) {
      return 'size-mismatch';
    }
    final digest = (await sha256.bind(file.openRead()).first).toString();
    if (digest != WorkerModelCatalog.knownGeneralArtifactSha256) {
      return 'digest-mismatch';
    }
    return 'reused';
  }
}
