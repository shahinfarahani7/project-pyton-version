import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

/// Severity of a worker app event shown in the operations Logs page.
enum WorkerEventLevel { debug, info, warn, error, fatal }

/// Whether the event reports a finished step that succeeded or failed.
enum WorkerEventOutcome { success, failure, none }

/// One metadata-only diagnostic event. Task content, prompts, model output,
/// credentials and emails must never be put in any field.
class WorkerAppEvent {
  const WorkerAppEvent({
    required this.clientEventId,
    required this.sequence,
    required this.occurredAt,
    required this.level,
    required this.phase,
    required this.message,
    this.eventCode,
    this.outcome = WorkerEventOutcome.none,
    this.errorType,
    this.errorCode,
    this.stackTrace,
    this.assignmentId,
    this.taskType,
    this.durationMs,
    this.attributes = const {},
  });

  final String clientEventId;
  final int sequence;
  final DateTime occurredAt;
  final WorkerEventLevel level;
  final String phase;
  final String message;
  final String? eventCode;
  final WorkerEventOutcome outcome;
  final String? errorType;
  final String? errorCode;
  final String? stackTrace;
  final String? assignmentId;
  final String? taskType;
  final int? durationMs;
  final Map<String, Object?> attributes;

  Map<String, dynamic> toJson() => {
    'clientEventId': clientEventId,
    'sequence': sequence,
    'occurredAt': occurredAt.toUtc().toIso8601String(),
    'level': level.name,
    'phase': phase,
    'message': message,
    if (eventCode != null) 'eventCode': eventCode,
    'outcome': outcome.name,
    if (errorType != null) 'errorType': errorType,
    if (errorCode != null) 'errorCode': errorCode,
    if (stackTrace != null) 'stackTrace': stackTrace,
    if (assignmentId != null) 'assignmentId': assignmentId,
    if (taskType != null) 'taskType': taskType,
    if (durationMs != null) 'durationMs': durationMs,
    'attributes': attributes,
  };

  static WorkerAppEvent fromJson(Map<String, dynamic> json) => WorkerAppEvent(
    clientEventId: json['clientEventId'] as String,
    sequence: json['sequence'] as int,
    occurredAt: DateTime.parse(json['occurredAt'] as String),
    level: WorkerEventLevel.values.byName(json['level'] as String),
    phase: json['phase'] as String,
    message: json['message'] as String,
    eventCode: json['eventCode'] as String?,
    outcome: WorkerEventOutcome.values.byName(
      (json['outcome'] as String?) ?? WorkerEventOutcome.none.name,
    ),
    errorType: json['errorType'] as String?,
    errorCode: json['errorCode'] as String?,
    stackTrace: json['stackTrace'] as String?,
    assignmentId: json['assignmentId'] as String?,
    taskType: json['taskType'] as String?,
    durationMs: json['durationMs'] as int?,
    attributes: Map<String, Object?>.from(
      (json['attributes'] as Map?) ?? const {},
    ),
  );

  WorkerAppEvent withSequence(int value) => WorkerAppEvent(
    clientEventId: clientEventId,
    sequence: value,
    occurredAt: occurredAt,
    level: level,
    phase: phase,
    message: message,
    eventCode: eventCode,
    outcome: outcome,
    errorType: errorType,
    errorCode: errorCode,
    stackTrace: stackTrace,
    assignmentId: assignmentId,
    taskType: taskType,
    durationMs: durationMs,
    attributes: attributes,
  );

  int get approximateBytes => jsonEncode(toJson()).length;
}

/// Keeps uploaded diagnostics to allowlisted scalar metadata and strips secrets.
abstract final class WorkerEventSanitizer {
  static const maxMessageChars = 2000;
  static const maxStackChars = 16000;
  static const maxAttributeChars = 256;

  /// Mirrors `ALLOWED_ATTRIBUTE_KEYS` in `edgemint/workers/app_events.py`.
  static const allowedAttributeKeys = <String>{
    'artifactName',
    'attempt',
    'backend',
    'bytesDone',
    'bytesTotal',
    'batteryPercent',
    'charging',
    'contentLength',
    'droppedEvents',
    'expectedBytes',
    'actualBytes',
    'hashPrefix',
    'httpMethod',
    'httpPath',
    'httpStatus',
    'inputChars',
    'modelId',
    'modelVersion',
    'network',
    'outputChars',
    'outputHash',
    'percent',
    'promptHash',
    'ramMb',
    'freeStorageBytes',
    'reason',
    'resumeOffset',
    'retryable',
    'runtime',
    'stage',
    'thermalState',
    'tokensIn',
    'tokensOut',
    'fromState',
    'toState',
    'osVersion',
    'deviceModel',
  };

