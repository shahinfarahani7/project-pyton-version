/// Server UTC, learned from the `X-Server-Time` response header.
///
/// Deadline, lease, and session checks use this clock. Until a response
/// arrives, [now] matches the device clock.
abstract final class ServerClock {
  static Duration _offset = Duration.zero;
  static var _synced = false;

  static bool get isSynced => _synced;

  static DateTime now() {
    final deviceNow = DateTime.now().toUtc();
    if (!_synced) {
      return deviceNow;
    }
    return deviceNow.add(_offset);
  }

  static void noteHeader(String? value, {DateTime Function()? deviceNow}) {
    final raw = value?.trim();
    if (raw == null || raw.isEmpty) {
      return;
    }
    final server = DateTime.tryParse(raw);
    if (server == null) {
      return;
    }
    final device = (deviceNow ?? DateTime.now).call().toUtc();
    _offset = server.toUtc().difference(device);
    _synced = true;
  }

  static void debugReset() {
    _offset = Duration.zero;
    _synced = false;
  }
}
