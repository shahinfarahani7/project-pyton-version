import { describe, expect, it } from 'vitest';

import {
  filterTaskTypeCategories,
  formatTaskType,
  resolveTaskTypeForIntake,
} from '../config/taskTypeCatalog.js';

function listedValues(query) {
  return filterTaskTypeCategories(query, 'en').flatMap((category) =>
    category.types.map((entry) => entry.value),
  );
}

describe('filterTaskTypeCategories', () => {
  it('does not offer a task type that no worker can run', () => {
    expect(listedValues('')).not.toContain('image.remove_background');
    expect(listedValues('background')).not.toContain('image.remove_background');
  });

  it('still offers executable image task types', () => {
    expect(listedValues('')).toContain('quality.blurry_image');
    expect(listedValues('blurry')).toContain('quality.blurry_image');
  });

  it('keeps the label of a non-executable type for existing tasks', () => {
    expect(formatTaskType('image.remove_background', 'en')).toBe('Remove background');
  });
});

describe('resolveTaskTypeForIntake', () => {
  it('returns null when intake is empty', () => {
    expect(resolveTaskTypeForIntake({})).toBeNull();
    expect(resolveTaskTypeForIntake({ instructions: '   ' })).toBeNull();
  });

  it('maps text-only intake to text.direct', () => {
    expect(resolveTaskTypeForIntake({ instructions: 'Summarize in Persian' })).toBe('text.direct');
  });

  it('maps image + instructions intake to text.direct', () => {
    const file = new File(['x'], 'Screenshot.png', { type: 'image/png' });
    expect(
      resolveTaskTypeForIntake({ file, instructions: 'محتویات عکس چیه' }),
    ).toBe('text.direct');
  });
});
