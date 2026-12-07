import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithI18n as render, t } from '../../test-utils';
import { AnalyticsSection } from './AnalyticsSection';

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(window, '__TAURI_INTERNALS__');
});

function shell(initial: { available: boolean; enabled: boolean; suspended?: boolean }) {
  let status = { region: 'EU', suspended: false, ...initial };
  const invoke = vi.fn(async (command: string, args?: unknown) => {
    if (command === 'set_analytics_enabled') {
      status = { ...status, enabled: Boolean((args as { enabled: boolean }).enabled) };
    }
    return status;
  });
  Object.defineProperty(window, '__TAURI_INTERNALS__', {
    configurable: true,
    value: { invoke },
  });
  return invoke;
}

describe('anonymous analytics settings', () => {
  it('is opt-in and shows the exact privacy boundary', async () => {
    const invoke = shell({ available: true, enabled: false });
    render(<AnalyticsSection />);

    await userEvent.click(await screen.findByRole('checkbox', { name: t('analytics.enable') }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith(
      'set_analytics_enabled', { enabled: true },
    ));
    expect(screen.getByText(t('analytics.never'))).toBeTruthy();
  });

  it('reports Lockdown suspension', async () => {
    shell({ available: true, enabled: true, suspended: true });
    render(<AnalyticsSection />);
    expect(await screen.findByText(t('analytics.suspended'))).toBeTruthy();
  });

  it('still permits deletion when a later build has no token', async () => {
    const invoke = shell({ available: false, enabled: true });
    render(<AnalyticsSection />);
    const checkbox = await screen.findByRole('checkbox', { name: t('analytics.enable') }) as HTMLInputElement;
    expect(checkbox.disabled).toBe(false);
    await userEvent.click(checkbox);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith(
      'set_analytics_enabled', { enabled: false },
    ));
  });
});
