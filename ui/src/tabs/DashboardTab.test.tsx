/** Dashboard tab rendered against a mocked engine. */
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../App';
import { DashboardTab } from './DashboardTab';
import { TAB_ORDER_STORAGE_KEY } from '../tabOrder';
import { renderWithI18n as render, t } from '../test-utils';
import type { Dashboard } from '../api/types';
import { getSelectedFlow, setSelectedFlow, clearSelection } from './selectionStore';

const empty: Dashboard = {
  project_bytes: 64 * 1024,
  flows: 0,
  hosts: 0,
  bytes: 0,
  avg_duration_ms: null,
  errors: 0,
  pending: 0,
  first_seen: null,
  last_seen: null,
  span_seconds: 0,
  recent_flows: 0,
  recent_window_seconds: 300,
  status_groups: {},
  methods: [],
  top_hosts: [],
  proxy: { running: true, host: '127.0.0.1', port: 8080 },
  intercept_enabled: false,
  paused: 0,
  version: '0.1.0',
  modes: [{ spec: 'regular', running: true, listening: true, error: null }],
  local_capture: { supported: true, approved: true, detail: null },
};

const populated: Dashboard = {
  ...empty,
  flows: 42,
  hosts: 3,
  bytes: 1024 * 1024 * 5,
  avg_duration_ms: 125.5,
  pending: 2,
  span_seconds: 200,
  recent_flows: 7,
  status_groups: { '2xx': 30, '3xx': 2, '4xx': 6, '5xx': 4 },
  methods: [
    { method: 'GET', count: 35 },
    { method: 'POST', count: 7 },
  ],
  top_hosts: [
    {
      host: 'api.example.com',
      scheme: 'https',
      port: 443,
      flows: 28,
      errors: 5,
      bytes: 1024 * 900,
      last_seen: 1,
    },
    {
      host: 'cdn.example.com',
      scheme: 'https',
      port: 443,
      flows: 14,
      errors: 0,
      bytes: 1024 * 100,
      last_seen: 1,
    },
  ],
};

let payload: Dashboard = empty;
let scannerChecks = 0;

