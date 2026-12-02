import { describe, expect, it } from 'vitest';

import { characterBlockSizes, verificationCodeBlocks } from './otpBlocks';

describe('verificationCodeBlocks', () => {
  it('splits a 6-digit code into two blocks of three', () => {
    const groups = verificationCodeBlocks('123456', 6);
    expect(groups).toHaveLength(2);
    expect(groups[0].map((cell) => cell.digit)).toEqual(['1', '2', '3']);
    expect(groups[1].map((cell) => cell.digit)).toEqual(['4', '5', '6']);
    expect(groups[0][0].index).toBe(0);
    expect(groups[1][0].index).toBe(3);
  });

  it('keeps empty cells when the code is shorter than its length', () => {
    const groups = verificationCodeBlocks('12', 6);
    expect(groups.flat().map((cell) => cell.digit)).toEqual(['1', '2', '', '', '', '']);
  });

  it('drops non-digits and splits five digits into 3 + 2', () => {
    const groups = verificationCodeBlocks('1a2b3', 5);
    expect(groups.map((group) => group.map((cell) => cell.digit))).toEqual([
      ['1', '2', '3'],
      ['', ''],
    ]);
  });

  it('groups the email code by its digit count', () => {
    expect(characterBlockSizes(6)).toEqual([3, 3]);
    expect(characterBlockSizes(9)).toEqual([3, 3, 3]);
    expect(characterBlockSizes(5)).toEqual([3, 2]);
    expect(characterBlockSizes(4)).toEqual([4]);
    expect(characterBlockSizes(7)).toEqual([4, 3]);
  });
});
