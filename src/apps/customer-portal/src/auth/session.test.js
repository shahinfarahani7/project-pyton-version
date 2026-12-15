import { describe, expect, it } from 'vitest';

import { operationsPortalLoginUrl } from './session';

describe('operationsPortalLoginUrl', () => {
  it('keeps the local Vite port when no admin URL is configured', () => {
    expect(operationsPortalLoginUrl({ protocol: 'http:', hostname: 'localhost' }, '')).toBe(
      'http://localhost:5174',
    );
  });

  it('opens the production admin console from the customer portal', () => {
    expect(
      operationsPortalLoginUrl({ protocol: 'https:', hostname: 'app.fibonai.app' }, undefined),
    ).toBe('https://admin.fibonai.app');
  });

  it('uses an explicit admin URL and drops a trailing login path', () => {
    expect(
      operationsPortalLoginUrl(
        { protocol: 'https:', hostname: 'app.fibonai.app' },
        'https://ops.fibonai.app/login/',
      ),
    ).toBe('https://ops.fibonai.app');
  });
});
