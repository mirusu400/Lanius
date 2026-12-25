/** Detail pane: HTTP vs raw TCP rendering. */
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { fireShortcut, renderWithI18n as render, t } from '../test-utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Activity, useState } from 'react';

import { FlowDetailView } from './FlowDetail';
import { toHex } from './bodyFormat';
import type { FlowSummary } from '../api/types';
import { getTabs, resetTabs } from '../tabs/replayStore';
import { decodeSharedRequest } from '../requestShare';
import { getFuzzerWorkspace, resetTarget, subscribeTarget, type FuzzerTarget } from '../tabs/fuzzerStore';

const httpFlow: FlowSummary = {
  id: 'h1',
  type: 'http',
  client_addr: null,
  server_addr: null,
  scheme: 'https',
  method: 'GET',
  host: 'api.test',
  port: 443,
  path: '/x',
  query: null,
  http_version: 'HTTP/1.1',
  request_size: 0,
  started_at: 1,
  status_code: 200,
  reason: 'OK',
  response_size: 2,
  response_mime: null,
  completed_at: null,
  duration_ms: null,
  error: null,
  source: 'proxy',
  comment: null,
};

/** A flow whose response body is JSON on one line. */
const jsonFlow: FlowSummary = { ...httpFlow, id: 'j1' };
const codeFlow: FlowSummary = { ...httpFlow, id: 'c1', method: 'POST' };
const modifiedFlow: FlowSummary = {
  ...httpFlow,
  id: 'm1',
  method: 'POST',
  modified: true,
  auto_modified: true,
};

const tcpFlow: FlowSummary = {
  ...httpFlow,
  id: 't1',
  type: 'tcp',
  scheme: 'tcp',
  method: 'TCP',
  port: 19100,
  path: 'tcp://api.test:19100',
  status_code: null,
  comment: '3 messages',
};

it('downloads a history asset from the response toolbar', async () => {
  const invoke = vi.fn().mockResolvedValue(null);
  vi.stubGlobal('__TAURI_INTERNALS__', { invoke });
  render(<FlowDetailView flow={{ ...httpFlow, path: '/asset.jpg' }} />);
  const button = await screen.findByRole('button', { name: t('body.downloadResponse') });
  expect(button.previousElementSibling?.getAttribute('aria-label')).toBe(t('body.showLineEndings'));
  await userEvent.click(button);
  expect(invoke).toHaveBeenCalledWith('save_response_file', expect.objectContaining({
    flowId: httpFlow.id, stage: 'recorded', defaultName: 'asset.jpg',
  }));
});

beforeEach(() => {
  resetTabs();
  resetTarget();
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input));
      const isTcp = url.href.includes('t1');
      const isJson = url.href.includes('j1');
      const isCode = url.href.includes('c1');
      const isModified = url.href.includes('m1');
      const requestCharset = url.searchParams.get('request_charset');
      const responseCharset = url.searchParams.get('response_charset');
      const body = url.pathname.includes('/body/request')
        ? (isTcp ? 'HELLO\r\n' : isCode ? '<main class="card">Hi</main>' : '')
        : (isTcp ? '220 READY\r\n' : isJson ? '{"a":1,"b":2}' : isCode ? 'const answer = 42;' : 'ok');
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        arrayBuffer: async () => new TextEncoder().encode(body).buffer,
        json: async () => ({
          ...(isTcp ? tcpFlow : isModified ? modifiedFlow : isCode ? codeFlow : httpFlow),
          request_headers: isTcp ? [] : isCode
            ? [['Host', 'api.test'], ['Content-Type', 'text/html']]
            : [['Host', 'api.test']],
          request_body: requestCharset
            ? `decoded request as ${requestCharset}`
            : isTcp ? 'HELLO\r\n' : isCode ? '<main class="card">Hi</main>' : '',
          response_headers: isTcp ? null : [['Content-Type', isCode ? 'application/javascript' : 'text/plain']],
          response_body: responseCharset
            ? `decoded response as ${responseCharset}`
            : isTcp
            ? '220 READY\r\n'
            : isJson
              ? '{"a":1,"b":2}'
              : isCode
                ? 'const answer = 42;'
              : 'ok',
          request_charset: requestCharset || 'utf-8',
          response_charset: responseCharset || 'utf-8',
          request_variants: isModified
            ? {
                original: {
                  method: 'POST', scheme: 'https', host: 'api.test', port: 443,
                  path: '/original', http_version: 'HTTP/1.1',
                  headers: [['Host', 'api.test']], body: 'before', charset: 'utf-8',
                  content_encoding: null, body_decoded: false, decode_error: null,
                },
                auto_modified: {
                  method: 'POST', scheme: 'https', host: 'api.test', port: 443,
                  path: '/automatic', http_version: 'HTTP/1.1',
                  headers: [['Host', 'api.test']], body: 'automatic', charset: 'utf-8',
                  content_encoding: null, body_decoded: false, decode_error: null,
                },
                modified: {
                  method: 'PUT', scheme: 'https', host: 'api.test', port: 443,
                  path: '/final', http_version: 'HTTP/1.1',
                  headers: [['Host', 'api.test']], body: 'final', charset: 'utf-8',
                  content_encoding: null, body_decoded: false, decode_error: null,
                },
              }
            : null,
        }),
      } as Response;
    }),
  );
});

