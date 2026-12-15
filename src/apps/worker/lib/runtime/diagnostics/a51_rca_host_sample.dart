/// /proc and sysfs fields for one diagnostic sample.
///
/// Missing files stay null. This parser does not infer XNNPACK kernels or
/// symbolized native frames.
class A51RcaHostSample {
  const A51RcaHostSample({
    this.vmRssKb,
    this.vmSwapKb,
    this.pssKb,
    this.smapsRssKb,
    this.smapsSwapKb,
    this.minflt,
    this.majflt,
    this.threadsListed,
    this.cpusAllowed,
    this.voluntaryContextSwitches,
    this.nonvoluntaryContextSwitches,
    this.currentFrequencyKhz = const <int>[],
    this.threads = const <A51RcaThreadSample>[],
    this.readError,
  });

  final int? vmRssKb;
  final int? vmSwapKb;
  final int? pssKb;
  final int? smapsRssKb;
  final int? smapsSwapKb;
  final int? minflt;
  final int? majflt;
  final int? threadsListed;
  final String? cpusAllowed;
  final int? voluntaryContextSwitches;
  final int? nonvoluntaryContextSwitches;
  final List<int> currentFrequencyKhz;
  final List<A51RcaThreadSample> threads;
  final String? readError;

  bool get symbolizedBacktrace => threads.any((thread) => thread.stack != null);

  static A51RcaHostSample fromParts({
    String? status,
    String? stat,
    String? smapsRollup,
    List<int> currentFrequencyKhz = const <int>[],
    List<A51RcaThreadSample> threads = const <A51RcaThreadSample>[],
    String? readError,
  }) {
    final statusFields = _statusMap(status);
    final procStat = _parseStat(stat);
    final rollup = _kbMap(smapsRollup);
    return A51RcaHostSample(
      vmRssKb: _kb(statusFields['vmrss']),
      vmSwapKb: _kb(statusFields['vmswap']),
      pssKb: rollup['pss'],
      smapsRssKb: rollup['rss'],
      smapsSwapKb: rollup['swap'],
      minflt: procStat?.minflt,
      majflt: procStat?.majflt,
      threadsListed: int.tryParse(statusFields['threads'] ?? ''),
      cpusAllowed: statusFields['cpus_allowed_list'],
      voluntaryContextSwitches: int.tryParse(
        statusFields['voluntary_ctxt_switches'] ?? '',
      ),
      nonvoluntaryContextSwitches: int.tryParse(
        statusFields['nonvoluntary_ctxt_switches'] ?? '',
      ),
      currentFrequencyKhz: currentFrequencyKhz,
      threads: threads,
      readError: readError,
    );
  }

  static A51RcaHostSample fromChannel(Map<Object?, Object?> raw) {
    final threads = <A51RcaThreadSample>[];
    final listed = raw['threads'];
    if (listed is List) {
      for (final item in listed) {
        if (item is! Map) {
          continue;
        }
        final parsed = A51RcaThreadSample.parse(
          tid: item['tid']?.toString() ?? '',
          stat: item['stat'] as String?,
          status: item['status'] as String?,
          wchan: item['wchan'] as String?,
          stack: item['stack'] as String?,
        );
        if (parsed != null) {
          threads.add(parsed);
        }
      }
    }
    return fromParts(
      status: raw['status'] as String?,
      stat: raw['stat'] as String?,
      smapsRollup: raw['smapsRollup'] as String?,
      currentFrequencyKhz: _intList(raw['currentFrequencyKhz']),
      threads: threads,
      readError: raw['error'] as String?,
    );
  }

  /// Per-thread user+system tick delta. Threads missing from either sample
  /// are omitted.
  static Map<int, int> threadCpuTickDelta(
    A51RcaHostSample before,
    A51RcaHostSample after,
  ) {
    final earlier = <int, int>{};
    for (final thread in before.threads) {
      final ticks = thread.cpuTicks;
      if (ticks != null) {
        earlier[thread.tid] = ticks;
      }
    }
    final delta = <int, int>{};
    for (final thread in after.threads) {
      final ticks = thread.cpuTicks;
      final start = earlier[thread.tid];
      if (ticks == null || start == null) {
        continue;
      }
      delta[thread.tid] = ticks - start;
    }
    return delta;
  }
}

