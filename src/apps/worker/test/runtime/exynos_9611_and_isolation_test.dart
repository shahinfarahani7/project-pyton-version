import 'dart:async';

import 'package:edgemint_worker/runtime/device_capability_profile.dart';
import 'package:edgemint_worker/runtime/device_inference_policy_config.dart';
import 'package:edgemint_worker/runtime/diagnostics/a51_rca_isolated_process.dart';
import 'package:edgemint_worker/runtime/diagnostics/exynos_9611_profile.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Exynos 9611 band representatives are A73 plus A53, not A78', () {
    final variants = <DeviceCapabilityProfile>[
      Exynos9611Profiles.marketed4Gb(),
      Exynos9611Profiles.marketed6Gb(),
      Exynos9611Profiles.marketed8Gb(),
    ];
    expect(
      variants.map((profile) => profile.totalRamMb).toSet(),
      hasLength(3),
    );
    for (final profile in variants) {
      expect(profile.model, 'SM-A515F');
      expect(profile.cpuPartIds, <int>[0xD09, 0xD03]);
      expect(profile.cpuClass, CpuClass.c1);
      expect(profile.cpuPartIds, isNot(contains(0xD41)));
    }
    expect(
      DeviceTierLookup.policy(
        totalRamMb: Exynos9611Profiles.marketed4Gb().totalRamMb,
        cpuClass: Exynos9611Profiles.marketed4Gb().cpuClass,
      ).contextTokens,
      1024,
    );
    expect(
      DeviceTierLookup.policy(
        totalRamMb: Exynos9611Profiles.marketed6Gb().totalRamMb,
        cpuClass: Exynos9611Profiles.marketed6Gb().cpuClass,
      ).contextTokens,
      1536,
    );
    expect(
      DeviceTierLookup.policy(
        totalRamMb: Exynos9611Profiles.marketed8Gb().totalRamMb,
        cpuClass: Exynos9611Profiles.marketed8Gb().cpuClass,
      ).contextTokens,
      2048,
    );
  });

  test('synthetic A73/A53 cpuinfo has NEON and not DotProd, I8MM, or FP16', () {
    const cpuinfo = '''
processor	: 0
CPU implementer	: 0x41
CPU architecture: 8
CPU part	: 0xd09
Features	: fp asimd evtstrm aes pmull sha1 sha2 crc32

processor	: 4
CPU implementer	: 0x41
CPU part	: 0xd03
Features	: fp asimd evtstrm aes pmull sha1 sha2 crc32
''';
    final features = A51RcaCpuFeatures.parse(cpuinfo);
    expect(features.neon, isTrue);
    expect(features.dotProd, isFalse);
    expect(features.i8mm, isFalse);
    expect(features.fp16Arithmetic, isFalse);
    expect(features.partIds, <int>[0xd09, 0xd03]);
    expect(features.implementerIds, <int>[0x41, 0x41]);
  });

  test('the watchdog returns while cancellation is still hung', () async {
    final ticks = <int>[];
    final supervisor = A51RcaIsolatedProcess(
      spawn: () async => _FakeChild(hangCancel: true),
    );
    final report = await supervisor.run(
      epoch: 1,
      modelSha256: 'model',
      watchdog: const Duration(milliseconds: 20),
      onWatchdog: () => ticks.add(1),
    );
    expect(report.status, A51RcaIsolationStatus.cancelHangKilled);
    expect(report.cancelReturned, isFalse);
    expect(report.killed, isTrue);
    expect(ticks, isNotEmpty);
    expect(report.toJson()['status'], 'cancelHangKilled');
  });

  test('an inference hang is killed without a second live attempt', () async {
    final supervisor = A51RcaIsolatedProcess(
      spawn: () async => _FakeChild(),
    );
    final first = supervisor.run(
      epoch: 1,
      modelSha256: 'model',
      watchdog: const Duration(milliseconds: 400),
    );
    await Future<void>.delayed(const Duration(milliseconds: 10));
    final second = await supervisor.run(
      epoch: 2,
      modelSha256: 'model',
      watchdog: const Duration(milliseconds: 20),
    );
    expect(second.status, A51RcaIsolationStatus.inFlight);
    final finished = await first;
    expect(finished.status, A51RcaIsolationStatus.watchdogKilled);
    expect(finished.cancelReturned, isTrue);
  });

  test('process death, duplicate terminals, and late epochs are contained', () async {
    final child = _FakeChild();
    final supervisor = A51RcaIsolatedProcess(
      failureLimit: 1,
      spawn: () async => child,
      afterListen: (_) {
        child.controller.add('a51 3 terminal');
        child.controller.add('a51 3 terminal');
        child.controller.add('a51 1 terminal');
      },
    );
    final report = await supervisor.run(
      epoch: 3,
      modelSha256: 'model',
      watchdog: const Duration(seconds: 2),
    );
    expect(report.status, A51RcaIsolationStatus.completed);
    expect(report.terminalCount, 2);
    expect(report.ignoredLateMessages, 1);

    final death = A51RcaIsolatedProcess(
      failureLimit: 1,
      spawn: () async => _FakeChild(exitStatus: 9),
    );
    final died = await death.run(
      epoch: 4,
      modelSha256: 'model',
      watchdog: const Duration(seconds: 2),
    );
    expect(died.status, A51RcaIsolationStatus.processDeath);
    final cooled = await death.run(
      epoch: 5,
      modelSha256: 'model',
      watchdog: const Duration(seconds: 2),
    );
    expect(cooled.status, A51RcaIsolationStatus.cooldown);
  });

  test('a failed kill refuses the next restart', () async {
    final supervisor = A51RcaIsolatedProcess(
      spawn: () async => _FakeChild(failKill: true),
    );
    final report = await supervisor.run(
      epoch: 1,
      modelSha256: 'model',
      watchdog: const Duration(milliseconds: 20),
    );
    expect(report.killed, isFalse);
    final again = await supervisor.run(
      epoch: 2,
      modelSha256: 'other',
      watchdog: const Duration(milliseconds: 20),
    );
    expect(again.status, A51RcaIsolationStatus.restartRefused);
  });
}

class _FakeChild implements A51RcaChildProcess {
  _FakeChild({
    this.hangCancel = false,
    this.failKill = false,
    this.exitStatus,
  }) {
    if (exitStatus != null) {
      scheduleMicrotask(() => exit.complete(exitStatus));
    }
  }

  final bool hangCancel;
  final bool failKill;
  final int? exitStatus;
  final controller = StreamController<String>(sync: true);
  final exit = Completer<int?>();
  var killed = false;

  @override
  Stream<String> get messages => controller.stream;

  @override
  Future<int?> get exitCode => exit.future;

  @override
  Future<void> requestCancel() {
    if (hangCancel) {
      return Completer<void>().future;
    }
    return Future<void>.value();
  }

  @override
  Future<void> kill() async {
    if (failKill) {
      throw StateError('kill failed');
    }
    killed = true;
  }
}