beforeEach(() => {
  payload = empty;
  scannerChecks = 0;
  clearSelection();
  window.localStorage.clear();
  // Route by path: the title-bar test renders the whole app, so other tabs
  // fetch too and must not be handed the dashboard's shape.
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => ({
      ok: true,
      status: 200,
      statusText: 'OK',
      json: async () => {
        const path = String(url);
        if (path.includes('/api/dashboard')) return payload;
        if (path.includes('/api/intercept')) {
          return {
            rules: {
              enabled: false,
              intercept_requests: true,
              intercept_responses: false,
              host_filter: null,
            },
            paused: [],
          };
        }
        if (path.includes('/api/status')) return payload;
        if (path.includes('/api/browser')) return {
          available: true, name: 'Chromium', profile: '/tmp/lanius-browser', ca_trusted: true,
        };
        if (path.includes('/api/ca')) return {
          confdir: '/tmp/lanius-ca', available: { pem: true },
          install_url: 'http://mitm.it', proxy: '127.0.0.1:8080',
        };
        if (path.includes('/api/scanner')) {
          return {
            passive_enabled: true,
            passive_checks: scannerChecks > 0
              ? [{ id: 'headers', plugin: 'scanner', title: 'Headers', description: null, mode: 'passive' }]
              : [],
            active_checks: [],
            jobs: [],
          };
        }
        if (path.includes('/api/sitemap/paths')) return { items: [], count: 0 };
        if (path.includes('/api/sitemap/folders')) return { items: [], has_more: false };
        if (path.includes('/api/sitemap')) return {
          sites: [
            { scheme: 'https', host: 'api.test', port: 443, flows: 1, paths: 1, last_seen: 1, in_scope: true },
            { scheme: 'http', host: 'cdn.test', port: 80, flows: 1, paths: 1, last_seen: 1, in_scope: false },
          ].filter((site) => !path.includes('in_scope_only=true') || site.in_scope),
        };
        if (path.endsWith('/api/scope')) return { rules: [], restrict_capture: false };
        if (path.includes('/api/project/import')) return { ok: true, flows: 0, scope: 0, workspace: 0 };
        if (path.includes('/api/project/compact')) return { db_bytes: 0, reclaimable_bytes: 0, total_flows: 0, sites: [] };
        return { items: [], count: 0 };
      },
    })) as unknown as typeof fetch,
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('DashboardTab', () => {
  it('shows browser choices before launching from the dashboard button', async () => {
    const user = userEvent.setup();
    render(<DashboardTab />);
    await screen.findByText(t('dash.empty'));

    await user.click(screen.getByRole('button', { name: t('browser.open') }));
    const dialog = await screen.findByRole('dialog', { name: t('browser.choose') });
    expect(within(dialog).getByRole('button', {
      name: t('browser.openNamed', { name: 'Chromium' }),
    })).toBeTruthy();
    expect(vi.mocked(fetch).mock.calls.some(([_, options]) => options?.method === 'POST')).toBe(false);
  });
  it('shows an active Fuzzer run even before captured traffic exists', async () => {
    const openRun = vi.fn();
    payload = { ...empty, fuzzer_runs: [{
      id: 'run1', mode: 'single_position', url: 'http://app.test',
      status: 'running', total: 10, completed: 3,
      started_at: 1, finished_at: null, error: null,
    }] };
    render(<DashboardTab onOpenFuzzerRun={openRun} />);
    await userEvent.click(await screen.findByRole('button', { name: /http:\/\/app\.test/ }));
    expect(screen.getByText(t('dash.fuzzerRuns'))).toBeTruthy();
    expect(screen.getByText('3/10')).toBeTruthy();
    expect(openRun).toHaveBeenCalledWith('run1');
  });
  it('invites the user to send traffic when nothing is captured', async () => {
    render(<DashboardTab />);
    expect(await screen.findByText(t('dash.empty'))).toBeTruthy();
    expect(screen.getByText('64 KB')).toBeTruthy();
    // The address must be spelled out, otherwise the hint is not actionable.
    expect(screen.getByText(t('dash.emptyHelp', { address: '127.0.0.1:8080' }))).toBeTruthy();
  });

  it('summarises a capture', async () => {
    payload = populated;
    render(<DashboardTab />);

    expect(await screen.findByText('42')).toBeTruthy();
    expect(screen.getByText('5.0 MB')).toBeTruthy();
    expect(screen.getByText('126 ms')).toBeTruthy();
  });

  it('opens Project settings from the project size card', async () => {
    const onOpenSettings = vi.fn();
    render(<DashboardTab onOpenSettings={onOpenSettings} />);

    await userEvent.click(await screen.findByRole('button', { name: /64 KB/ }));
    expect(onOpenSettings).toHaveBeenCalledWith('project');
  });

  it('separates in-flight requests from completed ones', async () => {
    payload = populated;
    render(<DashboardTab />);
    expect(await screen.findByText(new RegExp(t('dash.pending')))).toBeTruthy();
  });

  it('breaks responses down by status group', async () => {
    payload = populated;
    render(<DashboardTab />);

    expect(await screen.findByText(t('dash.status2xx'))).toBeTruthy();
    expect(screen.getByText(t('dash.status5xx'))).toBeTruthy();
  });

  it('sizes each status bar by its share of responses', async () => {
    payload = populated;
    const { container } = render(<DashboardTab />);
    await screen.findByText(t('dash.status2xx'));

    // 30 of 42 responses are 2xx.
    const bar = container.querySelector('.dash-bar.s2xx') as HTMLElement;
    expect(bar.style.width).toBe(`${(30 / 42) * 100}%`);
  });

  it('ranks the busiest hosts and flags their failures', async () => {
    payload = populated;
    render(<DashboardTab />);

    expect(await screen.findByText('api.example.com')).toBeTruthy();
    expect(screen.getByText('cdn.example.com')).toBeTruthy();
    expect(screen.getByText(t('dash.errorsShort', { count: '5' }))).toBeTruthy();
  });

  it('reports proxy and intercept state', async () => {
    payload = { ...populated, intercept_enabled: true, paused: 3 };
    render(<DashboardTab />);

    expect(
      await screen.findByText(t('dash.proxyRunning', { address: '127.0.0.1:8080' })),
    ).toBeTruthy();
    expect(screen.getByText(t('dash.interceptOn'))).toBeTruthy();
    expect(screen.getByText(t('dash.pausedFlows', { count: '3' }))).toBeTruthy();
  });

  it('opens Intercept from the intercept status', async () => {
    payload = populated;
    const onOpenIntercept = vi.fn();
    render(<DashboardTab onOpenIntercept={onOpenIntercept} />);

    await userEvent.click(await screen.findByRole('button', { name: t('dash.interceptOff') }));
    expect(onOpenIntercept).toHaveBeenCalledOnce();
  });

  it('opens the Site Map from the host count', async () => {
    payload = populated;
    const onOpenSiteMap = vi.fn();
    render(<DashboardTab onOpenSiteMap={onOpenSiteMap} />);

    await userEvent.click(await screen.findByRole('button', { name: new RegExp(t('dash.hosts')) }));
    expect(onOpenSiteMap).toHaveBeenCalledOnce();
  });

  it('opens History from the average response and recent request cards', async () => {
    payload = populated;
    const onOpenHistory = vi.fn();
    render(<DashboardTab onOpenHistory={onOpenHistory} />);

    await userEvent.click(await screen.findByRole('button', { name: new RegExp(t('dash.avgDuration')) }));
    await userEvent.click(screen.getByRole('button', {
      name: new RegExp(t('dash.recent', { seconds: '300' })),
    }));
    expect(onOpenHistory).toHaveBeenCalledTimes(2);
  });

  it('says so when the proxy is not running', async () => {
    payload = { ...populated, proxy: { ...populated.proxy, running: false } };
    render(<DashboardTab />);
    expect(await screen.findByText(t('dash.proxyStopped'))).toBeTruthy();
  });

  it('opens the Target tab when a host row is clicked', async () => {
    payload = populated;
    const onOpenTab = vi.fn();
    render(<DashboardTab onOpenTab={onOpenTab} />);

    await userEvent.click(await screen.findByText('api.example.com'));
    expect(onOpenTab).toHaveBeenCalledWith('Target');
  });

  it('hands the selected host to Target navigation', async () => {
    payload = populated;
    const onOpenHost = vi.fn();
    render(<DashboardTab onOpenHost={onOpenHost} />);

    await userEvent.click(await screen.findByText('api.example.com'));
    expect(onOpenHost).toHaveBeenCalledWith(populated.top_hosts[0]);
  });

  it('opens all captured requests from the primary metric', async () => {
    payload = populated;
    const onOpenHistory = vi.fn();
    render(<DashboardTab onOpenHistory={onOpenHistory} />);

    await userEvent.click(await screen.findByRole('button', { name: t('dash.openHistory') }));
    expect(onOpenHistory).toHaveBeenCalledOnce();
  });

  it('opens the selected method from its dashboard button', async () => {
    payload = populated;
    const onOpenMethod = vi.fn();
    render(<DashboardTab onOpenMethod={onOpenMethod} />);

    await userEvent.click(await screen.findByRole('button', { name: 'POST 7' }));
    expect(onOpenMethod).toHaveBeenCalledWith('POST');
  });

  it('survives an engine that is not up yet', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('connection refused');
      }) as unknown as typeof fetch,
    );
    // Must not throw: the tab is the landing screen, so it renders before
    // the engine has finished starting.
    expect(() => render(<DashboardTab />)).not.toThrow();
    expect((await screen.findByRole('alert')).textContent).toContain(t('doctor.engineError', { message: 'connection refused' }));
    expect(screen.getByRole('button', { name: t('common.refresh') })).toBeTruthy();
  });

  it('checks local readiness and points to the relevant settings', async () => {
    const onOpenSettings = vi.fn();
    render(<DashboardTab onOpenSettings={onOpenSettings} />);
    await screen.findByText(t('dash.empty'));
    await userEvent.click(screen.getByRole('button', { name: t('doctor.title') }));

    expect(await screen.findByText(t('doctor.engineOk'))).toBeTruthy();
    expect(screen.getByText(t('doctor.listenerOk', { address: '127.0.0.1:8080' }))).toBeTruthy();
    expect(screen.getByText(t('doctor.caReady'))).toBeTruthy();
    expect(screen.getByText(t('doctor.systemCaptureOff'))).toBeTruthy();
    expect(screen.getByText(t('doctor.trafficEmpty'))).toBeTruthy();
    await userEvent.click(screen.getAllByRole('button', { name: t('doctor.proxySettings') })[0]);
    expect(onOpenSettings).toHaveBeenCalledWith('proxy');
  });

  it('rechecks when the engine recovers', async () => {
    let online = false;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (!online && String(url).includes('/api/dashboard')) throw new Error('connection refused');
      return { ok: true, status: 200, json: async () => empty };
    }) as unknown as typeof fetch);
    render(<DashboardTab />);
    expect(await screen.findByRole('alert')).toBeTruthy();
    online = true;
    await userEvent.click(screen.getByRole('button', { name: t('common.refresh') }));
    expect(await screen.findByText(t('dash.empty'))).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows a browser launch failure in the Doctor panel', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).includes('/api/browser') && init?.method === 'POST') {
        return { ok: false, status: 409, statusText: 'Conflict', json: async () => ({ detail: 'profile locked' }) };
      }
      const path = String(url);
      const value = path.includes('/api/browser')
        ? { available: true, name: 'Chromium', profile: '/tmp/profile', ca_trusted: true }
        : path.includes('/api/ca')
          ? { confdir: '/tmp/ca', available: { pem: true }, install_url: 'http://mitm.it', proxy: '127.0.0.1:8080' }
          : empty;
      return { ok: true, status: 200, json: async () => value };
    }) as unknown as typeof fetch);
    render(<DashboardTab />);
    await screen.findByText(t('dash.empty'));
    await userEvent.click(screen.getByRole('button', { name: t('doctor.title') }));
    const doctor = await screen.findByRole('region', { name: t('doctor.title') });
    await screen.findByText(t('doctor.browserOk', { name: 'Chromium' }));
    await userEvent.click(within(doctor).getByRole('button', { name: t('browser.open') }));
    const dialog = await screen.findByRole('dialog', { name: t('browser.choose') });
    await userEvent.click(within(dialog).getByRole('button', { name: t('browser.openNamed', { name: 'Chromium' }) }));
    expect(await within(doctor).findByRole('alert')).toHaveProperty('textContent', t('browser.failed', { message: 'profile locked' }));
  });
});

