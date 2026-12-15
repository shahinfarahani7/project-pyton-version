import 'dart:async';

import 'a51_rca_host_sample.dart';
import 'a51_rca_journal.dart';
import 'a51_rca_plan.dart';

/// Samples the process from the caller isolate, not from the native worker.
///
/// LiteRT-LM calls run inside [Isolate.run], so this timer keeps writing while
/// a native call is blocked. A hang on this same isolate still cannot sample;
/// the event written before that call is already on disk.
class A51RcaResourceMonitor {
  Timer? _timer;
  var _ticks = 0;
  var _thresholdEmitted = false;
  final Stopwatch _run = Stopwatch();

  bool get running => _timer != null;

  void start({
    required A51RcaJournal journal,
    required Future<A51RcaHostSample?> Function() readSample,
    Future<Map<String, Object?>> Function()? readPlatform,
    Duration interval = const Duration(seconds: 5),
  }) {
    _timer?.cancel();
    _ticks = 0;
    _thresholdEmitted = false;
    _run
      ..reset()
      ..start();
    _timer = Timer.periodic(interval, (_) {
      unawaited(_tick(journal, readSample, readPlatform));
    });
  }

  void stop() {
    _timer?.cancel();
    _timer = null;
    _run.stop();
  }

  Future<void> _tick(
    A51RcaJournal journal,
    Future<A51RcaHostSample?> Function() readSample,
    Future<Map<String, Object?>> Function()? readPlatform,
  ) async {
    _ticks += 1;
    final sample = await readSample();
    final platform = await readPlatform?.call() ?? const <String, Object?>{};
    journal.writeSample({
      'vmRssKb': sample?.vmRssKb,
      'pssKb': sample?.pssKb,
      'swapPssKb': sample?.smapsSwapKb,
      'minflt': sample?.minflt,
      'majflt': sample?.majflt,
      'threads': sample?.threadsListed,
      'cpuAffinity': sample?.cpusAllowed,
      'frequencyKhz': sample?.currentFrequencyKhz,
      'cpuTimeTicks': platform['cpuTimeTicks'],
      'memTotalKb': platform['memTotalKb'],
      'memAvailableKb': platform['memAvailableKb'],
      'batteryPercent': platform['batteryPercent'],
      'charging': platform['charging'],
      'thermal': platform['thermal'],
      'storageFreeBytes': platform['storageFreeBytes'],
      'unavailable': platform['unavailable'] ?? _unavailable(sample, platform),
    });
    if (_ticks % 6 == 0) {
      journal.write('WATCHDOG_TICK', fields: {'tick': _ticks});
    }
    if (!_thresholdEmitted &&
        _run.elapsed >= A51RcaMatrix.productionPrefillThreshold) {
      _thresholdEmitted = true;
      journal.write(
        'FIRST_TOKEN_THRESHOLD_EXCEEDED',
        severity: 'warn',
        fields: {
          'thresholdSeconds':
              A51RcaMatrix.productionPrefillThreshold.inSeconds,
          'prefillEnd': 'NOT_EXPOSED',
        },
      );
    }
  }

  List<String> _unavailable(
    A51RcaHostSample? sample,
    Map<String, Object?> platform,
  ) {
    final missing = <String>[];
    if (sample?.pssKb == null) {
      missing.add('pss');
    }
    if (sample?.currentFrequencyKhz.isEmpty ?? true) {
      missing.add('cpuFrequency');
    }
    if (platform['memAvailableKb'] == null) {
      missing.add('memAvailable');
    }
    if (platform['batteryPercent'] == null) {
      missing.add('battery');
    }
    if (platform['thermal'] == null) {
      missing.add('thermal');
    }
    if (platform['storageFreeBytes'] == null) {
      missing.add('storage');
    }
    return missing;
  }
}
