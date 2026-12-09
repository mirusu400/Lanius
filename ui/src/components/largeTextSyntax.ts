import { HighlightStyle, Language, syntaxHighlighting, type LanguageSupport } from '@codemirror/language';
import { css } from '@codemirror/lang-css';
import { html } from '@codemirror/lang-html';
import { javascript } from '@codemirror/lang-javascript';
import { json } from '@codemirror/lang-json';
import type { Extension, Range } from '@codemirror/state';
import { Decoration, EditorView } from '@codemirror/view';
import { NodeType, Parser, Tree, TreeFragment, type Input, type PartialParse } from '@lezer/common';
import { tags } from '@lezer/highlight';

import type { SyntaxLanguage } from './syntaxLanguage';

/** Large bodies are coloured by CodeMirror's incremental parsers, which only
 * parse what is near the viewport. Token classes reuse the highlight.js names
 * so both renderers share one theme in App.css. */
const hljsClasses = HighlightStyle.define([
  { tag: [tags.keyword, tags.bool, tags.null, tags.atom, tags.self, tags.modifier], class: 'hljs-keyword' },
  { tag: [tags.tagName, tags.className, tags.typeName, tags.function(tags.variableName),
    tags.function(tags.definition(tags.variableName)), tags.function(tags.propertyName),
    tags.standard(tags.variableName)], class: 'hljs-title' },
  { tag: [tags.attributeName, tags.propertyName, tags.definition(tags.propertyName), tags.labelName], class: 'hljs-attr' },
  { tag: [tags.string, tags.special(tags.string), tags.regexp, tags.attributeValue, tags.escape], class: 'hljs-string' },
  { tag: [tags.number, tags.integer, tags.float, tags.unit, tags.color], class: 'hljs-number' },
  { tag: [tags.comment, tags.lineComment, tags.blockComment, tags.docComment], class: 'hljs-comment' },
  { tag: [tags.meta, tags.processingInstruction, tags.documentMeta], class: 'hljs-meta' },
]);

function support(language: SyntaxLanguage): LanguageSupport {
  // HTML's grammar tolerates XML and also colours embedded script/style.
  return language === 'css' ? css() : language === 'javascript' ? javascript() : language === 'json' ? json() : html();
}

/** Parses only the body of a raw message; the head stays plain text.
 *
 * A ranged Lezer parse returns a tree relative to where its range starts,
 * so the result is mounted back at the body's offset, and fragments of an
 * earlier parse are handed back in the inner tree's coordinates. That lets
 * appending a chunk reuse what was already parsed. */
class BodyParser extends Parser {
  private readonly inner: Parser;
  private readonly bodyStart: number;
  constructor(inner: Parser, bodyStart: number) { super(); this.inner = inner; this.bodyStart = bodyStart; }

  createParse(input: Input, fragments: readonly TreeFragment[], ranges: readonly { from: number; to: number }[]): PartialParse {
    const start = Math.min(Math.max(ranges[0]?.from ?? 0, this.bodyStart), input.length);
    const end = Math.max(start, ranges[ranges.length - 1]?.to ?? input.length);
    const inner = fragments.flatMap((fragment) => {
      const tree = fragment.tree.children[0];
      const from = Math.max(fragment.from, start);
      return tree instanceof Tree && fragment.tree.positions[0] === start && fragment.to > from
        ? [new TreeFragment(from, fragment.to, tree, fragment.offset - start, fragment.openStart, fragment.openEnd)]
        : [];
    });
    const parse = this.inner.startParse(input, inner, [{ from: start, to: end }]);
    return {
      get parsedPos() { return parse.parsedPos; },
      get stoppedAt() { return parse.stoppedAt; },
      stopAt: (pos) => parse.stopAt(pos),
      advance: () => {
        const tree = parse.advance();
        return tree && new Tree(NodeType.none, [tree], [start], start + tree.length);
      },
    };
  }
}

function headDecorations(head: string): Extension {
  const ranges: Range<Decoration>[] = [];
  let position = 0;
  for (const [index, line] of head.split('\n').entries()) {
    const text = line.replace(/\r$/, '');
    const mark = (from: number, to: number, className: string) => {
      if (to > from) ranges.push(Decoration.mark({ class: className }).range(position + from, position + to));
    };
    const request = index === 0 && text.match(/^([A-Z]+)(\s+)(\S+)(\s+)(HTTP\/\S+)$/);
    const response = index === 0 && text.match(/^(HTTP(?:\/\S+)?)(\s+)(\d{3})/);
    const header = text.match(/^([^:]+):/);
    if (request) {
      const target = request[1].length + request[2].length;
      const version = target + request[3].length + request[4].length;
      mark(0, request[1].length, 'hljs-keyword');
      mark(target, target + request[3].length, 'hljs-link');
      mark(version, version + request[5].length, 'hljs-meta');
    } else if (response) {
      const status = response[1].length + response[2].length;
      mark(0, response[1].length, 'hljs-meta');
      mark(status, status + 3, 'hljs-number');
    } else if (header) {
      mark(0, header[1].length, 'hljs-attr');
    }
    position += line.length + 1;
  }
  return EditorView.decorations.of(Decoration.set(ranges));
}

/** Syntax colours for a large read-only document.
 *
 * `head` is the HTTP head before the body of a raw message ('' for a bare
 * body), coloured line by line. It does not depend on the body, so the same
 * extension keeps working while chunks are appended.
 */
export function largeTextSyntax(head: string, language: SyntaxLanguage | null): Extension {
  const extensions: Extension[] = [];
  const bodyStart = head.length;
  if (bodyStart > 0) extensions.push(headDecorations(head));
  if (language) {
    const base = support(language).language;
    extensions.push(bodyStart > 0
      ? new Language(base.data, new BodyParser(base.parser, bodyStart), [], base.name)
      : base);
  }
  if (extensions.length) extensions.push(syntaxHighlighting(hljsClasses));
  return extensions;
}
