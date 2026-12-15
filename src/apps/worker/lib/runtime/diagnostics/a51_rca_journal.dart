import 'dart:convert';
import 'dart:io';

import '../worker_event_recorder.dart';

/// Persistent JSON Lines for the A51 pilot. Survives process death.
///
/// Writes are flushed before a native call returns to the caller. The file
/// lives in application-private storage. Tokens, prompts and model output
/// text are not stored.
class A51RcaJournal {
  A51RcaJournal(this.directory, {DateTime Function()? clock})
    : _clock = clock ?? DateTime.now,
      _mono = Stopwatch()..start() {
    directory.createSync(recursive: true);
    _loadState();
  }

  static A51RcaJournal? active;

  static const schema = 'a51-rca-event-v1';
  static const maxFileBytes = 512 * 1024;
  static const maxRotatedFiles = 3;

  final Directory directory;
  final DateTime Function() _clock;
  final Stopwatch _mono;
  int sequence = 0;
  String? openRunId;
  String? lastVersionCode;
  String appVersion = '';
  String buildNumber = '';

  File get _events => File('${directory.path}/events.jsonl');
  File get _samples => File('${directory.path}/resource-samples.jsonl');
  File get _errors => File('${directory.path}/native-errors.log');

  void bindIdentity({required String appVersion, required String buildNumber}) {
    this.appVersion = appVersion;
    this.buildNumber = buildNumber;
    if (lastVersionCode != null &&
        lastVersionCode!.isNotEmpty &&
        lastVersionCode != buildNumber) {
      write('APP_UPDATE_DETECTED', fields: {'fromBuild': lastVersionCode});
      write('APP_MIGRATION_START');
      write(
        'APP_MIGRATION_END',
        fields: {'modelAction': 'left-in-place'},
      );
    }
    if (openRunId != null) {
      write(
        'APP_RECOVERY',
        severity: 'warn',
        fields: {'openRunId': openRunId},
      );
      _writeJson('recovery-report.json', {
        'schema': schema,
        'status': 'previous-run-interrupted',
        'openRunId': openRunId,
        'recoveredAt': _clock().toUtc().toIso8601String(),
      });
      openRunId = null;
    }
    lastVersionCode = buildNumber;
    _saveState();
    _writeJson('app-build.json', {
      'schema': schema,
      'versionName': appVersion,
      'versionCode': buildNumber,
      'packageId': 'io.edgemint.edgemint_worker',
    });
    write('APP_START');
  }

  void beginRun(String runId) {
    openRunId = runId;
    _saveState();
  }

  void endRun() {
    openRunId = null;
    _saveState();
  }

  /// Flushes one event. Safe to call immediately before a blocking native call.
  void write(
    String name, {
    String severity = 'info',
    String? errorCode,
    String? stackTrace,
    String? runId,
    String? attemptId,
    Map<String, Object?> fields = const {},
  }) {
    sequence += 1;
    final event = <String, Object?>{
      'schema': schema,
      'event': name,
      'severity': severity,
      'timestamp': _clock().toUtc().toIso8601String(),
      'monotonicUs': _mono.elapsedMicroseconds,
      'sequence': sequence,
      'appVersion': appVersion,
      'buildNumber': buildNumber,
      'processId': pid,
      'isolateId': 'dart',
      if (runId != null || openRunId != null) 'runId': runId ?? openRunId,
      if (attemptId != null) 'attemptId': attemptId,
      if (errorCode != null) 'errorCode': errorCode,
      if (stackTrace != null)
        'stackTrace': WorkerEventSanitizer.stack(StackTrace.fromString(stackTrace)),
      'fields': _redactFields(fields),
    };
    if (name == 'FIRST_RAW_TOKEN') {
      event['measurement'] = 'NOT_EXPOSED';
    }
    _append(_events, jsonEncode(event));
    if (severity == 'error' || severity == 'fatal') {
      _append(
        _errors,
        '${event['timestamp']} $name ${errorCode ?? ''} ${event['fields']}',
      );
    }
    _saveState();
    _rotate(_events);
  }

