import { afterEach, describe, expect, it, vi } from 'vitest';

const active = { available: true, enabled: true, suspended: false, region: 'EU' };

function shell() {
  const invoke = vi.fn(async (command: string, args?: unknown) => {
    void args;
    if (command === 'get_analytics_status' || command === 'start_analytics') return active;
    return undefined;
  });
  Object.defineProperty(window, '__TAURI_INTERNALS__', {
    configurable: true,
    value: { invoke },
  });
  return invoke;
}

afterEach(() => {
  Reflect.deleteProperty(window, '__TAURI_INTERNALS__');
  vi.resetModules();
});

describe('anonymous usage metering lifecycle', () => {
  it('recognizes only Lanius own PostHog delivery as internal traffic', async () => {
    const analytics = await import('./analytics');
    const delivery = {
      scheme: 'https',
      method: 'POST',
      host: 'eu.i.posthog.com',
      path: '/i/v1/analytics/events',
    };

    expect(analytics.isLaniusAnalyticsDelivery(delivery)).toBe(true);
    expect(analytics.isLaniusAnalyticsDelivery({ ...delivery, method: 'GET' })).toBe(false);
    expect(analytics.isLaniusAnalyticsDelivery({ ...delivery, host: 'example.com' })).toBe(false);
    expect(analytics.isLaniusAnalyticsDelivery({ ...delivery, path: '/other' })).toBe(false);
  });

  it('refreshes consent and Lockdown status after the project engine starts', async () => {
    const invoke = shell();
    const analytics = await import('./analytics');

    analytics.analyticsProjectReady();

    await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith('start_analytics'));
    expect(invoke).toHaveBeenCalledWith('get_analytics_status');
  });

  it('records each feature at most once across project switches in one app session', async () => {
    const invoke = shell();
    const analytics = await import('./analytics');
    analytics.analyticsProjectReady();
    await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith(
      'record_analytics_feature', { feature: 'dashboard' },
    ));

    await analytics.recordFeatureUsed('proxy');
    analytics.analyticsProjectClosed();
    analytics.analyticsProjectReady();
    await vi.waitFor(() => expect(invoke.mock.calls.filter(
      ([command]) => command === 'start_analytics',
    )).toHaveLength(2));
    await analytics.recordFeatureUsed('proxy');

    expect(invoke.mock.calls.filter(([command, args]) =>
      command === 'record_analytics_feature'
      && (args as { feature?: string } | undefined)?.feature === 'proxy')).toHaveLength(1);
  });
});