describe('warnings', () => {
  it('says nothing when every mode is healthy', async () => {
    payload = populated;
    render(<DashboardTab />);
    await screen.findByText(t('dash.captureLive'));
    expect(screen.queryByText(t('dash.captureWaiting'))).toBeNull();
  });

  it('reports a mode that is not running, with its cause', async () => {
    payload = {
      ...populated,
      modes: [
        { spec: 'regular', running: true, listening: true, error: null },
        {
          spec: 'reverse:http://x@9',
          running: false,
          listening: false,
          error: 'address already in use',
        },
      ],
    };
    render(<DashboardTab />);

    expect(
      await screen.findByText(t('dash.modeDown', { spec: 'reverse:http://x@9' })),
    ).toBeTruthy();
    expect(screen.getByText(/address already in use/)).toBeTruthy();
  });

  it('tells the user to approve local capture when it is waiting', async () => {
    // The engine cannot see this through mitmproxy: the mode claims to be
    // running while the OS extension is unapproved.
    payload = {
      ...populated,
      modes: [
        { spec: 'local:curl', running: true, listening: false, error: null },
      ],
      local_capture: {
        supported: true,
        approved: false,
        detail: 'activated waiting for user',
      },
    };
    render(<DashboardTab />);

    expect(await screen.findByText(t('dash.captureWaiting'))).toBeTruthy();
    expect(screen.getByText(t('dash.captureWaitingHelp'))).toBeTruthy();
  });

  it('does not nag about approval when no local mode is configured', async () => {
    payload = {
      ...populated,
      local_capture: {
        supported: true,
        approved: false,
        detail: 'activated waiting for user',
      },
    };
    render(<DashboardTab />);
    await screen.findByText(t('dash.captureLive'));
    expect(screen.queryByText(t('dash.captureWaiting'))).toBeNull();
  });

  it('distinguishes an uninstalled extension from one awaiting approval', async () => {
    payload = {
      ...populated,
      modes: [
        { spec: 'local:curl', running: true, listening: false, error: null },
      ],
      local_capture: {
        supported: true,
        approved: false,
        detail: 'not installed',
      },
    };
    render(<DashboardTab />);

    expect(
      await screen.findByText(
        t('dash.captureUnavailable', { detail: 'not installed' }),
      ),
    ).toBeTruthy();
  });

  it('does not show macOS approval instructions for an unsupported platform', async () => {
    payload = {
      ...populated,
      modes: [
        { spec: 'local:curl', running: true, listening: false, error: null },
      ],
      local_capture: {
        supported: false,
        approved: false,
        detail: 'administrator privileges are required',
      },
    };
    render(<DashboardTab />);

    expect(await screen.findByText(
      t('dash.captureUnavailable', { detail: 'administrator privileges are required' }),
    )).toBeTruthy();
    expect(screen.queryByText(t('dash.captureWaitingHelp'))).toBeNull();
  });
});

