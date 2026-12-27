/** The title bar says when a project database is worth compacting. */
import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from './App';
import type { CompactHint } from './api/client';
import { refreshCompactHint, resetCompactHint } from './compactHint';
import { formatBytes } from './tabs/dashboardModel';
import { renderWithI18n, t } from './test-utils';

const big: CompactHint = { db_bytes: 5_000_000_000, reclaimable_bytes: 2_300_000_000, recommended: true };

function mockHint(answers: CompactHint[]) {
  // Only the hint is answered. Every other screen gets an HTTP error, not a
  // thrown fetch: a transport failure would put the engine "offline", and
  // each recovery remounts the Settings sections, whose failing requests
  // would then alternate with the succeeding hint forever.
  const queue = [...answers];
  const fetcher = vi.fn(async (url: string) => {
    const hint = String(url).includes('/api/project/compact/hint');
    const body = hint ? (queue.length > 1 ? queue.shift() : queue[0]) : { detail: 'not mocked' };
    return { ok: hint, status: hint ? 200 : 404, statusText: hint ? 'OK' : 'Not Found', url,
      json: async () => body, text: async () => JSON.stringify(body) };
  });
  vi.stubGlobal('fetch', fetcher as unknown as typeof fetch);
  return fetcher;
}

beforeEach(() => {
  window.sessionStorage.clear();
  resetCompactHint();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('the compact hint', () => {
  const pill = (bytes: number) => screen.queryByRole('button', { name: t('compact.pill', { bytes: formatBytes(bytes) }) });
  // The Settings screen has its own compact buttons, so absence is checked by class.
  const anyPill = () => document.querySelector('.compact-pill');

  it('stays quiet when the engine does not recommend it', async () => {
    const fetcher = mockHint([{ ...big, reclaimable_bytes: 1024, recommended: false }]);
    renderWithI18n(<App />);
    await waitFor(() => expect(fetcher).toHaveBeenCalled());
    expect(anyPill()).toBeNull();
  });

  it('leads to the project screen, steps aside for the session, and goes once the pages are reclaimed', async () => {
    mockHint([big]);
    renderWithI18n(<App />);
    await waitFor(() => expect(pill(big.reclaimable_bytes)).toBeTruthy());
    await userEvent.click(pill(big.reclaimable_bytes)!);
    expect(await screen.findByRole('heading', { name: t('compact.title') })).toBeTruthy();
    expect(pill(big.reclaimable_bytes)).toBeNull();

    // A cleanup that frees far more brings it back.
    mockHint([{ ...big, reclaimable_bytes: 4_000_000_000 }]);
    await refreshCompactHint();
    await waitFor(() => expect(pill(4_000_000_000)).toBeTruthy());

    // And a compaction that reclaims the pages removes it.
    mockHint([{ db_bytes: 2_700_000_000, reclaimable_bytes: 0, recommended: false }]);
    await refreshCompactHint();
    await waitFor(() => expect(anyPill()).toBeNull());
  });
});