  static final _secretPatterns = <RegExp>[
    RegExp(r'bearer\s+[a-z0-9._~+/=-]{8,}', caseSensitive: false),
    RegExp(r'\beyJ[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\b'),
    RegExp(
      r'''\b(access|refresh|session|lease|fence)[_-]?token["'=: ]+[^\s,"'}]{6,}''',
      caseSensitive: false,
    ),
    RegExp(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
  ];

  /// Quoted payload previews such as `prompt="..."` or `response="..."`.
  static final _payloadPreview = RegExp(
    r'''\b(prompt|response|result|text|content|body|output|evidence)\s*=\s*"[^"]*"?''',
    caseSensitive: false,
  );

  static String redact(String value) {
    var out = value.replaceAllMapped(
      _payloadPreview,
      (match) => '${match.group(1)}=[omitted]',
    );
    for (final pattern in _secretPatterns) {
      out = out.replaceAll(pattern, '[redacted]');
    }
    return out;
  }

  static String clip(String value, int limit) =>
      value.length <= limit ? value : '${value.substring(0, limit - 1)}…';

  static String message(String value) => clip(redact(value), maxMessageChars);

  static String? stack(StackTrace? trace) =>
      trace == null ? null : clip(redact(trace.toString()), maxStackChars);

  /// A short, content-free description of [error]. `FormatException.source`
  /// can hold model output, so only its message is kept.
  static String describeError(Object error) {
    final raw = switch (error) {
      FormatException(:final message) => 'FormatException: $message',
      _ => error.toString(),
    };
    return clip(redact(raw), 500);
  }

  static Map<String, Object?> attributes(Map<String, Object?> raw) {
    final clean = <String, Object?>{};
    raw.forEach((key, value) {
      if (!allowedAttributeKeys.contains(key)) {
        return;
      }
      if (value == null || value is bool || value is num) {
        clean[key] = value;
      } else if (value is String) {
        clean[key] = clip(redact(value), maxAttributeChars);
      } else if (value is Enum) {
        clean[key] = value.name;
      }
    });
    return clean;
  }
}

/// Persisted state of the local event queue.
class WorkerEventQueueSnapshot {
  const WorkerEventQueueSnapshot({
    required this.events,
    required this.nextSequence,
    required this.droppedEvents,
  });

  final List<WorkerAppEvent> events;
  final int nextSequence;
  final int droppedEvents;
}

abstract class WorkerEventQueueStore {
  Future<WorkerEventQueueSnapshot?> load();
  Future<void> save(WorkerEventQueueSnapshot snapshot);
}

class InMemoryWorkerEventQueueStore implements WorkerEventQueueStore {
  WorkerEventQueueSnapshot? saved;
  int saves = 0;

  @override
  Future<WorkerEventQueueSnapshot?> load() async => saved;

  @override
  Future<void> save(WorkerEventQueueSnapshot snapshot) async {
    saved = snapshot;
    saves++;
  }
}

/// Stores the queue as one JSON file in app-private storage, replaced atomically.
class FileWorkerEventQueueStore implements WorkerEventQueueStore {
  FileWorkerEventQueueStore(String directoryPath)
    : _file = File('$directoryPath/worker_app_events_queue.json');

  final File _file;

  @override
  Future<WorkerEventQueueSnapshot?> load() async {
    if (!_file.existsSync()) {
      return null;
    }
    try {
      final decoded = jsonDecode(await _file.readAsString());
      if (decoded is! Map<String, dynamic>) {
        return null;
      }
      final events = <WorkerAppEvent>[];
      for (final item in (decoded['events'] as List?) ?? const []) {
        try {
          events.add(WorkerAppEvent.fromJson(Map<String, dynamic>.from(item as Map)));
        } catch (_) {
          // A corrupt entry must not discard the rest of the queue.
        }
      }
      return WorkerEventQueueSnapshot(
        events: events,
        nextSequence: (decoded['nextSequence'] as int?) ?? 0,
        droppedEvents: (decoded['droppedEvents'] as int?) ?? 0,
      );
    } catch (_) {
      return null;
    }
  }

