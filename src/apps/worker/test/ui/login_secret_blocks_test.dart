import 'package:edgemint_worker/ui/login_secret_blocks.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('groups an email code by its digit count', () {
    expect(characterBlockSizes(6), [3, 3]);
    expect(characterBlockSizes(9), [3, 3, 3]);
    expect(characterBlockSizes(5), [3, 2]);
    expect(characterBlockSizes(4), [4]);
    expect(characterBlockSizes(7), [4, 3]);
    for (final length in [1, 4, 5, 6, 7, 8, 9]) {
      expect(
        characterBlockSizes(length).fold(0, (sum, size) => sum + size),
        length,
      );
    }
  });
}
