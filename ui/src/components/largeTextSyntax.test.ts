import { forceParsing } from '@codemirror/language';
import { EditorState } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { afterEach, expect, it } from 'vitest';

import { largeTextSyntax } from './largeTextSyntax';

let view: EditorView | null = null;
afterEach(() => { view?.destroy(); view = null; });

function classesOf(doc: string, language: Parameters<typeof largeTextSyntax>[1], bodyStart = 0) {
  view = new EditorView({ parent: document.body, state: EditorState.create({ doc, extensions: [
    // As LargeTextView: CR stays in the document, so offsets match the text.
    EditorState.lineSeparator.of('\n'), largeTextSyntax(doc.slice(0, bodyStart), language),
  ] }) });
  forceParsing(view, doc.length, 5000);
  return (className: string) => [...view!.contentDOM.querySelectorAll(`.${className}`)].map((node) => node.textContent);
}

it('colours a large JavaScript body with the shared highlight classes', () => {
  const tokens = classesOf("function load() { return 'x'; } // done", 'javascript');
  expect(tokens('hljs-keyword')).toEqual(expect.arrayContaining(['function', 'return']));
  expect(tokens('hljs-string')).toContain("'x'");
  expect(tokens('hljs-comment')).toContain('// done');
});

it('colours a raw message head by line and parses only its body', () => {
  const head = 'HTTP/1.1 200 OK\r\nContent-Type: application/javascript\r\n\r\n';
  const tokens = classesOf(`${head}var a = "if";`, 'javascript', head.length);
  expect(tokens('hljs-meta')).toEqual(['HTTP/1.1']);
  expect(tokens('hljs-number')).toEqual(['200']);
  expect(tokens('hljs-attr')).toEqual(['Content-Type']);
  expect(tokens('hljs-keyword')).toEqual(['var']);
  expect(tokens('hljs-string')).toEqual(['"if"']);
});

it('colours JSON keys and values like the small viewer', () => {
  const tokens = classesOf('{"name": "lanius", "count": 2, "ok": true}', 'json');
  expect(tokens('hljs-attr')).toEqual(['"name"', '"count"', '"ok"']);
  expect(tokens('hljs-string')).toEqual(['"lanius"']);
  expect(tokens('hljs-number')).toEqual(['2']);
  expect(tokens('hljs-keyword')).toEqual(['true']);
});
