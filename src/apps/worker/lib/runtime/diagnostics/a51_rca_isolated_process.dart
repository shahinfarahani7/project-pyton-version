import 'dart:async';

/// Diagnostic-only child process. Production assignment does not use this.
abstract class A51RcaChildProcess {
  Stream<String> get messages;

  Future<void> requestCancel();

  Future<void> kill();

  Future<int?> get exitCode;
}

class A51RcaChildMessage {
  const A51RcaChildMessage({
    required this.epoch,
    required this.terminal,
    required this.kind,
  });

  final int epoch;
  final bool terminal;
  final String kind;

  static A51RcaChildMessage? parse(String line) {
    final parts = line.trim().split(' ');
    if (parts.length < 3 || parts.first != 'a51') {
      return null;
    }
    final epoch = int.tryParse(parts[1]);
    if (epoch == null) {
      return null;
    }
    return A51RcaChildMessage(
      epoch: epoch,
      kind: parts[2],
      terminal: parts[2] == 'terminal',
    );
  }
}

enum A51RcaIsolationStatus {
  completed,
  watchdogKilled,
  processDeath,
  cancelHangKilled,
  inFlight,
  cooldown,
  restartRefused,
}

class A51RcaIsolationReport {
  const A51RcaIsolationReport({
    required this.status,
    required this.epoch,
    required this.cancelReturned,
    required this.killed,
    required this.terminalCount,
    required this.ignoredLateMessages,
    required this.watchdogTicks,
  });

  final A51RcaIsolationStatus status;
  final int epoch;
  final bool cancelReturned;
  final bool killed;
  final int terminalCount;
  final int ignoredLateMessages;
  final int watchdogTicks;

  Map<String, Object?> toJson() => <String, Object?>{
        'schema': 'a51-rca-isolation-v2',
        'status': status.name,
        'epoch': epoch,
        'cancelReturned': cancelReturned,
        'killed': killed,
        'terminalCount': terminalCount,
        'ignoredLateMessages': ignoredLateMessages,
        'watchdogTicks': watchdogTicks,
      };
}

/// Parent watchdog. A hung [A51RcaChildProcess.requestCancel] is not awaited.
class A51RcaIsolatedProcess {
  A51RcaIsolatedProcess({
    required this.spawn,
    this.failureLimit = 2,
    this.afterListen,
  });

  final Future<A51RcaChildProcess> Function() spawn;
  final int failureLimit;
  final void Function(A51RcaChildProcess child)? afterListen;
  final Set<String> _cooled = <String>{};
  int _failures = 0;
  bool _busy = false;
  bool _restartRefused = false;

  bool isCooled(String modelSha256) => _cooled.contains(modelSha256);

  Future<A51RcaIsolationReport> run({
    required int epoch,
    required String modelSha256,
    required Duration watchdog,
    void Function()? onWatchdog,
  }) async {
    if (_restartRefused) {
      return A51RcaIsolationReport(
        status: A51RcaIsolationStatus.restartRefused,
        epoch: epoch,
        cancelReturned: false,
        killed: false,
        terminalCount: 0,
        ignoredLateMessages: 0,
        watchdogTicks: 0,
      );
    }
    if (_busy) {
      return A51RcaIsolationReport(
        status: A51RcaIsolationStatus.inFlight,
        epoch: epoch,
        cancelReturned: false,
        killed: false,
        terminalCount: 0,
        ignoredLateMessages: 0,
        watchdogTicks: 0,
      );
    }
    if (_cooled.contains(modelSha256)) {
      return A51RcaIsolationReport(
        status: A51RcaIsolationStatus.cooldown,
        epoch: epoch,
        cancelReturned: false,
        killed: false,
        terminalCount: 0,
        ignoredLateMessages: 0,
        watchdogTicks: 0,
      );
    }
    _busy = true;
    final child = await spawn();
    final done = Completer<A51RcaIsolationStatus>();
    var cancelReturned = false;
    var killed = false;
    var terminalCount = 0;
    var ignoredLate = 0;
    var ticks = 0;
    var cancelStarted = false;

    Future<void> stopChild(A51RcaIsolationStatus status) async {
      if (!cancelStarted) {
        cancelStarted = true;
        unawaited(child.requestCancel().then((_) {
          cancelReturned = true;
        }));
      }
      try {
        await child.kill();
        killed = true;
      } catch (_) {
        _restartRefused = true;
      }
      if (!done.isCompleted) {
        done.complete(status);
      }
    }

    final subscription = child.messages.listen((line) {
      final message = A51RcaChildMessage.parse(line);
      if (message == null || message.epoch != epoch) {
        ignoredLate += 1;
        return;
      }
      if (!message.terminal) {
        return;
      }
      terminalCount += 1;
      if (terminalCount == 1 && !done.isCompleted) {
        done.complete(A51RcaIsolationStatus.completed);
      }
    });
    afterListen?.call(child);
    final timer = Timer.periodic(watchdog, (_) {
      ticks += 1;
      onWatchdog?.call();
      if (ticks == 1 && !done.isCompleted) {
        unawaited(stopChild(A51RcaIsolationStatus.watchdogKilled));
      }
    });
    unawaited(child.exitCode.then((code) {
      if (code != null && code != 0 && !done.isCompleted) {
        done.complete(A51RcaIsolationStatus.processDeath);
      }
    }));

    final status = await done.future;
    timer.cancel();
    await subscription.cancel();
    if (status != A51RcaIsolationStatus.completed) {
      _failures += 1;
      if (_failures >= failureLimit) {
        _cooled.add(modelSha256);
      }
      if (status == A51RcaIsolationStatus.watchdogKilled && !cancelReturned) {
        // The cancel future is still pending. The status name stays
        // watchdogKilled; callers that need the hang distinction read
        // cancelReturned.
      }
    }
    _busy = false;
    final hungCancel = status == A51RcaIsolationStatus.watchdogKilled && !cancelReturned;
    return A51RcaIsolationReport(
      status: hungCancel ? A51RcaIsolationStatus.cancelHangKilled : status,
      epoch: epoch,
      cancelReturned: cancelReturned,
      killed: killed,
      terminalCount: terminalCount,
      ignoredLateMessages: ignoredLate,
      watchdogTicks: ticks,
    );
  }
}