afterEach(() => {
  cleanup();
  window.getSelection()?.removeAllRanges();
  vi.unstubAllGlobals();
});

describe('toHex', () => {
  it('produces offset, hex and ascii columns', () => {
    expect(toHex('AB')).toBe('00000000  41 42' + ' '.repeat(42) + '  |AB|');
  });

  it('replaces unprintable bytes with dots', () => {
    expect(toHex('\r\n')).toContain('|..|');
  });

  it('wraps at 16 bytes', () => {
    expect(toHex('x'.repeat(20)).split('\n')).toHaveLength(2);
  });

  it('returns an empty string for empty input (the caller localises it)', () => {
    expect(toHex('')).toBe('');
  });
});

describe('FlowDetailView', () => {
  it('offers double-encoding repair without changing captured text by default', async () => {
    const broken = '<title>í\u0095\u009cêµ\u00adë\u008f\u0099ì\u0084\u009cë°\u009cì \u0084</title>';
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const repaired = new URL(String(input)).searchParams.get('repair_response_mojibake') === 'true';
      return { ok: true, status: 200, json: async () => ({
        ...httpFlow,
        request_headers: [], request_body: '',
        response_headers: [['Content-Type', 'text/html; charset=utf-8']],
        response_body: repaired ? '<title>한국동서발전</title>' : broken,
        response_body_mojibake_detected: true,
        response_body_mojibake_repaired: repaired,
      }) } as Response;
    });

    render(<FlowDetailView flow={httpFlow} />);

    expect(await screen.findByText(t('detail.repairMojibake'))).toBeTruthy();
    expect(screen.queryByText('한국동서발전')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: t('detail.repairMojibake') }));
    expect(await screen.findByText('한국동서발전')).toBeTruthy();
    expect(screen.getByText(t('detail.mojibakeRepaired'))).toBeTruthy();
    expect(vi.mocked(fetch).mock.calls.some(([url]) =>
      new URL(String(url)).searchParams.get('repair_response_mojibake') === 'true')).toBe(true);
  });

  it('remembers exchange layout without remounting either message pane', async () => {
    const splitStorageKey = 'lanius.test.exchange';
    const layoutKey = `${splitStorageKey}.layout`;
    window.localStorage.removeItem(layoutKey);
    const { container, unmount } = render(<FlowDetailView flow={httpFlow} splitStorageKey={splitStorageKey} />);
    await waitFor(() => expect(bodyText(1)).toBe('ok'));
    await userEvent.click(screen.getAllByRole('tab', { name: t('detail.view.raw') })[1]);
    const response = container.querySelectorAll('.detail-half')[1];
    const toggle = screen.getByRole('button', { name: t('detail.exchangeSideBySide') });
    expect(toggle.nextElementSibling?.textContent).toContain(t('detail.revealSecrets'));
    await userEvent.click(toggle);
    expect(response).toBe(container.querySelectorAll('.detail-half')[1]);
    expect(response.parentElement?.parentElement?.classList.contains('split-h')).toBe(true);
    expect(response.querySelector('[aria-selected="true"]')?.textContent).toBe(t('detail.view.raw'));
    expect(window.localStorage.getItem(layoutKey)).toBe('horizontal');

    unmount();
    render(<FlowDetailView flow={httpFlow} splitStorageKey={splitStorageKey} />);
    expect(screen.getByRole('button', { name: t('detail.exchangeSideBySide') }).getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: t('detail.exchangeSideBySide') }));
    expect(window.localStorage.getItem(layoutKey)).toBe('vertical');
    window.localStorage.removeItem(layoutKey);
  });

  it('explains omitted media bodies in parsed, raw and preview views while preserving headers', async () => {
    vi.mocked(fetch).mockResolvedValue({ ok: true, status: 200, json: async () => ({
      ...httpFlow, response_body_omitted: true, response_size: 5 * 1024 * 1024,
      request_headers: [], request_body: '', response_body: '',
      response_headers: [['Content-Type', 'video/mp4'], ['Content-Length', '5242880']],
    }) } as Response);
    render(<FlowDetailView flow={httpFlow} />);
    const message = t('detail.mediaBodyOmitted', { size: '5.0 MB' });
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.getByText('video/mp4')).toBeTruthy();
    const user = userEvent.setup();
    await user.click(screen.getAllByRole('tab', { name: t('detail.view.raw') })[1]);
    expect(screen.getByText(message)).toBeTruthy();
    await user.click(screen.getByRole('tab', { name: t('detail.view.preview') }));
    expect(screen.getByText(message)).toBeTruthy();
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('response-preview'))).toBe(false);
  });

  it('loads a truncated body one bounded chunk at a time', async () => {
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/body/response/preview')) {
        return { ok: true, status: 200, json: async () => ({
          text: 'second', charset: 'utf-8', offset: 5, next_offset: 11,
          total_bytes: 11, truncated: false,
        }) } as Response;
      }
      return { ok: true, status: 200, json: async () => ({
        ...httpFlow,
        request_headers: [['Host', 'api.test']], request_body: '',
        response_headers: [['Content-Type', 'text/plain']], response_body: 'first',
        response_body_captured_size: 11, response_body_preview_size: 5,
        response_body_truncated: true, response_body_chunkable: true,
      }) } as Response;
    });
    render(<FlowDetailView flow={httpFlow} />);
    expect(await screen.findByText(t('detail.loadMore'))).toBeTruthy();
    expect(bodyText(1)).toBe('first');
    await userEvent.click(screen.getByRole('button', { name: t('detail.loadMore') }));
    await waitFor(() => expect(bodyText(1)).toBe('firstsecond'));
    expect(screen.queryByText(t('detail.loadMore'))).toBeNull();
    const call = vi.mocked(fetch).mock.calls.find(([url]) =>
      String(url).includes('/body/response/preview'));
    expect(new URL(String(call?.[0])).searchParams.get('offset')).toBe('5');
  });

  it('sends the selected request with its headers and body through both shortcuts', async () => {
    const onSentToReplay = vi.fn();
    render(<FlowDetailView flow={codeFlow} onSentToReplay={onSentToReplay} />);
    await waitFor(() => expect(bodyText(1)).toBe('const answer = 42;'));
    fireShortcut('request.sendToReplay');
    await waitFor(() => expect(getTabs()).toHaveLength(1));
    expect(getTabs()[0].text).toContain('POST /x HTTP/1.1');
    expect(getTabs()[0].text).toContain('Content-Type: text/html');
    expect(getTabs()[0].text).toContain('<main class="card">Hi</main>');
    expect(onSentToReplay).toHaveBeenCalledTimes(1);
    expect(screen.getByText(t('toast.requestTransferred', { tool: 'Replay' }))).toBeTruthy();
    const sent: { target: FuzzerTarget | null } = { target: null };
    const unsubscribe = subscribeTarget((target) => { sent.target = target; });
    fireShortcut('request.sendToFuzzer');
    await waitFor(() => expect(sent.target).not.toBeNull());
    unsubscribe();
    expect(sent.target?.template).toBe(getTabs()[0].text.replace(/\r\n/g, '\n'));
    expect(sent.target?.url).toBe('https://api.test');
    expect(screen.getByText(t('toast.requestTransferred', { tool: 'Fuzzer' }))).toBeTruthy();
  });

  it('exports the complete request, with no import into history', async () => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('const answer = 42;'));

    await user.click(screen.getByRole('button', { name: t('replay.export') }));
    expect(await screen.findByText(t('replay.exported'))).toBeTruthy();
    const shared = decodeSharedRequest(await navigator.clipboard.readText());
    expect(shared?.url).toBe('https://api.test');
    expect(shared?.title).toBe('POST /x');
    expect(shared?.text).toContain('<main class="card">Hi</main>');
    expect(getTabs()).toHaveLength(0);
    // Nothing can be imported into captured history.
    expect(screen.queryByRole('button', { name: t('replay.import') })).toBeNull();
  });

  it('offers no export for a raw TCP stream', async () => {
    render(<FlowDetailView flow={tcpFlow} />);
    await waitFor(() => expect(half(0)?.textContent).toContain('HELLO'));
    expect(screen.queryByRole('button', { name: t('replay.export') })).toBeNull();
  });

  describe.each(['Replay', 'Fuzzer'] as const)('sending unmasked requests to %s', (tool) => {
    it.each(['menu', 'shortcut'] as const)('preserves sensitive headers through the %s while the detail stays masked', async (action) => {
      vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
        const url = new URL(String(input));
        const reveal = url.searchParams.get('reveal') === 'true';
        return { ok: true, status: 200, json: async () => ({
          ...httpFlow,
          request_headers: [
            ['Host', 'api.test'],
            ['Authorization', reveal ? 'Bearer original-token' : '<redacted>'],
            ['Cookie', reveal ? 'session=original-session' : '<redacted>'],
          ],
          request_body: 'original body', response_headers: [], response_body: '',
        }) } as Response;
      });
      render(<FlowDetailView flow={httpFlow} />);
      await userEvent.click(screen.getByRole('checkbox'));
      await waitFor(() => expect(screen.getAllByText('<redacted>')).toHaveLength(2));
      expect(screen.getByRole('checkbox')).toHaveProperty('checked', false);

      if (action === 'menu') {
        fireEvent.contextMenu(half(0)!);
        fireEvent.click(screen.getByRole('menuitem', { name: t(`menu.sendTo${tool}`) }));
      } else {
        fireShortcut(`request.sendTo${tool}`);
      }

      const sentText = () => tool === 'Replay'
        ? getTabs()[0]?.text
        : getFuzzerWorkspace().tabs[0]?.template;
      await waitFor(() => expect(sentText()).toContain('Authorization: Bearer original-token'));
      expect(sentText()).toContain('Cookie: session=original-session');
      expect(sentText()).toContain('original body');
      expect(sentText()).not.toContain('<redacted>');
      expect(screen.getAllByText('<redacted>')).toHaveLength(2);
      expect(screen.queryByText('Bearer original-token')).toBeNull();
      const request = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes('/replay-request'));
      expect(new URL(String(request?.[0])).searchParams.get('reveal')).toBe('true');
    });
  });

  it('preserves the selected request charset when fetching the unmasked editor request', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('ok'));
    await userEvent.selectOptions(screen.getByRole('combobox', {
      name: t('detail.charsetFor', { pane: t('detail.request') }),
    }), 'cp949');
    await waitFor(() => expect(bodyText(0)).toBe('decoded request as cp949'));
    fireShortcut('request.sendToReplay');
    await waitFor(() => expect(getTabs()).toHaveLength(1));
    expect(getTabs()[0].text).toContain('decoded request as cp949');
    const request = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes('/replay-request'));
    const params = new URL(String(request?.[0])).searchParams;
    expect(params.get('request_charset')).toBe('cp949');
    expect(params.get('reveal')).toBe('true');
  });

  it('shows the success toast only after the request finishes transferring', async () => {
    let complete!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { complete = resolve; });
    vi.stubGlobal('fetch', vi.fn(() => pending));
    render(<FlowDetailView flow={httpFlow} />);
    fireShortcut('request.sendToReplay');
    expect(screen.queryByText(t('toast.requestTransferred', { tool: 'Replay' }))).toBeNull();
    expect(getTabs()).toHaveLength(0);
    complete({
      ok: true, status: 200, statusText: 'OK',
      json: async () => ({
        ...httpFlow, request_headers: [['Host', 'api.test']], request_body: '',
        response_headers: [], response_body: '',
      }),
    } as Response);
    expect(await screen.findByText(t('toast.requestTransferred', { tool: 'Replay' }))).toBeTruthy();
    expect(getTabs()).toHaveLength(1);
  });

  it('fetches the newly selected request instead of sending stale detail', async () => {
    const { rerender } = render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('const answer = 42;'));
    rerender(<FlowDetailView flow={httpFlow} />);
    fireShortcut('request.sendToReplay');
    await waitFor(() => expect(getTabs()).toHaveLength(1));
    expect(getTabs()[0].text).toContain('GET /x HTTP/1.1');
    expect(getTabs()[0].text).not.toContain('<main');
  });

  it('stops dispatching request shortcuts while its workspace tab is hidden', async () => {
    const { rerender } = render(<Activity mode="visible"><FlowDetailView flow={httpFlow} /></Activity>);
    await screen.findByText('ok');
    rerender(<Activity mode="hidden"><FlowDetailView flow={httpFlow} /></Activity>);
    fireShortcut('request.sendToReplay');
    expect(getTabs()).toHaveLength(0);
    rerender(<Activity mode="visible"><FlowDetailView flow={httpFlow} /></Activity>);
    fireShortcut('request.sendToReplay');
    await waitFor(() => expect(getTabs()).toHaveLength(1));
  });

  const half = (index: number) => document.querySelectorAll('.detail-half')[index];
  const bodyText = (index: number) => half(index)?.querySelector('pre.body')?.textContent;

  it('shows request and response together, not one at a time', async () => {
    // Comparing what was sent with what came back is the usual reason to open a flow.
    render(<FlowDetailView flow={httpFlow} />);
    expect(await screen.findByText(t('detail.request'))).toBeTruthy();
    expect(screen.getByText(`${t('detail.response')} (200)`)).toBeTruthy();
  });

  it('lets request and response use independent charsets and display toggles', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('ok'));
    const numberToggles = screen.getAllByRole('button', { name: t('body.showLineNumbers') });
    expect(half(1).querySelector('pre.body .code-line-number')?.getAttribute('data-line')).toBe('1');
    await userEvent.click(numberToggles[1]);
    expect(half(0).querySelector('.code-line-number')).toBeTruthy();
    expect(half(1).querySelector('.code-line-number')).toBeNull();

    const requestCharset = screen.getByRole('combobox', {
      name: t('detail.charsetFor', { pane: t('detail.request') }),
    });
    const responseCharset = screen.getByRole('combobox', {
      name: t('detail.charsetFor', { pane: `${t('detail.response')} (200)` }),
    });
    expect(requestCharset.textContent).toContain(t('detail.charsetAuto', { charset: 'utf-8' }));

    await userEvent.selectOptions(responseCharset, 'shift_jis');
    await waitFor(() => expect(bodyText(1)).toBe('decoded response as shift_jis'));
    let url = new URL(String(vi.mocked(fetch).mock.calls.at(-1)?.[0]));
    expect(url.searchParams.get('response_charset')).toBe('shift_jis');
    expect(url.searchParams.has('request_charset')).toBe(false);

    await userEvent.selectOptions(requestCharset, 'cp949');
    await waitFor(() => expect(bodyText(0)).toBe('decoded request as cp949'));
    url = new URL(String(vi.mocked(fetch).mock.calls.at(-1)?.[0]));
    expect(url.searchParams.get('request_charset')).toBe('cp949');
    expect(url.searchParams.get('response_charset')).toBe('shift_jis');
  });

  it('does not offer a character encoding for raw TCP streams', async () => {
    render(<FlowDetailView flow={tcpFlow} />);
    await screen.findByText(t('detail.toServer'));
    expect(screen.queryAllByRole('combobox')).toHaveLength(0);
  });

  it('parses headers for HTTP flows', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await waitFor(() => expect(screen.getAllByText(t('detail.headers')).length).toBe(2));
    expect(screen.getByText('Host')).toBeTruthy();
    expect(screen.getByText('Content-Type')).toBeTruthy();
  });

  it('offers a raw view that reads as HTTP', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    const tabs = await screen.findAllByRole('tab', { name: t('detail.view.raw') });
    await userEvent.click(tabs[0]);
    await waitFor(() => expect(half(0)?.querySelector('pre.raw-view')?.textContent).toContain('Host: api.test'));
    const raw = half(0)?.querySelector('pre.raw-view');
    expect(raw?.textContent).toContain('GET /x HTTP/1.1');
    expect(raw?.querySelector('.hljs-keyword')?.textContent).toBe('GET');
  });

  it('the raw response carries the status line', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    const tabs = await screen.findAllByRole('tab', { name: t('detail.view.raw') });
    await userEvent.click(tabs[1]);
    await waitFor(() => expect(half(1)?.querySelector('pre.raw-view')?.textContent).toContain('HTTP/1.1 200 OK'));
    const raw = half(1)?.querySelector('pre.raw-view');
    expect(raw?.textContent).toContain('ok');
  });

  it('colours HTML requests and JavaScript responses in parsed and raw views', async () => {
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(0)).toBe('<main class="card">Hi</main>'));
    expect(half(0)?.querySelector('pre.body .hljs-name')?.textContent).toBe('main');
    expect(bodyText(1)).toBe('const answer = 42;');
    expect(half(1)?.querySelector('pre.body .hljs-keyword')?.textContent).toBe('const');

    const tabs = screen.getAllByRole('tab', { name: t('detail.view.raw') });
    await userEvent.click(tabs[0]);
    await userEvent.click(tabs[1]);
    const request = half(0)?.querySelector('pre.raw-view');
    const response = half(1)?.querySelector('pre.raw-view');
    expect(request?.textContent).toBe('POST /x HTTP/1.1\r\nHost: api.test\r\nContent-Type: text/html\r\n\r\n<main class="card">Hi</main>');
    expect(request?.querySelector('.hljs-name')?.textContent).toBe('main');
    expect(response?.textContent).toBe('HTTP/1.1 200 OK\r\nContent-Type: application/javascript\r\n\r\nconst answer = 42;');
    expect(response?.querySelector('.hljs-keyword')?.textContent).toBe('const');
  });

  it('offers a hex view of the same bytes', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    const tabs = await screen.findAllByRole('tab', { name: t('detail.view.hex') });
    await userEvent.click(tabs[0]);
    // "GET" in hex.
    await waitFor(() => expect(document.body.textContent).toContain('47 45 54'));
  });

  it('dumps captured response bytes instead of re-encoding decoded text', async () => {
    const captured = Uint8Array.from([0xed, 0x95, 0x9c]);
    vi.mocked(fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/body/response?')) {
        return { ok: true, status: 200, arrayBuffer: async () => captured.buffer } as Response;
      }
      return { ok: true, status: 200, json: async () => ({
        ...httpFlow,
        response_size: captured.length,
        response_body_captured_size: captured.length,
        request_headers: [], request_body: '',
        response_headers: [['Content-Type', 'text/plain; charset=utf-8']],
        response_body: 'í\u0095\u009c',
      }) } as Response;
    });

    render(<FlowDetailView flow={httpFlow} />);
    const tabs = await screen.findAllByRole('tab', { name: t('detail.view.hex') });
    await userEvent.click(tabs[1]);

    await waitFor(() => expect(half(1)?.textContent).toContain('ed 95 9c'));
    expect(half(1)?.textContent).not.toContain('c3 ad c2 95 c2 9c');
  });

  it('does not offer to parse a raw TCP stream', async () => {
    // It has no headers, so parsing would only produce an empty table.
    render(<FlowDetailView flow={tcpFlow} />);
    await waitFor(() =>
      expect(screen.queryAllByRole('tab', { name: t('detail.view.parsed') })).toHaveLength(0),
    );
    expect(screen.getAllByRole('tab', { name: t('detail.view.hex') }).length).toBe(2);
  });

  it('labels TCP directions instead of request and response', async () => {
    render(<FlowDetailView flow={tcpFlow} />);
    expect(await screen.findByText(t('detail.toServer'))).toBeTruthy();
    expect(screen.getByText(t('detail.toClient'))).toBeTruthy();
  });

  it('keeps the TCP message count, which says it is several exchanges', async () => {
    render(<FlowDetailView flow={tcpFlow} />);
    expect(await screen.findByText('3 messages')).toBeTruthy();
  });

  it('has no send buttons: those moved to the right-click menu', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await screen.findByText(t('detail.request'));
    expect(screen.queryByRole('button', { name: t('menu.sendToReplay') })).toBeNull();
    expect(screen.queryByRole('button', { name: t('menu.sendToFuzzer') })).toBeNull();
  });

  it('offers the shared request actions on right-click', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    const half = (await screen.findByText(t('detail.request'))).closest('section')!;
    fireEvent.contextMenu(half);
    expect(screen.getByRole('menuitem', { name: t('menu.sendToReplay') })).toBeTruthy();
    expect(screen.getByRole('menuitem', { name: t('menu.sendToFuzzer') })).toBeTruthy();
    fireEvent.click(screen.getByRole('menuitem', { name: t('menu.copyUrl') }));
    expect(await navigator.clipboard.readText()).toBe('https://api.test/x');
    expect(await screen.findByText(t('menu.copied'))).toBeTruthy();
  });

  it('copies selected request or response text from the right-click menu', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('ok'));
    const responseBody = half(1)!.querySelector('pre.body')!;
    const selection = window.getSelection()!;
    const range = document.createRange();
    range.selectNodeContents(responseBody);
    selection.removeAllRanges();
    selection.addRange(range);

    fireEvent.contextMenu(responseBody);
    const copy = screen.getByRole('menuitem', { name: t('editor.copy') });
    expect((copy as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(copy);
    expect(await navigator.clipboard.readText()).toBe('ok');
    expect(await screen.findByText(t('menu.copied'))).toBeTruthy();
  });

  it('does not copy a stale selection from the other message pane', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await waitFor(() => expect(bodyText(1)).toBe('ok'));
    const request = half(0)!;
    const responseBody = half(1)!.querySelector('pre.body')!;
    const selection = window.getSelection()!;
    const range = document.createRange();
    range.selectNodeContents(responseBody);
    selection.removeAllRanges();
    selection.addRange(range);

    fireEvent.contextMenu(request);
    expect((screen.getByRole('menuitem', { name: t('editor.copy') }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('keeps the right-clicked request as the menu target when selection changes', async () => {
    const { rerender } = render(<FlowDetailView flow={httpFlow} />);
    const half = (await screen.findByText(t('detail.request'))).closest('section')!;
    fireEvent.contextMenu(half);
    rerender(<FlowDetailView flow={{ ...httpFlow, id: 'other', host: 'other.test' }} />);
    fireEvent.click(screen.getByRole('menuitem', { name: t('menu.copyUrl') }));
    expect(await navigator.clipboard.readText()).toBe('https://api.test/x');
  });

  it('keeps the reveal toggle reachable next to a long URL', async () => {
    // The URL has to be the element that shrinks. When it was not, the
    // toggle was laid out past the right edge of the pane and could not
    // be clicked at all.
    render(<FlowDetailView flow={httpFlow} />);
    await screen.findByText(t('detail.request'));
    const toggle = document.querySelector('.detail-url .reveal');
    const url = document.querySelector('.detail-url-text');
    expect(toggle).toBeTruthy();
    expect(url).toBeTruthy();
    // The URL is inside its own shrinkable box rather than a direct
    // child competing with the toggle for space.
    expect(url!.contains(toggle!)).toBe(false);
  });

  it('shows sensitive headers by default and lets the user hide them', async () => {
    render(<FlowDetailView flow={httpFlow} />);
    await screen.findByText(t('detail.request'));
    const toggle = screen.getByRole('checkbox');
    expect((toggle as HTMLInputElement).checked).toBe(true);
    await userEvent.click(toggle);
    expect((toggle as HTMLInputElement).checked).toBe(false);
  });

  it('lays out a JSON body, which arrives as one line', async () => {
    // Captured JSON is unreadable as it comes off the wire.
    render(<FlowDetailView flow={jsonFlow} />);
    await waitFor(() => expect(bodyText(1)).toContain('"a": 1'));
  });

  it('offers the exact bytes when the body has been laid out', async () => {
    render(<FlowDetailView flow={jsonFlow} />);
    const toggle = await screen.findByRole('button', { name: t('body.showRaw') });
    await userEvent.click(toggle);
    expect(bodyText(1)).toBe('{"a":1,"b":2}');
  });

  it('goes back to the laid-out view', async () => {
    render(<FlowDetailView flow={jsonFlow} />);
    await userEvent.click(
      await screen.findByRole('button', { name: t('body.showRaw') }),
    );
    await userEvent.click(
      await screen.findByRole('button', { name: t('body.showPretty') }),
    );
    expect(bodyText(1)).toContain('"a": 1');
  });

  it('does not offer the choice for a body it cannot lay out', async () => {
    // A control that does nothing is worse than no control.
    render(<FlowDetailView flow={httpFlow} />);
    await screen.findByText(t('detail.request'));
    expect(screen.queryByRole('button', { name: t('body.showRaw') })).toBeNull();
  });

  it('switches between original, automatic, and final request snapshots', async () => {
    render(<FlowDetailView flow={modifiedFlow} />);

    expect(await screen.findByText('final')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('tab', { name: t('detail.originalRequest') }),
    );
    expect(await screen.findByText('before')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('tab', { name: t('detail.autoModifiedRequest') }),
    );
    expect(await screen.findByText('automatic')).toBeTruthy();
  });

  it('keeps the chosen request snapshot when its tab is hidden and shown', async () => {
    function Harness() {
      const [visible, setVisible] = useState(true);
      return <>
        <button onClick={() => setVisible((current) => !current)}>switch tab</button>
        <Activity mode={visible ? 'visible' : 'hidden'}>
          <FlowDetailView flow={modifiedFlow} />
        </Activity>
      </>;
    }

    const user = userEvent.setup();
    render(<Harness />);
    await user.click(await screen.findByRole('tab', { name: t('detail.originalRequest') }));
    expect(await screen.findByText('before')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'switch tab' }));
    await user.click(screen.getByRole('button', { name: 'switch tab' }));

    expect(await screen.findByText('before')).toBeTruthy();
    expect(screen.getByRole('tab', { name: t('detail.originalRequest') }).getAttribute('aria-selected')).toBe('true');
  });

  it('prompts when nothing is selected', () => {
    render(<FlowDetailView flow={null} />);
    expect(screen.getByText(t('detail.selectPrompt'))).toBeTruthy();
  });

  it('highlights the history query in parsed headers and body', async () => {
    render(<FlowDetailView flow={codeFlow} searchQuery="main" />);
    await waitFor(() => expect(half(0)?.querySelector('pre.body')?.textContent).toContain('<main'));
    expect(half(0)?.querySelector('pre.body mark')?.textContent).toBe('main');
    expect(half(0)?.querySelector('pre.body .hljs-name')).toBeTruthy();
  });

  it.each([false, true])('selects only the request body in Pretty (Command=%s)', async (metaKey) => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(0)).toContain('<main'));
    const body = half(0)!.querySelector<HTMLElement>('pre.body')!;
    await user.click(body.querySelector('.hljs-name')!);
    expect(document.activeElement).toBe(body);
    fireEvent.keyDown(document.activeElement!, { key: 'a', ctrlKey: !metaKey, metaKey });
    expect(window.getSelection()?.toString()).toBe(body.textContent);
    expect(window.getSelection()?.toString()).not.toContain('api.test');
    expect(window.getSelection()?.toString()).not.toContain('const answer');
  });

  it('selects only the raw request immediately after switching its view', async () => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(0)).toContain('<main'));
    const tab = screen.getAllByRole('tab', { name: t('detail.view.raw') })[0];
    await user.click(tab);
    fireEvent.keyDown(tab, { key: 'a', ctrlKey: true });
    const raw = half(0)!.querySelector('pre.raw-view')!;
    expect(window.getSelection()?.toString()).toBe(raw.textContent);
    expect(window.getSelection()?.toString()).toContain('POST /x HTTP/1.1');
    expect(window.getSelection()?.toString()).not.toContain('const answer');
  });

  it('selects only the response text preview immediately after switching its view', async () => {
    const baseFetch = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((input, init) => String(input).includes('/response-preview')
      ? Promise.resolve({ ok: true, json: async () => ({ kind: 'text', text: 'preview content', mime: 'text/plain' }) } as Response)
      : baseFetch(input, init));
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(0)).toContain('<main'));
    const tab = screen.getByRole('tab', { name: t('detail.view.preview') });
    await user.click(tab);
    await screen.findByText('preview content');
    fireEvent.keyDown(tab, { key: 'a', metaKey: true });
    expect(window.getSelection()?.toString()).toBe('preview content');
    expect(document.activeElement?.classList.contains('response-preview-text')).toBe(true);
  });

  it('keeps select-all native inside the pane search field', async () => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(0)).toContain('<main'));
    await user.click(screen.getByRole('button', { name: t('detail.findIn', { pane: t('detail.request') }) }));
    const input = half(0)!.querySelector<HTMLInputElement>('input[type="search"]')!;
    await user.type(input, 'main');
    expect(fireEvent.keyDown(input, { key: 'a', ctrlKey: true })).toBe(true);
    expect(document.activeElement).toBe(input);
    expect(window.getSelection()?.toString()).toBe('');
  });

  it('opens a scoped find with Ctrl+F, navigates matches, and restores history highlights on close', async () => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} searchQuery="main" />);
    await waitFor(() => expect(bodyText(0)).toContain('<main'));
    fireEvent.pointerDown(half(0)!);
    fireEvent.keyDown(window, { key: 'f', ctrlKey: true });
    const input = half(0)?.querySelector<HTMLInputElement>('input[type="search"]');
    expect(input).toBeTruthy();
    expect(half(1)?.querySelector('input[type="search"]')).toBeNull();
    await user.clear(input!);
    await user.type(input!, 'main');
    expect(half(0)?.querySelector('.detail-find-count')?.textContent).toBe('1/2');
    await user.click(half(0)!.querySelector<HTMLButtonElement>(`button[aria-label="${t('detail.findNext')}"]`)!);
    expect(half(0)?.querySelector('.detail-find-count')?.textContent).toBe('2/2');
    expect(half(0)?.querySelector('pre.body mark.find-current')?.textContent).toBe('main');
    fireEvent.keyDown(input!, { key: 'Escape' });
    expect(half(0)?.querySelector('input[type="search"]')).toBeNull();
    expect(half(0)?.querySelectorAll('pre.body mark').length).toBeGreaterThan(0);
  });

  it('keeps Ctrl+F in a history filter input for the browser', async () => {
    render(<><input aria-label="history filter" /><FlowDetailView flow={httpFlow} /></>);
    await screen.findByText(t('detail.request'));
    const filter = screen.getByRole('textbox', { name: 'history filter' });
    filter.focus();
    fireEvent.keyDown(filter, { key: 'f', ctrlKey: true });
    expect(document.querySelector('.detail-find-bar')).toBeNull();
  });

  it('opens response find with Cmd+F and keeps the query when switching to raw', async () => {
    const user = userEvent.setup();
    render(<FlowDetailView flow={codeFlow} />);
    await waitFor(() => expect(bodyText(1)).toContain('const answer'));
    fireEvent.pointerDown(half(1)!);
    fireEvent.keyDown(window, { key: 'f', metaKey: true });
    const input = half(1)?.querySelector<HTMLInputElement>('input[type="search"]');
    expect(input).toBeTruthy();
    await user.type(input!, 'answer');
    expect(half(1)?.querySelector('.detail-find-count')?.textContent).toBe('1/1');
    await user.click(screen.getAllByRole('tab', { name: t('detail.view.raw') })[1]);
    expect(half(1)?.querySelector('pre.raw-view mark.find-current')?.textContent).toBe('answer');
    expect(half(1)?.querySelector('.detail-find-count')?.textContent).toBe('1/1');
  });
});

