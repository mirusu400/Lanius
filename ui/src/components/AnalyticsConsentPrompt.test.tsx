import { cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithI18n as render, t } from '../test-utils';
import { AnalyticsConsentPrompt } from './AnalyticsConsentPrompt';

function shell(initial: { available: boolean; enabled?: boolean; prompted?: boolean }) {
  let status = {
    available: initial.available,
    enabled: initial.enabled ?? false,
    prompted: initial.prompted ?? false,
    suspended: false,
    region: 'EU',
  };
  const invoke = vi.fn(async (command: string, args?: unknown) => {
    if (command === 'set_analytics_enabled') {
      status = {
        ...status,
        enabled: Boolean((args as { enabled: boolean }).enabled),
        prompted: true,
      };
    }
    return status;
  });
  Object.defineProperty(window, '__TAURI_INTERNALS__', {
    configurable: true,
    value: { invoke },
  });
  return invoke;
}

afterEach(() => {
  cleanup();
  Reflect.deleteProperty(window, '__TAURI_INTERNALS__');
});

describe('first-run analytics consent', () => {
  it('asks once and remembers a decline', async () => {
    const invoke = shell({ available: true });
    const first = render(<AnalyticsConsentPrompt />);

    await userEvent.click(await screen.findByRole('button', {
      name: t('analytics.promptDecline'),
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(invoke).toHaveBeenCalledWith('set_analytics_enabled', { enabled: false });

    first.unmount();
    render(<AnalyticsConsentPrompt />);
    await waitFor(() => expect(invoke.mock.calls.filter(
      ([command]) => command === 'get_analytics_status',
    )).toHaveLength(2));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('enables sharing only after explicit acceptance', async () => {
    const invoke = shell({ available: true });
    render(<AnalyticsConsentPrompt />);

    await userEvent.click(await screen.findByRole('button', {
      name: t('analytics.promptAccept'),
    }));

    expect(invoke).toHaveBeenCalledWith('set_analytics_enabled', { enabled: true });
  });

  it('does not ask in development or tokenless builds', async () => {
    const invoke = shell({ available: false });
    render(<AnalyticsConsentPrompt />);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('get_analytics_status'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
