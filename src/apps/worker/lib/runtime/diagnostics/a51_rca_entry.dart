import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/services.dart';

import 'a51_rca_containment.dart';
import 'a51_rca_harness.dart';
import 'a51_rca_host_sample.dart';
import 'a51_rca_litert_native.dart';
import 'a51_rca_plan.dart';

/// Device entry for the A51 diagnostic.
///
/// Returns immediately unless the binary was built with
/// `--dart-define=WORKER_A51_RCA=true`. Assignment does not call this.
Future<A51RcaRunReport> runGalaxyA51Rca({
  required A51RcaCell cell,
  required File modelFile,
  A51RcaNative? native,
  Future<A51RcaHostSample?> Function()? readHost,
  String? cacheDir,
  bool baselineSucceeded = false,
}) async {
  if (!A51RcaFlags.enabled) {
    return A51RcaRunReport.disabled(
      processIsolationEnabled: A51RcaFlags.containmentEnabled,
    );
  }
  final length = await modelFile.length();
  final digest = await _sha256(modelFile);
  final directory = cacheDir ??
      '${modelFile.parent.path}/a51-rca-${DateTime.now().microsecondsSinceEpoch}';
  return A51RcaHarness.execute(
    cell: cell,
    modelBytes: length,
    modelSha256: digest,
    modelPath: modelFile.path,
    cacheDir: directory,
    native: native ?? A51RcaLitertNative(),
    containment: A51RcaContainment(enabled: true),
    readHost: readHost ?? _readPlatformHost,
    baselineSucceeded: baselineSucceeded,
  );
}

Future<List<A51RcaRunReport>> runGalaxyA51RcaColdThenWarm({
  required A51RcaCell cell,
  required File modelFile,
  A51RcaNative? native,
  Future<A51RcaHostSample?> Function()? readHost,
  String? cacheDir,
}) async {
  if (!A51RcaFlags.enabled) {
    return <A51RcaRunReport>[
      A51RcaRunReport.disabled(
        processIsolationEnabled: A51RcaFlags.containmentEnabled,
      ),
    ];
  }
  final length = await modelFile.length();
  final digest = await _sha256(modelFile);
  final directory = cacheDir ??
      '${modelFile.parent.path}/a51-rca-${DateTime.now().microsecondsSinceEpoch}';
  return A51RcaHarness.executeColdThenWarm(
    cell: cell,
    modelBytes: length,
    modelSha256: digest,
    modelPath: modelFile.path,
    cacheDir: directory,
    native: native ?? A51RcaLitertNative(),
    containment: A51RcaContainment(enabled: true),
    readHost: readHost ?? _readPlatformHost,
  );
}

Future<String> a51RcaSha256(File file) => _sha256(file);

Future<String> _sha256(File file) async {
  final digest = await sha256.bind(file.openRead()).first;
  return digest.toString();
}

Future<A51RcaHostSample?> _readPlatformHost() async {
  try {
    const channel = MethodChannel('io.edgemint/worker_runtime');
    final raw = await channel.invokeMethod<Map<Object?, Object?>>(
      'readDiagnosticHostSample',
    );
    if (raw == null) {
      return null;
    }
    return A51RcaHostSample.fromChannel(raw);
  } catch (_) {
    return null;
  }
}