  void writeSample(Map<String, Object?> sample) {
    sequence += 1;
    final line = <String, Object?>{
      'schema': schema,
      'sequence': sequence,
      'timestamp': _clock().toUtc().toIso8601String(),
      'monotonicUs': _mono.elapsedMicroseconds,
      'processId': pid,
      'sample': _redactFields(sample),
    };
    _append(_samples, jsonEncode(line));
    _saveState();
    _rotate(_samples);
  }

  void writeJsonFile(String name, Map<String, Object?> body) {
    _writeJson(name, body);
  }

  Map<String, Object?>? readJson(String name) {
    final file = File('${directory.path}/$name');
    if (!file.existsSync()) {
      return null;
    }
    try {
      final decoded = jsonDecode(file.readAsStringSync());
      if (decoded is Map) {
        return Map<String, Object?>.from(decoded);
      }
    } catch (_) {}
    return null;
  }

  List<String> eventLines() {
    final lines = <String>[];
    for (var index = maxRotatedFiles; index >= 1; index--) {
      final rotated = File('${_events.path}.$index');
      if (rotated.existsSync()) {
        lines.addAll(rotated.readAsLinesSync());
      }
    }
    if (_events.existsSync()) {
      lines.addAll(_events.readAsLinesSync());
    }
    return lines.where((line) => line.trim().isNotEmpty).toList();
  }

  void _append(File file, String line) {
    file.writeAsStringSync('$line\n', mode: FileMode.append, flush: true);
  }

  void _rotate(File file) {
    if (!file.existsSync() || file.lengthSync() <= maxFileBytes) {
      return;
    }
    final oldest = File('${file.path}.$maxRotatedFiles');
    if (oldest.existsSync()) {
      oldest.deleteSync();
    }
    for (var index = maxRotatedFiles - 1; index >= 1; index--) {
      final current = File('${file.path}.$index');
      if (current.existsSync()) {
        current.renameSync('${file.path}.${index + 1}');
      }
    }
    file.renameSync('${file.path}.1');
  }

  void _loadState() {
    final decoded = readJson('state.json');
    if (decoded == null) {
      return;
    }
    sequence = (decoded['sequence'] as int?) ?? 0;
    openRunId = decoded['openRunId'] as String?;
    lastVersionCode = decoded['lastVersionCode'] as String?;
    appVersion = (decoded['appVersion'] as String?) ?? '';
    buildNumber = (decoded['buildNumber'] as String?) ?? '';
  }

  void _saveState() {
    _writeJson('state.json', {
      'sequence': sequence,
      'openRunId': openRunId,
      'lastVersionCode': lastVersionCode,
      'appVersion': appVersion,
      'buildNumber': buildNumber,
    });
  }

  void _writeJson(String name, Map<String, Object?> body) {
    final file = File('${directory.path}/$name');
    final tmp = File('${file.path}.tmp');
    tmp.writeAsStringSync(jsonEncode(_redactFields(body)), flush: true);
    tmp.renameSync(file.path);
  }

  Map<String, Object?> _redactFields(Map<String, Object?> raw) {
    final clean = <String, Object?>{};
    raw.forEach((key, value) {
      final lowered = key.toLowerCase();
      const blocked = <String>{
        'prompt',
        'response',
        'visibletext',
        'accesstoken',
        'refreshtoken',
        'password',
        'secret',
        'authorization',
        'apikey',
      };
      if (blocked.contains(lowered)) {
        return;
      }
      clean[key] = _redactValue(value);
    });
    return clean;
  }

  Object? _redactValue(Object? value) {
    if (value is String) {
      return WorkerEventSanitizer.redact(value);
    }
    if (value is Map) {
      return _redactFields(Map<String, Object?>.from(value));
    }
    if (value is List) {
      return [for (final item in value) _redactValue(item)];
    }
    return value;
  }
}
