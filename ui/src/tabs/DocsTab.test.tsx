/** Docs tab. */
import { cleanup, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import App from '../App';
import { DocsTab, resetDocsPage } from './DocsTab';
import { docPages } from '../docs/pages';
import { openDocsPage } from '../docs/navigation';
import { wikiGroups } from '../docs/wiki';
import { renderWithI18n as render, t, TEST_LOCALE } from '../test-utils';
import { LOCALES } from '../i18n';

beforeEach(resetDocsPage);
afterEach(cleanup);

/** Open the capture page: these assertions are about its content, and it
 * is no longer the page the tab opens on. */
async function openPage(englishTitle: string, koreanTitle: string) {
  const title = TEST_LOCALE === 'ko' ? koreanTitle : englishTitle;
  // The nav button's accessible name is the title followed by the summary,
  // so match on the start of the text rather than building a regex out of
  // a title that may contain regex characters.
  const button = Array.from(document.querySelectorAll<HTMLButtonElement>('.docs-nav > button'))
    .find((node) => (node.textContent ?? '').startsWith(title));
  if (!button) throw new Error(`no docs page named ${title}`);
  await userEvent.click(button);
}

describe('DocsTab', () => {
  it('opens the bundled wiki index and follows its article links', async () => {
    render(<DocsTab />);
    expect(screen.getByRole('heading', { level: 1, name: 'Features' })).toBeTruthy();
    expect(screen.getByText(t('docs.wikiEnglish'))).toBeTruthy();
    await userEvent.click(screen.getByRole('link', { name: 'Proxy History' }));
    expect(screen.getByRole('heading', { level: 1, name: 'Proxy History' })).toBeTruthy();
    await userEvent.click(screen.getByRole('link', { name: 'Replay' }));
    expect(screen.getByRole('heading', { level: 1, name: 'Replay' })).toBeTruthy();
  });

  it('links each wiki page and linked quick guide to its website page', async () => {
    render(<DocsTab />);
    const viewOnWeb = () => screen.getByRole('link', { name: t('docs.viewOnWeb') }).getAttribute('href');
    expect(viewOnWeb()).toBe('https://lanius.app/features');
    await userEvent.click(screen.getByRole('button', { name: 'Release 0.7.0' }));
    expect(viewOnWeb()).toBe('https://lanius.app/releases/v0-7-0');
    await openPage('Cookie import', '쿠키 가져오기');
    expect(viewOnWeb()).toBe('https://lanius.app/cookie-import');
    await openPage('Firefox CA certificate', 'Firefox CA 인증서');
    expect(screen.queryByRole('link', { name: t('docs.viewOnWeb') })).toBeNull();
  });

  it('only links quick guides to wiki pages that exist', () => {
    for (const locale of LOCALES) {
      for (const page of docPages(locale).filter((item) => item.web)) {
        expect(wikiGroups.some((group) => group.pages.some((item) => item.id === page.web))).toBe(true);
      }
    }
  });

  it('renders wiki tables from the Markdown source', async () => {
    render(<DocsTab />);
    await userEvent.click(screen.getByRole('button', { name: 'Fuzzer' }));
    expect(screen.getByRole('table')).toBeTruthy();
    expect(screen.getByRole('cell', { name: 'Cartesian product' })).toBeTruthy();
  });

  it('documents what an agent can actually do, including acting', async () => {
    // Must name the tools and be honest that some act rather than look.
    render(<DocsTab />);
    await openPage('AI agents (MCP)', 'AI 에이전트 (MCP)');
    const body = document.querySelector('.docs-body')!.textContent ?? '';
    expect(body).toContain('list_flows');
    expect(body).toContain('send_request');
    expect(body).toContain('reveal_secrets');
    // And carry a config a reader can paste.
    const code = document.querySelector('.docs-code')?.textContent ?? '';
    expect(code).toContain('mcpServers');
    // The doubled path is what a client actually needs; /mcp alone fails
    // to connect, so the sample must not teach the short one.
    expect(code).toContain('/mcp/mcp');
  });

  it('explains binding beyond this machine, and the risk', async () => {
    // The listener page is what a user reaches for when a phone cannot
    // use the proxy, so it has to cover the address and say what it costs.
    render(<DocsTab />);
    await openPage('Proxy listener', '프록시 리스너');
    const body = document.querySelector('.docs-body')!.textContent ?? '';
    expect(body).toContain('0.0.0.0');
    expect(body).toContain('127.0.0.1');
    const risk = TEST_LOCALE === 'ko' ? '트래픽을 보낼 수 있습니다' : 'send traffic through your proxy';
    expect(body).toContain(risk);
  });
});

describe('reading position', () => {
  it('keeps your place when the tab is unmounted and shown again', async () => {
    // Switching to Proxy and back unmounts this component; losing your
    // place mid-article makes in-app docs annoying to use.
    const pages = docPages(TEST_LOCALE);
    const target = pages[pages.length - 1];

    const view = render(<DocsTab />);
    await openPage(target.title, target.title);
    expect(within(document.querySelector('.docs-body')!).getByRole('heading', { level: 2 }).textContent).toBe(target.title);

    view.unmount();
    render(<DocsTab />);

    expect(within(document.querySelector('.docs-body')!).getByRole('heading', { level: 2 }).textContent).toBe(target.title);
  });
});

describe('documentation content', () => {
  it('covers the same pages in every locale', () => {
    const ids = LOCALES.map((locale) => docPages(locale).map((p) => p.id));
    for (const list of ids) expect(list).toEqual(ids[0]);
  });

  it('has no empty sections', () => {
    for (const locale of LOCALES) {
      for (const page of docPages(locale)) {
        expect(page.summary.trim()).not.toBe('');
        expect(page.sections.length).toBeGreaterThan(0);
        for (const section of page.sections) {
          expect(section.heading.trim()).not.toBe('');
          expect(section.blocks.length).toBeGreaterThan(0);
          for (const block of section.blocks) expect(block.body.trim()).not.toBe('');
        }
      }
    }
  });

  it('is actually translated, not copied', () => {
    // A Korean page that still reads in English would be a silent
    // regression, since nothing else checks these strings.
    const en = docPages('en');
    const ko = docPages('ko');
    for (let i = 0; i < en.length; i += 1) {
      expect(ko[i].title).not.toBe(en[i].title);
      expect(ko[i].summary).not.toBe(en[i].summary);
    }
  });
});

describe('tab wiring', () => {
  it('opens the Firefox CA guide when requested from another tab', async () => {
    render(<App />);
    openDocsPage('guide:firefox-ca');
    expect(await screen.findByRole('heading', { level: 2, name: TEST_LOCALE === 'ko' ? 'Firefox CA 인증서' : 'Firefox CA certificate' })).toBeTruthy();
    expect(document.querySelector('.docs-body')?.textContent).toContain('http://mitm.it');
  });
  it('is reachable from the title bar', async () => {
    render(<App />);
    await userEvent.click(screen.getByRole('button', { name: t('docs.title') }));
    expect(screen.getByRole('heading', { level: 1, name: 'Features' })).toBeTruthy();
  });
});
