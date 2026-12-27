import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { renderWithI18n as render, t } from '../../test-utils';
import { HeaderValidationSection } from './HeaderValidationSection';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it('loads the project setting and applies a toggle through the engine', async () => {
  const updates: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (_url, init) => {
    if (init?.method === 'PUT') updates.push(JSON.parse(init.body));
    return { ok: true, json: async () => ({ enabled: init?.method === 'PUT' }) };
  }));
  render(<HeaderValidationSection />);
  const toggle = screen.getByRole('checkbox', { name: t('headerValidation.toggle') }) as HTMLInputElement;
  await waitFor(() => expect(toggle.disabled).toBe(false));
  expect(toggle.checked).toBe(false);
  fireEvent.click(toggle);
  await waitFor(() => expect(toggle.checked).toBe(true));
  expect(updates).toEqual([{ enabled: true }]);
});

it('keeps the confirmed value when the engine refuses the change', async () => {
  vi.stubGlobal('fetch', vi.fn(async (_url, init) => init?.method === 'PUT'
    ? { ok: false, status: 503, json: async () => ({ detail: 'engine unavailable' }) }
    : { ok: true, json: async () => ({ enabled: true }) }));
  render(<HeaderValidationSection />);
  const toggle = screen.getByRole('checkbox', { name: t('headerValidation.toggle') }) as HTMLInputElement;
  await waitFor(() => expect(toggle.checked).toBe(true));
  fireEvent.click(toggle);
  await screen.findByText(/engine unavailable/);
  expect(toggle.checked).toBe(true);
});