  @override
  Future<void> save(WorkerEventQueueSnapshot snapshot) async {
    final tmp = File('${_file.path}.tmp');
    await tmp.writeAsString(
      jsonEncode({
        'nextSequence': snapshot.nextSequence,
        'droppedEvents': snapshot.droppedEvents,
        'events': [for (final event in snapshot.events) event.toJson()],
      }),
      flush: true,
    );
    await tmp.rename(_file.path);
  }
}

/// Sends one batch. Must throw when the server did not accept it.
typedef WorkerEventUploader =
    Future<void> Function(List<WorkerAppEvent> events, String idempotencyKey);

/// Whether the phone may upload now: radio online and an active worker session.
typedef WorkerEventUploadGate = bool Function();

/// Queues diagnostic events on the phone and uploads them in batches.
///
/// Recording never throws and never performs network I/O. Uploads happen only
/// when [WorkerEventUploadGate] allows it; a failed batch stays queued and is
/// retried after a growing delay. Upload failures are never recorded as new
/// events, so they cannot feed back into the queue.
class WorkerEventRecorder {
  WorkerEventRecorder({
    required WorkerEventQueueStore store,
    DateTime Function()? clock,
    Random? random,
    this.maxEvents = 2000,
    this.maxBytes = 1 << 20,
    this.batchSize = 200,
    this.flushInterval = const Duration(seconds: 60),
    this.urgentFlushDelay = const Duration(seconds: 2),
    this.persistDelay = const Duration(seconds: 1),
    this.initialBackoff = const Duration(seconds: 30),
    this.maxBackoff = const Duration(minutes: 15),
  }) : _store = store,
       _clock = clock ?? DateTime.now,
       _random = random ?? Random.secure();

  /// Process-wide recorder used by [WorkerPipelineLog]. Null until installed.
  static WorkerEventRecorder? instance;

  WorkerEventQueueStore _store;
  final DateTime Function() _clock;
  final Random _random;
  final int maxEvents;
  final int maxBytes;
  final int batchSize;
  final Duration flushInterval;
  final Duration urgentFlushDelay;
  final Duration persistDelay;
  final Duration initialBackoff;
  final Duration maxBackoff;

  final List<WorkerAppEvent> _queue = [];
  int _queueBytes = 0;
  int _nextSequence = 0;
  int _droppedEvents = 0;
  int _consecutiveFailures = 0;
  DateTime? _retryNotBefore;
  bool _flushInFlight = false;
  final String _sessionTag = DateTime.now().microsecondsSinceEpoch.toRadixString(36);

  WorkerEventUploader? _uploader;
  WorkerEventUploadGate? _canUpload;
  Timer? _flushTimer;
  Timer? _urgentTimer;
  Timer? _persistTimer;

  List<WorkerAppEvent> get pending => List.unmodifiable(_queue);
  int get droppedEvents => _droppedEvents;
  int get consecutiveFailures => _consecutiveFailures;
  DateTime? get retryNotBefore => _retryNotBefore;

  String? _activeAssignmentId;
  String? _activeTaskType;

  /// Stamps later events with this assignment when the caller omits one.
  /// Inference logs sit under the task that is running.
  void bindAssignment({required String assignmentId, String? taskType}) {
    _activeAssignmentId = assignmentId;
    _activeTaskType = taskType;
  }

  void clearAssignment(String assignmentId) {
    if (_activeAssignmentId == assignmentId) {
      _activeAssignmentId = null;
      _activeTaskType = null;
    }
  }

  /// Switches to [store] (for example once app-private storage is known),
  /// merging its persisted events ahead of the ones recorded so far.
  Future<void> useStore(WorkerEventQueueStore store) async {
    _store = store;
    await load();
    await persistNow();
  }

  Future<void> load() async {
    try {
      final snapshot = await _store.load();
      if (snapshot == null) {
        return;
      }
      // Events recorded before load (early boot) go after the persisted ones
      // and are renumbered so the per-device sequence keeps increasing.
      final early = List<WorkerAppEvent>.of(_queue);
      _nextSequence = snapshot.nextSequence;
      _queue
        ..clear()
        ..addAll(snapshot.events)
        ..addAll([for (final event in early) event.withSequence(_nextSequence++)]);
      _queueBytes = _queue.fold(0, (sum, event) => sum + event.approximateBytes);
      _droppedEvents += snapshot.droppedEvents;
      _enforceCaps();
    } catch (_) {
      // Diagnostics must never block app start.
    }
  }

  void record({
    required WorkerEventLevel level,
    required String phase,
    required String message,
    String? eventCode,
    WorkerEventOutcome outcome = WorkerEventOutcome.none,
    Object? error,
    StackTrace? stackTrace,
    String? errorCode,
    String? assignmentId,
    String? taskType,
    Duration? duration,
    Map<String, Object?> attributes = const {},
  }) {
    try {
      final sequence = _nextSequence++;
      final event = WorkerAppEvent(
        clientEventId: 'evt_${_sessionTag}_${sequence}_${_random.nextInt(1 << 32).toRadixString(36)}',
        sequence: sequence,
        occurredAt: _clock().toUtc(),
        level: level,
        phase: phase,
        message: WorkerEventSanitizer.message(
          error == null ? message : '$message: ${WorkerEventSanitizer.describeError(error)}',
        ),
        eventCode: eventCode,
        outcome: outcome,
        errorType: error?.runtimeType.toString(),
        errorCode: errorCode,
        stackTrace: WorkerEventSanitizer.stack(stackTrace),
        assignmentId: assignmentId ?? _activeAssignmentId,
        taskType: taskType ?? _activeTaskType,
        durationMs: duration?.inMilliseconds,
        attributes: WorkerEventSanitizer.attributes(attributes),
      );
      _queue.add(event);
      _queueBytes += event.approximateBytes;
      _enforceCaps();
      _schedulePersist();
      if (level == WorkerEventLevel.error || level == WorkerEventLevel.fatal) {
        _scheduleUrgentFlush();
      }
    } catch (_) {
      // Recording is best effort.
    }
  }