class A51RcaThreadSample {
  const A51RcaThreadSample({
    required this.tid,
    this.state,
    this.utime,
    this.stime,
    this.processor,
    this.wchan,
    this.cpusAllowed,
    this.stack,
  });

  final int tid;
  final String? state;
  final int? utime;
  final int? stime;
  final int? processor;
  final String? wchan;
  final String? cpusAllowed;
  final String? stack;

  int? get cpuTicks {
    final user = utime;
    final system = stime;
    if (user == null || system == null) {
      return null;
    }
    return user + system;
  }

  static A51RcaThreadSample? parse({
    required String tid,
    String? stat,
    String? status,
    String? wchan,
    String? stack,
  }) {
    final id = int.tryParse(tid.trim());
    if (id == null) {
      return null;
    }
    final parsed = _parseStat(stat);
    final fields = _statusMap(status);
    final cleanedWchan = _blankToNull(wchan);
    final cleanedStack = _blankToNull(stack);
    return A51RcaThreadSample(
      tid: id,
      state: parsed?.state,
      utime: parsed?.utime,
      stime: parsed?.stime,
      processor: parsed?.processor,
      wchan: cleanedWchan,
      cpusAllowed: fields['cpus_allowed_list'],
      stack: cleanedStack,
    );
  }
}

class _ProcStat {
  const _ProcStat({
    required this.state,
    required this.minflt,
    required this.majflt,
    required this.utime,
    required this.stime,
    required this.processor,
  });

  final String state;
  final int? minflt;
  final int? majflt;
  final int? utime;
  final int? stime;
  final int? processor;
}

_ProcStat? _parseStat(String? stat) {
  if (stat == null || stat.isEmpty) {
    return null;
  }
  final close = stat.lastIndexOf(')');
  if (close < 0 || close + 2 >= stat.length) {
    return null;
  }
  final fields = stat.substring(close + 2).trim().split(RegExp(r'\s+'));
  if (fields.isEmpty) {
    return null;
  }
  return _ProcStat(
    state: fields[0],
    minflt: fields.length > 7 ? int.tryParse(fields[7]) : null,
    majflt: fields.length > 9 ? int.tryParse(fields[9]) : null,
    utime: fields.length > 11 ? int.tryParse(fields[11]) : null,
    stime: fields.length > 12 ? int.tryParse(fields[12]) : null,
    processor: fields.length > 36 ? int.tryParse(fields[36]) : null,
  );
}

Map<String, String> _statusMap(String? status) {
  final fields = <String, String>{};
  if (status == null) {
    return fields;
  }
  for (final line in status.split('\n')) {
    final separator = line.indexOf(':');
    if (separator < 0) {
      continue;
    }
    final key = line.substring(0, separator).trim().toLowerCase();
    final value = line.substring(separator + 1).trim();
    fields[key] = value;
  }
  return fields;
}

Map<String, int> _kbMap(String? text) {
  final fields = <String, int>{};
  if (text == null) {
    return fields;
  }
  for (final line in text.split('\n')) {
    final separator = line.indexOf(':');
    if (separator < 0) {
      continue;
    }
    final key = line.substring(0, separator).trim().toLowerCase();
    final kb = _kb(line.substring(separator + 1).trim());
    if (kb != null) {
      fields[key] = kb;
    }
  }
  return fields;
}

int? _kb(String? value) {
  if (value == null || value.isEmpty) {
    return null;
  }
  final token = value.split(RegExp(r'\s+')).first;
  return int.tryParse(token);
}

List<int> _intList(Object? raw) {
  if (raw is! List) {
    return const <int>[];
  }
  final values = <int>[];
  for (final item in raw) {
    if (item is int) {
      values.add(item);
    } else if (item is num) {
      values.add(item.toInt());
    }
  }
  return values;
}

String? _blankToNull(String? value) {
  if (value == null) {
    return null;
  }
  final trimmed = value.trim();
  if (trimmed.isEmpty || trimmed == '0') {
    return null;
  }
  return trimmed;
}