it('shows loading circles in both panes, cancels the old selection and ignores its late response', async () => {
  const baseFetch = vi.mocked(fetch).getMockImplementation()!;
  const pending = new Map<string, (value: Response) => void>();
  const signals: AbortSignal[] = [];
  vi.mocked(fetch).mockImplementation((input, init) => {
    const url = new URL(String(input));
    if (url.pathname === '/api/flows/h1' || url.pathname === '/api/flows/next') {
      if (init?.signal) signals.push(init.signal);
      return new Promise<Response>(resolve => pending.set(url.pathname, resolve));
    }
    return baseFetch(input, init);
  });
  const { rerender } = render(<FlowDetailView flow={httpFlow} />);
  expect(screen.getAllByRole('status', { name: t('detail.preview.loading') })).toHaveLength(2);
  rerender(<FlowDetailView flow={{ ...httpFlow, id: 'next' }} />);
  expect(signals[0].aborted).toBe(true);
  const detail = (id: string, body: string) => ({ ok: true, json: async () => ({ ...httpFlow, id, request_headers: [], request_body: '', response_headers: [], response_body: body }) }) as Response;
  pending.get('/api/flows/next')!(detail('next', 'new selection'));
  expect(await screen.findByText('new selection')).toBeTruthy();
  pending.get('/api/flows/h1')!(detail('h1', 'stale selection'));
  await waitFor(() => expect(screen.queryByText('stale selection')).toBeNull());
});