  /// Starts periodic uploads. [canUpload] is checked before every attempt.
  void attachUploader({
    required WorkerEventUploader uploader,
    required WorkerEventUploadGate canUpload,
  }) {
    _uploader = uploader;
    _canUpload = canUpload;
    _flushTimer?.cancel();
    _flushTimer = Timer.periodic(flushInterval, (_) => unawaited(flush()));
  }

  /// Uploads queued events in batches. Returns the number of events accepted.
  /// Never throws.
  Future<int> flush({bool ignoreBackoff = false}) async {
    final uploader = _uploader;
    final gate = _canUpload;
    if (uploader == null || gate == null || _flushInFlight || _queue.isEmpty) {
      return 0;
    }
    final now = _clock();
    if (!ignoreBackoff && _retryNotBefore != null && now.isBefore(_retryNotBefore!)) {
      return 0;
    }
    var gateOpen = false;
    try {
      gateOpen = gate();
    } catch (_) {
      gateOpen = false;
    }
    if (!gateOpen) {
      return 0;
    }
    _flushInFlight = true;
    var sent = 0;
    try {
      while (_queue.isNotEmpty) {
        final batch = _queue.take(batchSize).toList(growable: false);
        try {
          await uploader(batch, 'logs_${batch.first.clientEventId}_${batch.length}');
        } catch (_) {
          _consecutiveFailures++;
          final backoffMs = min(
            maxBackoff.inMilliseconds,
            initialBackoff.inMilliseconds * pow(2, _consecutiveFailures - 1).toInt(),
          );
          _retryNotBefore = _clock().add(Duration(milliseconds: backoffMs));
          break;
        }
        final sentIds = {for (final event in batch) event.clientEventId};
        _queue.removeWhere((event) => sentIds.contains(event.clientEventId));
        _queueBytes = _queue.fold(0, (sum, event) => sum + event.approximateBytes);
        sent += batch.length;
        _consecutiveFailures = 0;
        _retryNotBefore = null;
        // Reported only after a batch left the queue, so the notice itself
        // never evicts another event.
        if (_droppedEvents > 0) {
          final dropped = _droppedEvents;
          _droppedEvents = 0;
          record(
            level: WorkerEventLevel.warn,
            phase: 'BOOT',
            message: 'Local diagnostic queue was full; oldest events were dropped',
            eventCode: 'worker.events.dropped',
            attributes: {'droppedEvents': dropped},
          );
        }
      }
    } finally {
      _flushInFlight = false;
      if (sent > 0) {
        _schedulePersist();
      }
    }
    return sent;
  }

  /// Writes the queue now (for example when the app goes to background).
  Future<void> persistNow() async {
    _persistTimer?.cancel();
    _persistTimer = null;
    try {
      await _store.save(
        WorkerEventQueueSnapshot(
          events: List.of(_queue),
          nextSequence: _nextSequence,
          droppedEvents: _droppedEvents,
        ),
      );
    } catch (_) {
      // Disk errors must not affect the worker.
    }
  }

  void dispose() {
    _flushTimer?.cancel();
    _urgentTimer?.cancel();
    _persistTimer?.cancel();
    _flushTimer = null;
    _urgentTimer = null;
    _persistTimer = null;
    _uploader = null;
    _canUpload = null;
  }

  void _enforceCaps() {
    while (_queue.isNotEmpty && (_queue.length > maxEvents || _queueBytes > maxBytes)) {
      final removed = _queue.removeAt(0);
      _queueBytes -= removed.approximateBytes;
      _droppedEvents++;
    }
  }

  void _schedulePersist() {
    if (_persistTimer != null) {
      return;
    }
    _persistTimer = Timer(persistDelay, () {
      _persistTimer = null;
      unawaited(persistNow());
    });
  }

  void _scheduleUrgentFlush() {
    if (_uploader == null || _urgentTimer != null) {
      return;
    }
    _urgentTimer = Timer(urgentFlushDelay, () {
      _urgentTimer = null;
      unawaited(flush());
    });
  }
}
