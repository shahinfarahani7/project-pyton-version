import 'package:edgemint_worker/contracts/worker_task_request.dart';
import 'package:edgemint_worker/runtime/server_clock.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  tearDown(ServerClock.debugReset);

  test('a fast device clock does not expire a deadline the server still has open', () {
    final deviceNow = DateTime.now().toUtc();
    final serverNow = deviceNow.subtract(const Duration(minutes: 12));
    ServerClock.noteHeader(
      serverNow.toIso8601String(),
      deviceNow: () => deviceNow,
    );

    final deadline = ServerClock.now().add(const Duration(minutes: 5));
    final request = WorkerTaskRequest(
      schemaVersion: '1',
      taskId: 'tsk_clock',
      idempotencyKey: 'idem',
      type: 'text.direct.v1',
      input: const WorkerTaskInput(text: 'hi'),
      deadlineAt: deadline,
    );

    expect(DateTime.now().toUtc().isAfter(deadline), isTrue);
    expect(request.isExpiredAt(ServerClock.now()), isFalse);
  });

  test('an unsynced clock matches the device until a server header arrives', () {
    ServerClock.debugReset();
    expect(ServerClock.isSynced, isFalse);
    final skew = DateTime.now().toUtc().difference(ServerClock.now()).inSeconds.abs();
    expect(skew, lessThan(2));
  });
}
