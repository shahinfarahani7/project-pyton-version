/// Group widths for an email verification code of [length] digits.
///
/// Multiples of 3 use blocks of 3 (6 → 3+3, 9 → 3+3+3).
/// Multiples of 4 use blocks of 4. Other lengths mix 4 and 3, and 5 is 3+2.
List<int> characterBlockSizes(int length) {
  if (length <= 0) return const [];
  if (length <= 4) return [length];
  if (length % 3 == 0) return List.filled(length ~/ 3, 3);
  if (length % 4 == 0) return List.filled(length ~/ 4, 4);
  if (length == 5) return const [3, 2];
  final groups = <int>[];
  var left = length;
  while (left > 0) {
    if (left <= 4) {
      groups.add(left);
      break;
    }
    if (left % 3 == 0) {
      groups.add(3);
      left -= 3;
      continue;
    }
    groups.add(4);
    left -= 4;
  }
  return groups;
}
