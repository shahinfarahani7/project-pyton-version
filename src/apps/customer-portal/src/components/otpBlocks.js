/**
 * Group widths for an email verification code of `length` digits.
 * Multiples of 3 use blocks of 3 (6 → 3+3, 9 → 3+3+3).
 * Multiples of 4 use blocks of 4. Other lengths mix 4 and 3, and 5 is 3+2.
 * @param {number} length
 * @returns {number[]}
 */
export function characterBlockSizes(length) {
  const size = Number.isInteger(length) && length > 0 ? length : 0;
  if (size === 0) return [];
  if (size <= 4) return [size];
  if (size % 3 === 0) return Array.from({ length: size / 3 }, () => 3);
  if (size % 4 === 0) return Array.from({ length: size / 4 }, () => 4);
  if (size === 5) return [3, 2];
  const groups = [];
  let left = size;
  while (left > 0) {
    if (left <= 4) {
      groups.push(left);
      break;
    }
    if (left % 3 === 0) {
      groups.push(3);
      left -= 3;
      continue;
    }
    groups.push(4);
    left -= 4;
  }
  return groups;
}

/**
 * One cell per digit, grouped by {@link characterBlockSizes}.
 * @param {string} value
 * @param {number} length
 * @returns {{ index: number, digit: string }[][]}
 */
export function characterBlocks(value, length) {
  const size = Number.isInteger(length) && length > 0 ? length : 0;
  const digits = String(value ?? '').replace(/\D/g, '').slice(0, size);
  const cells = Array.from({ length: size }, (_, index) => ({
    index,
    digit: digits[index] ?? '',
  }));
  const groups = [];
  let start = 0;
  for (const blockSize of characterBlockSizes(size)) {
    groups.push(cells.slice(start, start + blockSize));
    start += blockSize;
  }
  return groups;
}

/**
 * One cell per digit of the sign-in code.
 * A 6-digit code is two blocks of three.
 * @param {string} code
 * @param {number} [length]
 * @returns {{ index: number, digit: string }[][]}
 */
export function verificationCodeBlocks(code, length = 6) {
  const size = Number.isInteger(length) && length > 0 ? length : 6;
  return characterBlocks(code, size);
}
