import { act, cleanup, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useLayoutEffect, useRef } from 'react';
import { renderWithI18n as render } from '../test-utils';
import type { PluginInfo } from '../api/types';
import { PluginWorkspaceProvider } from './PluginWorkspace';
import { openPluginActionView, usePluginWorkspace } from './pluginViewBridge';

const plugin = {
  name: 'demo', loaded: true, package: { permissions: ['actions.invoke', 'ui.downloads'] },
  ui: { views: [{ id: 'flow', title: 'Flow', entrypoint: 'ui/index.html', placement: 'tab' }] },
} as PluginInfo;
function Harness() {
  const workspace = usePluginWorkspace();
  return <>{workspace.tabs.map(({ key, view }) => <button key={key} onClick={() => workspace.select(key)}>{view.title}</button>)}{workspace.content}</>;
}
function OpenDialogWhenViewAppears() {
  const workspace = usePluginWorkspace();
  const opened = useRef(false);
  useLayoutEffect(() => {
    if (opened.current || !workspace.tabs.some(({ view }) => view.id === 'flow')) return;
    opened.current = true;
    openPluginActionView('demo', { ui: { mode: 'dialog', view: 'flow' } });
  }, [workspace.tabs]);
  return <>{workspace.content}</>;
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
describe('Plugin workspace', () => {
  it('mounts installed tab views and keeps their sandbox and download permission', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [plugin], suspended: false }) })));
    render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
    await userEvent.click(await screen.findByRole('button', { name: 'Flow' }));
    const frame = screen.getByTitle('demo: Flow');
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts allow-downloads');
    expect(frame.getAttribute('sandbox')).not.toContain('allow-same-origin');
  });
  it('opens only an owner-declared view and passes selection through the context bridge', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [plugin], suspended: false }) })));
    render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
    await screen.findByRole('button', { name: 'Flow' });
    act(() => openPluginActionView('other', { ui: { mode: 'dialog', view: 'flow' } }));
    expect(screen.queryByRole('dialog')).toBeNull();
    act(() => openPluginActionView('demo', { ui: { mode: 'dialog', view: 'flow', context: { exchange_ids: ['e1'] } } }));
    const frame = screen.getByTitle('demo: Flow') as HTMLIFrameElement;
    expect(screen.getByRole('dialog')).toBeTruthy();
    const reply = vi.spyOn(frame.contentWindow!, 'postMessage');
    window.dispatchEvent(new MessageEvent('message', { source: frame.contentWindow, data: {
      type: 'lanius.request', plugin: 'demo', id: 'context', method: 'context.get',
    } }));
    await waitFor(() => expect(reply).toHaveBeenCalledWith({
      type: 'lanius.response', id: 'context', result: { exchange_ids: ['e1'] },
    }, '*'));
    await userEvent.click(screen.getByRole('dialog').querySelector('button')!);
    expect(screen.queryByRole('dialog')).toBeNull();
  });
  it('tells only the reopened tab view about its new context', async () => {
    const views = {
      name: 'demo', loaded: true, package: { permissions: ['actions.invoke'] },
      ui: { views: [
        { id: 'flow', title: 'Flow', entrypoint: 'ui/index.html', placement: 'tab' },
        { id: 'log', title: 'Log', entrypoint: 'ui/log.html', placement: 'tab' },
      ] },
    } as PluginInfo;
    const other = {
      name: 'other', loaded: true, package: { permissions: [] },
      ui: { views: [{ id: 'flow', title: 'Other', entrypoint: 'ui/index.html', placement: 'tab' }] },
    } as unknown as PluginInfo;
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [views, other], suspended: false }) })));
    render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
    await userEvent.click(await screen.findByRole('button', { name: 'Log' }));
    act(() => openPluginActionView('demo', { ui: { mode: 'tab', view: 'flow', context: { flow_id: 'a' } } }));
    const flow = screen.getByTitle('demo: Flow') as HTMLIFrameElement;
    const log = screen.getByTitle('demo: Log') as HTMLIFrameElement;
    const toFlow = vi.spyOn(flow.contentWindow!, 'postMessage');
    const toLog = vi.spyOn(log.contentWindow!, 'postMessage');
    const changes = (spy: typeof toFlow) => spy.mock.calls.filter(([message]) => (message as { type: string }).type === 'lanius.context.changed');

    act(() => openPluginActionView('demo', { ui: { mode: 'tab', view: 'flow', context: { flow_id: 'b' } } }));
    expect(changes(toFlow)).toEqual([[{ type: 'lanius.context.changed', context: { flow_id: 'b' } }, '*']]);
    window.dispatchEvent(new MessageEvent('message', { source: flow.contentWindow, data: {
      type: 'lanius.request', plugin: 'demo', id: 'now', method: 'context.get',
    } }));
    await waitFor(() => expect(toFlow).toHaveBeenCalledWith({
      type: 'lanius.response', id: 'now', result: { flow_id: 'b' },
    }, '*'));
    // Opening again with the same values is still a new request.
    act(() => openPluginActionView('demo', { ui: { mode: 'tab', view: 'flow', context: { flow_id: 'b' } } }));
    expect(changes(toFlow)).toHaveLength(2);
    // Another view of the same plugin is not told. It is hidden, and hidden
    // tabs run their effects when shown, so look after showing it.
    await userEvent.click(screen.getByRole('button', { name: 'Log' }));
    expect(changes(toLog)).toEqual([]);
    // Nor does another plugin's request reach these frames.
    act(() => openPluginActionView('other', { ui: { mode: 'tab', view: 'flow', context: { flow_id: 'c' } } }));
    expect(changes(toFlow)).toHaveLength(2);
    expect(changes(toLog)).toEqual([]);
    expect(screen.getByTitle('other: Other')).toBeTruthy();
  });
  it('gives another plugin\'s dialog its own frame', async () => {
    const dialogView = { id: 'pick', title: 'Pick', entrypoint: 'ui/index.html' };
    const first = { name: 'first', loaded: true, package: { permissions: [] }, ui: { views: [dialogView] } } as unknown as PluginInfo;
    const second = { name: 'second', loaded: true, package: { permissions: [] }, ui: { views: [dialogView] } } as unknown as PluginInfo;
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [first, second], suspended: false }) })));
    render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await act(async () => {});
    act(() => openPluginActionView('first', { ui: { mode: 'dialog', view: 'pick', context: { secret: 'first' } } }));
    const firstFrame = screen.getByTitle('first: Pick') as HTMLIFrameElement;
    const toFirst = vi.spyOn(firstFrame.contentWindow!, 'postMessage');
    act(() => openPluginActionView('second', { ui: { mode: 'dialog', view: 'pick', context: { secret: 'second' } } }));
    expect(screen.getByTitle('second: Pick')).not.toBe(firstFrame);
    expect(toFirst).not.toHaveBeenCalled();
  });
  it('does not miss a view request dispatched as the plugin list renders', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [plugin], suspended: false }) })));
    render(<PluginWorkspaceProvider><OpenDialogWhenViewAppears /></PluginWorkspaceProvider>);
    expect(await screen.findByRole('dialog', { name: 'Flow' })).toBeTruthy();
  });
  it('hides views while execution is suspended', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [plugin], suspended: true }) })));
    render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
    await act(async () => {});
    expect(screen.queryByRole('button', { name: 'Flow' })).toBeNull();
  });
});

it('removes disabled views immediately and does not reopen a stale dialog on re-enable', async () => {
  const sockets: { onmessage?: (event: { data: string }) => void }[] = [];
  vi.stubGlobal('WebSocket', class {
    onmessage?: (event: { data: string }) => void;
    constructor() { sockets.push(this); }
    close() {}
  });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ items: [plugin], suspended: false }) })));
  render(<PluginWorkspaceProvider><Harness /></PluginWorkspaceProvider>);
  await screen.findByRole('button', { name: 'Flow' });
  act(() => openPluginActionView('demo', { ui: { mode: 'dialog', view: 'flow' } }));
  expect(screen.getByRole('dialog')).toBeTruthy();
  act(() => sockets[0].onmessage?.({ data: JSON.stringify({ type: 'plugins.changed', data: [] }) }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Flow' })).toBeNull();
  act(() => sockets[0].onmessage?.({ data: JSON.stringify({ type: 'plugins.changed', data: [plugin] }) }));
  expect(screen.getByRole('button', { name: 'Flow' })).toBeTruthy();
  expect(screen.queryByRole('dialog')).toBeNull();
});
