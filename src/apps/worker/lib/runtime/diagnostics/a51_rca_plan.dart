import '../../models/worker_model_catalog.dart';

/// Compile-time switches for the Galaxy A51 diagnostic.
///
/// Both default off. Assignment, settlement, and the production adapter do
/// not read them. [containmentEnabled] does not start a second process.
abstract final class A51RcaFlags {
  static const enabled = bool.fromEnvironment(
    'WORKER_A51_RCA',
    defaultValue: false,
  );

  static const containmentEnabled = bool.fromEnvironment(
    'WORKER_A51_RCA_CONTAINMENT',
    defaultValue: false,
  );

  /// Package pin of flutter_gemma_litertlm 1.3.1. Not read from the device.
  static const pinnedNativeVersion = '0.14.0';
}

abstract final class A51RcaMarks {
  static const engineInitStart = 'ENGINE_INIT_START';
  static const engineInitEnd = 'ENGINE_INIT_END';
  static const sessionCreateStart = 'SESSION_CREATE_START';
  static const sessionCreateEnd = 'SESSION_CREATE_END';
  static const tokenizationStart = 'TOKENIZATION_START';
  static const tokenizationEnd = 'TOKENIZATION_END';
  static const prefillStart = 'PREFILL_START';
  static const prefillEnd = 'PREFILL_END';
  static const decodeStart = 'DECODE_START';
  static const firstRawToken = 'FIRST_RAW_TOKEN';
  static const firstStreamCallback = 'FIRST_STREAM_CALLBACK';
  static const firstVisibleToken = 'FIRST_VISIBLE_TOKEN';
  static const decodeEnd = 'DECODE_END';
  static const cancelRequested = 'CANCEL_REQUESTED';
  static const cancelAcknowledged = 'CANCEL_ACKNOWLEDGED';
  static const nativeTerminated = 'NATIVE_TERMINATED';
}

/// Monotonic timestamps from the start of one diagnostic attempt.
class A51RcaTrace {
  A51RcaTrace() : _clock = Stopwatch()..start();

  final Stopwatch _clock;
  final Map<String, int> microseconds = <String, int>{};

  void mark(String name) {
    microseconds.putIfAbsent(name, () => _clock.elapsedMicroseconds);
  }

  bool has(String name) => microseconds.containsKey(name);

  int? at(String name) => microseconds[name];
}

enum A51RcaMode { syncPrefillDecode, streaming, blockingMessage }

/// One diagnostic cell. [cpuThreads] null means the native default.
class A51RcaCell {
  const A51RcaCell({
    required this.contextTokens,
    required this.outputTokens,
    required this.mode,
    this.cpuThreads,
    this.warm = false,
    this.prefillChunkSize,
  });

  final int contextTokens;
  final int? cpuThreads;
  final int outputTokens;
  final A51RcaMode mode;
  final bool warm;
  final int? prefillChunkSize;

  bool get isProbe => prefillChunkSize != null;

  A51RcaCell asCold() => A51RcaCell(
    contextTokens: contextTokens,
    outputTokens: outputTokens,
    mode: mode,
    cpuThreads: cpuThreads,
    prefillChunkSize: prefillChunkSize,
  );

  A51RcaCell asWarm() => A51RcaCell(
    contextTokens: contextTokens,
    outputTokens: outputTokens,
    mode: mode,
    cpuThreads: cpuThreads,
    warm: true,
    prefillChunkSize: prefillChunkSize,
  );
}

enum A51RcaCellVerdict { runnable, probe, runtimeUnsupported, notInMatrix }

class A51RcaClassification {
  const A51RcaClassification(this.verdict, this.reason);

  final A51RcaCellVerdict verdict;
  final String reason;

  bool get mayCallNative =>
      verdict == A51RcaCellVerdict.runnable ||
      verdict == A51RcaCellVerdict.probe;
}

abstract final class A51RcaMatrix {
  static const runnableContextTokens = <int>[1024, 1536];
  static const followUpContextTokens = <int>[2048];
  static const runnableOutputTokens = <int>[1, 8, 16];
  static const productionPrefillThreshold = Duration(seconds: 120);

  static A51RcaClassification classify(
    A51RcaCell cell, {
    bool baselineSucceeded = false,
  }) {
    if (cell.cpuThreads != null) {
      return const A51RcaClassification(
        A51RcaCellVerdict.runtimeUnsupported,
        'LiteRT-LM 0.14.0 has no CPU thread-count setter. '
        'Requested thread counts are not sent to native.',
      );
    }
    if (cell.contextTokens == 256 || cell.contextTokens == 512) {
      return const A51RcaClassification(
        A51RcaCellVerdict.runtimeUnsupported,
        'flutter_gemma_litertlm 1.3.1 clamps context below 1024 up to 1024, '
        'and the package documents that 512 crashes KV allocation. '
        '256 and 512 are not sent to native.',
      );
    }
    final contextAllowed = runnableContextTokens.contains(cell.contextTokens) ||
        (baselineSucceeded &&
            followUpContextTokens.contains(cell.contextTokens));
    if (!contextAllowed) {
      final followUp = followUpContextTokens.contains(cell.contextTokens)
          ? ' Context ${cell.contextTokens} waits until a 1024 or 1536 baseline succeeds.'
          : '';
      return A51RcaClassification(
        A51RcaCellVerdict.notInMatrix,
        'Context ${cell.contextTokens} is outside the diagnostic matrix '
        '(1024 and 1536). It is not sent to native.$followUp',
      );
    }
    if (!runnableOutputTokens.contains(cell.outputTokens)) {
      return A51RcaClassification(
        A51RcaCellVerdict.notInMatrix,
        'Output token count ${cell.outputTokens} is outside 1, 8, and 16.',
      );
    }
    if (cell.prefillChunkSize != null) {
      return A51RcaClassification(
        A51RcaCellVerdict.probe,
        'Prefill chunk probe of ${cell.prefillChunkSize}. '
        'Production never calls set_prefill_chunk_size.',
      );
    }
    return const A51RcaClassification(A51RcaCellVerdict.runnable, 'runnable');
  }
}

abstract final class A51RcaPrompts {
  static const plain = 'Reply with the word ok.';
}

abstract final class A51RcaModelCheck {
  static bool matches({required int length, required String sha256}) {
    return length == WorkerModelCatalog.knownGeneralArtifactSizeBytes &&
        sha256.trim().toLowerCase() ==
            WorkerModelCatalog.knownGeneralArtifactSha256;
  }
}
