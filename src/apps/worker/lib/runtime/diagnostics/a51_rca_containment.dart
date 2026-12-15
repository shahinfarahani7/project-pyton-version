import '../worker_inference_gate.dart';

/// In-process guard for a diagnostic attempt.
///
/// [enabled] defaults false. Assignment does not construct this object.
/// An enabled instance enforces one in-flight attempt, a generation epoch,
/// and a per-model cooldown. It does not price, settle, or change a lease.
class A51RcaContainment {
  A51RcaContainment({this.enabled = false});

  final bool enabled;
  final Set<String> _cooledModels = <String>{};
  A51RcaAttempt? _inFlight;
  int _nextEpoch = 1;
  bool _engineReusable = true;
  bool _stopUnconfirmed = false;

  bool get engineReusable => _engineReusable;

  bool get stopUnconfirmed => _stopUnconfirmed;

  bool isCooled(String modelSha256) => _cooledModels.contains(modelSha256);

  A51RcaAttempt beginAttempt({
    required String taskId,
    required String idempotencyKey,
    required String modelSha256,
  }) {
    if (!enabled) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.containmentOff,
        'Diagnostic containment is off.',
      );
    }
    if (_stopUnconfirmed || !_engineReusable) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.engineRetired,
        'The engine is not reusable after an unconfirmed cancel or a failed native attempt.',
      );
    }
    if (_inFlight != null) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.inFlight,
        'An inference attempt is already active.',
      );
    }
    if (_cooledModels.contains(modelSha256)) {
      throw A51RcaContainmentException(
        A51RcaContainmentReason.cooldown,
        'Model $modelSha256 is in cooldown.',
      );
    }
    final attempt = A51RcaAttempt(
      epoch: _nextEpoch,
      taskId: taskId,
      idempotencyKey: idempotencyKey,
      modelSha256: modelSha256,
    );
    _nextEpoch += 1;
    _inFlight = attempt;
    return attempt;
  }

  /// True only for the in-flight epoch and its idempotency key.
  ///
  /// A late callback from an older epoch cannot settle a newer attempt.
  /// This does not call the completion API.
  bool settle({required int epoch, required String idempotencyKey}) {
    final current = _inFlight;
    if (current == null) {
      return false;
    }
    return current.epoch == epoch && current.idempotencyKey == idempotencyKey;
  }

  void complete(int epoch) {
    if (_inFlight?.epoch == epoch) {
      _inFlight = null;
    }
  }

  void markStopUnconfirmed(int epoch) {
    if (!enabled) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.containmentOff,
        'Diagnostic containment is off.',
      );
    }
    if (_inFlight?.epoch != epoch) {
      return;
    }
    _inFlight = null;
    _engineReusable = false;
    _stopUnconfirmed = true;
    WorkerInferenceGate.instance.markStopUnconfirmed(
      'a51_rca epoch=$epoch',
    );
  }

  void cooldownModel(String modelSha256) {
    if (!enabled) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.containmentOff,
        'Diagnostic containment is off.',
      );
    }
    _cooledModels.add(modelSha256);
  }

  void retireEngine() {
    if (!enabled) {
      throw const A51RcaContainmentException(
        A51RcaContainmentReason.containmentOff,
        'Diagnostic containment is off.',
      );
    }
    _engineReusable = false;
  }
}

class A51RcaAttempt {
  const A51RcaAttempt({
    required this.epoch,
    required this.taskId,
    required this.idempotencyKey,
    required this.modelSha256,
  });

  final int epoch;
  final String taskId;
  final String idempotencyKey;
  final String modelSha256;
}

enum A51RcaContainmentReason {
  containmentOff,
  engineRetired,
  inFlight,
  cooldown,
}

class A51RcaContainmentException implements Exception {
  const A51RcaContainmentException(this.reason, this.message);

  final A51RcaContainmentReason reason;
  final String message;

  @override
  String toString() => message;
}
