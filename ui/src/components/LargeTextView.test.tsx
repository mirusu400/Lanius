import { cleanup, waitFor } from '@testing-library/react';
import { EditorView } from '@codemirror/view';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { renderWithI18n } from '../test-utils';
import LargeTextView from './LargeTextView';
import { textDocumentCache } from './textDocumentCache';

// CodeMirror measures the selection when the gutter changes width.
if (!Range.prototype.getClientRects) {
  Object.defineProperties(Range.prototype, {
    getClientRects: { value: () => [], configurable: true },
    getBoundingClientRect: { value: () => new DOMRect(), configurable: true },
  });
}

beforeEach(() => {
  // The worker-less path prepares documents on a timer.
  vi.stubGlobal('Worker', undefined);
  textDocumentCache.clear();
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const HEAD = 'HTTP/1.1 200 OK\r\nContent-Type: application/javascript\r\n\r\n';
const FIRST = `${HEAD}${'var first = 1;\r\n'.repeat(5000)}`;
const MORE = 'var more = "한글";\r\n'.repeat(100);

async function editorOf(container: HTMLElement): Promise<EditorView> {
  await waitFor(() => expect(container.querySelector('.large-text-view')?.getAttribute('aria-busy')).toBe('false'));
  return EditorView.findFromDOM(container.querySelector<HTMLElement>('.cm-editor')!)!;
}

it('appends a chunk and toggles the gutter on the same editor without rebuilding it', async () => {
  const props = { className: 'raw-view', language: 'javascript' as const, bodyStart: HEAD.length };
  const { container, rerender } = renderWithI18n(<LargeTextView text={FIRST} {...props} showLineNumbers />);
  const view = await editorOf(container);
  view.dispatch({ selection: { anchor: 10, head: 22 } });
  expect(container.querySelector('.cm-lineNumbers')).toBeTruthy();

  rerender(<LargeTextView text={FIRST + MORE} {...props} showLineNumbers={false} />);

  expect(await editorOf(container)).toBe(view);
  expect(container.querySelector('.cm-lineNumbers')).toBeNull();
  expect(view.state.sliceDoc()).toBe(FIRST + MORE);
  expect(view.state.selection.main).toMatchObject({ from: 10, to: 22 });
});

it('rebuilds the editor when the text is replaced rather than extended', async () => {
  const { container, rerender } = renderWithI18n(<LargeTextView text={FIRST} className="raw-view" />);
  const view = await editorOf(container);

  const replaced = FIRST.replace('first', 'other');
  rerender(<LargeTextView text={replaced} className="raw-view" />);

  await waitFor(() => expect(EditorView.findFromDOM(container.querySelector<HTMLElement>('.cm-editor')!)).not.toBe(view));
  expect((await editorOf(container)).state.sliceDoc()).toBe(replaced);
});