describe('title bar', () => {
  it('only shows Issues when a scanner plugin contributes checks', async () => {
    render(<App />);
    await waitFor(() => expect(
      vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/api/scanner')),
    ).toBe(true));
    expect(screen.queryByRole('button', { name: t('issues.title') })).toBeNull();

    cleanup();
    scannerChecks = 1;
    render(<App />);
    const issues = await screen.findByRole('button', { name: t('issues.title') });
    const tabs = within(issues.closest('nav')!).getAllByRole('button');
    expect(tabs.slice(0, 3).map((button) => button.textContent)).toEqual([
      t('dash.title'),
      t('issues.title'),
      'Proxy',
    ]);
  });

  it('counts requests held in Intercept on the Proxy tab while another tab is open', async () => {
    const sockets: { onmessage: ((event: { data: string }) => void) | null; close(): void }[] = [];
    class RecordingSocket {
      onopen: (() => void) | null = null;
      onmessage: ((event: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      onerror: (() => void) | null = null;
      constructor() { sockets.push(this); }
      send(): void {}
      close(): void {}
    }
    vi.stubGlobal('WebSocket', RecordingSocket as unknown as typeof WebSocket);
    render(<App />);
    const proxy = await screen.findByRole('button', { name: 'Proxy' });
    const emit = (event: unknown) => act(() => {
      for (const socket of sockets) socket.onmessage?.({ data: JSON.stringify(event) });
    });

    emit({ type: 'intercept.paused', data: { id: 'held-1', phase: 'request' } });
    emit({ type: 'intercept.paused', data: { id: 'held-2', phase: 'request' } });
    expect(within(proxy).getByLabelText(t('proxy.heldBadge', { count: '2' })).textContent).toBe('2');

    emit({ type: 'intercept.resolved', data: { id: 'held-1', action: 'forward' } });
    emit({ type: 'intercept.resolved', data: { id: 'held-2', action: 'drop' } });
    expect(within(proxy).queryByLabelText(t('proxy.heldBadge', { count: '1' }))).toBeNull();
    expect(proxy.querySelector('.badge')).toBeNull();
  });

  it('lets the user drag tabs into a persistent order', async () => {
    render(<App />);
    const target = await screen.findByRole('button', { name: 'Target' });
    const dashboard = screen.getByRole('button', { name: t('dash.title') });
    const transfer = {
      dropEffect: 'none',
      effectAllowed: 'none',
      setData: vi.fn(),
      getData: vi.fn(),
    } as unknown as DataTransfer;

    fireEvent.dragStart(target, { dataTransfer: transfer });
    await waitFor(() => expect(target.getAttribute('aria-grabbed')).toBe('true'));
    fireEvent.dragOver(dashboard, { dataTransfer: transfer, clientX: 10 });
    await waitFor(() => expect(dashboard.className).toContain('drop-after'));
    fireEvent.drop(dashboard, { dataTransfer: transfer, clientX: 10 });

    const tabs = within(dashboard.closest('nav')!).getAllByRole('button');
    expect(tabs.slice(0, 3).map((button) => button.textContent)).toEqual([
      t('dash.title'),
      'Target',
      'Proxy',
    ]);
    expect(JSON.parse(window.localStorage.getItem(TAB_ORDER_STORAGE_KEY)!).slice(0, 3)).toEqual([
      'Dashboard',
      'Target',
      'Issues',
    ]);
  });

  it('opens the dashboard when the wordmark is clicked', async () => {
    payload = populated;
    render(<App />);

    // Navigate away first, so returning is a real state change.
    await userEvent.click(screen.getByRole('button', { name: 'Proxy' }));
    expect(screen.getByRole('button', { name: 'Proxy' }).className).toContain('active');

    await userEvent.click(screen.getByRole('button', { name: t('dash.home') }));
    expect(screen.getByRole('button', { name: t('dash.title') }).className).toContain('active');
  });

  it('opens Settings on the Project tab from the project size card', async () => {
    render(<App />);

    await userEvent.click(await screen.findByRole('button', { name: /64 KB/ }));
    expect(screen.getByRole('button', { name: 'Settings' }).className).toContain('active');
    expect(screen.getByRole('button', { name: t('settings.group.project') }).className).toContain('active');
    expect(screen.getByRole('heading', { name: t('project.section') })).toBeTruthy();
  });

  it('keeps Target and Logger filters when switching workspace tabs', async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole('button', { name: 'Target' }));
    const scopeOnly = await screen.findByLabelText(t('target.inScopeOnly')) as HTMLInputElement;
    await user.click(scopeOnly);
    await waitFor(() => expect(scopeOnly.checked).toBe(true));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      String(url).includes('/api/sitemap') && String(url).includes('in_scope_only=true')
    )).toBe(true));

    await user.click(screen.getByRole('button', { name: 'Logger' }));
    const filter = await screen.findByRole('textbox', { name: t('logger.filter') });
    await user.type(filter, 'diagnostic');
    await user.click(screen.getByRole('button', { name: 'Proxy' }));
    await user.click(screen.getByRole('button', { name: 'Target' }));
    expect(screen.getByLabelText(t('target.inScopeOnly'))).toBe(scopeOnly);
    expect(scopeOnly.checked).toBe(true);
    await user.click(screen.getByRole('button', { name: 'Logger' }));
    expect(screen.getByRole('textbox', { name: t('logger.filter') })).toBe(filter);
    expect(filter).toHaveProperty('value', 'diagnostic');
  });

  it('keeps the Proxy history as it was when switching workspace tabs', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole('button', { name: 'Proxy' }));

    const search = await screen.findByPlaceholderText(t('proxy.searchPlaceholder'));
    await user.type(search, 'seeded');
    await user.click(screen.getByRole('button', { name: t('filter.button') }));
    await user.type(screen.getByRole('textbox', { name: t('filter.host') }), 'example.test');
    await user.click(screen.getByRole('button', { name: t('filter.apply') }));

    const page = screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') });
    await user.clear(page);
    await user.type(page, '3');
    await user.click(screen.getByRole('button', { name: t('proxy.jumpToPage') }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      String(url).includes('offset=2000')
    )).toBe(true));
    const table = document.querySelector('.flow-table-wrap') as HTMLElement;
    table.scrollTop = 40;

    await user.click(screen.getByRole('button', { name: t('dash.title') }));
    await user.click(screen.getByRole('button', { name: 'Proxy' }));

    expect(screen.getByPlaceholderText(t('proxy.searchPlaceholder'))).toBe(search);
    expect(search).toHaveProperty('value', 'seeded');
    expect(screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') })).toHaveProperty('value', '3');
    expect(document.querySelector('.flow-table-wrap')).toBe(table);
    expect(table.scrollTop).toBe(40);
    await user.click(screen.getByRole('button', { name: t('filter.buttonActive', { count: '1' }) }));
    expect(screen.getByRole('textbox', { name: t('filter.host') })).toHaveProperty('value', 'example.test');
  });

  it('starts History from the imported project when its Activity tab was hidden during import', async () => {
    window.localStorage.setItem('lanius.settings.group', 'project');
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole('button', { name: 'Proxy' }));
    await user.type(await screen.findByPlaceholderText(t('proxy.searchPlaceholder')), 'previous project');
    const page = screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') });
    await user.clear(page);
    await user.type(page, '3');
    await user.click(screen.getByRole('button', { name: t('proxy.jumpToPage') }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('offset=2000'))).toBe(true));
    await user.click(screen.getByRole('button', { name: 'Settings' }));
    await user.click(screen.getByRole('button', { name: t('settings.group.project') }));
    setSelectedFlow('previous-project-flow');
    await user.upload(screen.getByLabelText(t('project.import'), { selector: 'input' }), new File(['SQLite format 3\0'], 'backup.sqlite'));
    await user.click(within(screen.getByRole('dialog', { name: t('project.import') })).getByRole('button', { name: t('project.import') }));
    await screen.findByText(t('project.imported', { flows: '0', scope: '0' }));
    expect(getSelectedFlow()).toBeNull();
    await user.click(within(screen.getByRole('navigation')).getByRole('button', { name: 'Proxy' }));
    expect(screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') })).toHaveProperty('value', '1');
    expect(screen.getByPlaceholderText(t('proxy.searchPlaceholder'))).toHaveProperty('value', '');
    expect(screen.getByText(t('detail.selectPrompt'))).toBeTruthy();
  });

  it('opens Intercept from the dashboard status', async () => {
    payload = populated;
    const user = userEvent.setup();
    render(<App />);

    await user.click(await screen.findByRole('button', { name: t('dash.interceptOff') }));
    expect(screen.getByRole('button', { name: t('proxy.intercept') }).className).toBe('active');
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Proxy' }).className)
      .toContain('active');
  });

  it('returns to the Site Map from the dashboard host count', async () => {
    payload = populated;
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole('button', { name: 'Target' }));
    await user.click(await screen.findByRole('button', { name: t('target.endpoints') }));
    expect(screen.getByRole('button', { name: t('target.endpoints') }).className).toBe('active');
    await user.click(screen.getByRole('button', { name: t('dash.title') }));
    await user.click(await screen.findByRole('button', { name: new RegExp(t('dash.hosts')) }));

    expect(screen.getByRole('button', { name: t('target.sitemap') }).className).toBe('active');
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Target' }).className)
      .toContain('active');
  });

  it('opens History from the dashboard response and recent-request cards', async () => {
    payload = populated;
    const user = userEvent.setup();
    render(<App />);

    await user.click(await screen.findByRole('button', { name: new RegExp(t('dash.avgDuration')) }));
    expect(screen.getByRole('button', { name: t('proxy.history') }).className).toBe('active');
    await user.click(screen.getByRole('button', { name: t('dash.title') }));
    await user.click(await screen.findByRole('button', {
      name: new RegExp(t('dash.recent', { seconds: '300' })),
    }));
    expect(screen.getByRole('button', { name: t('proxy.history') }).className).toBe('active');
  });

  it('opens HTTP History filtered to a dashboard method', async () => {
    payload = populated;
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole('button', { name: 'Proxy' }));

    const search = await screen.findByPlaceholderText(t('proxy.searchPlaceholder'));
    await user.type(search, 'old');
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      String(url).includes('search=old')
    )).toBe(true));
    const page = screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') });
    await user.clear(page);
    await user.type(page, '3');
    await user.click(screen.getByRole('button', { name: t('proxy.jumpToPage') }));
    await user.click(screen.getByRole('button', { name: t('proxy.intercept') }));
    await user.click(screen.getByRole('button', { name: t('dash.title') }));

    await user.click(await screen.findByRole('button', { name: 'POST 7' }));
    expect(screen.getByRole('button', { name: t('proxy.history') }).className).toBe('active');
    expect(screen.getByPlaceholderText(t('proxy.searchPlaceholder'))).toHaveProperty('value', '');
    expect(screen.getByRole('spinbutton', { name: t('proxy.historyPageLabel') })).toHaveProperty('value', '1');
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => {
      const parsed = new URL(String(url));
      return parsed.pathname === '/api/flows'
        && parsed.searchParams.get('methods') === 'POST'
        && !parsed.searchParams.has('offset')
        && !parsed.searchParams.has('cursor')
        && !parsed.searchParams.has('search');
    })).toBe(true));
    await user.click(screen.getByRole('button', { name: t('filter.buttonActive', { count: '1' }) }));
    expect(screen.getByLabelText('POST')).toHaveProperty('checked', true);
    await user.click(screen.getByRole('button', { name: t('filter.apply') }));
    await user.type(screen.getByPlaceholderText(t('proxy.searchPlaceholder')), 'new');
    await user.click(screen.getByRole('button', { name: t('dash.title') }));
    await user.click(screen.getByRole('button', { name: 'Proxy' }));
    expect(screen.getByPlaceholderText(t('proxy.searchPlaceholder'))).toHaveProperty('value', 'new');
    await user.click(screen.getByRole('button', { name: t('dash.title') }));
    await user.click(await screen.findByRole('button', { name: 'POST 7' }));
    expect(screen.getByPlaceholderText(t('proxy.searchPlaceholder'))).toHaveProperty('value', '');
  });

  it('opens unfiltered HTTP History from the captured request total', async () => {
    payload = populated;
    const user = userEvent.setup();
    render(<App />);

    await user.click(await screen.findByRole('button', { name: t('dash.openHistory') }));
    expect(screen.getByRole('button', { name: t('proxy.history') }).className).toBe('active');
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Proxy' }).className).toContain('active');
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => {
      const parsed = new URL(String(url));
      return parsed.pathname === '/api/flows'
        && !parsed.searchParams.has('methods')
        && !parsed.searchParams.has('search');
    })).toBe(true));
  });

  it('opens and selects a dashboard host in the Target sitemap', async () => {
    payload = {
      ...populated,
      top_hosts: [{
        ...populated.top_hosts[0],
        host: 'api.test',
        scheme: 'https',
        port: 443,
      }],
    };
    const user = userEvent.setup();
    render(<App />);

    await user.click(await screen.findByText('api.test'));
    const selectedSite = await screen.findByText('https://api.test');
    await waitFor(() => expect(selectedSite.closest('.tree-row')?.className).toContain('selected'));
    expect(within(screen.getByRole('navigation')).getByRole('button', { name: 'Target' }).className).toContain('active');
  });

  it('starts on the dashboard', async () => {
    payload = populated;
    render(<App />);
    expect(await screen.findByText(t('dash.captureLive'))).toBeTruthy();
  });
});
