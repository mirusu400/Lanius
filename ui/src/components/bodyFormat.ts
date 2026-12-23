/** Reformatting a body so it can be read and edited.
 *
 * A captured JSON body arrives as one long line, which is unreadable and
 * worse to edit. Laying it out is nearly always what you want, so it is
 * the default, with the exact bytes one click away.
 *
 * The rule throughout: only reformat what is definitely JSON. A body
 * that is not JSON, or is JSON with a mistake in it, is passed through
 * untouched. Half-formatting a body would corrupt the very thing the
 * user is trying to look at.
 */

/** How a body is being shown.
 *
 * Views, not edits. The raw text is what a request is; pretty and hex
 * are ways of reading it. Inserting indentation into the thing that goes
 * on the wire makes it a different request.
 */
export type BodyView = 'pretty' | 'raw' | 'hex';

export const DEFAULT_CODE_DISPLAY = { showLineEndings: false, wrap: true, showLineNumbers: true };
export type CodeDisplay = typeof DEFAULT_CODE_DISPLAY;

/** Hex costs four characters a byte, so a body that is merely large as
 *  text is unmanageable as a dump. */
export const HEX_LIMIT = 64 * 1024;

/** Two spaces: deep JSON runs out of width quickly at four. */
const INDENT = 2;

/** Is this worth offering to reformat?
 *
 * Judged by parsing it, not by the content type: plenty of APIs send
 * JSON as text/plain, and plenty of things labelled JSON are not.
 */
export function isFormattable(body: string): boolean {
  // A bare number or string is valid JSON but has nothing to lay out,
  // and reformatting it would only strip whitespace for no gain.
  return parsedJson(body) !== undefined;
}

/** The parsed JSON value of a formattable body, or undefined.
 *
 * Bodies can be large, so callers that need both the answer and the
 * value parse once here instead of asking isFormattable first.
 */
function parsedJson(body: string): { value: unknown } | undefined {
  const trimmed = body.trim();
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return undefined;
  try {
    return { value: JSON.parse(trimmed) };
  } catch {
    return undefined;
  }
}

/** The body laid out over several lines, if it can be. */
export function prettify(body: string): string {
  const parsed = parsedJson(body);
  return parsed ? JSON.stringify(parsed.value, null, INDENT) : body;
}

/** The body on one line, the way it went over the wire. */
export function minify(body: string): string {
  const parsed = parsedJson(body);
  return parsed ? JSON.stringify(parsed.value) : body;
}

/** The body as the chosen view shows it. */
export function formatBody(body: string, view: BodyView): string {
  if (view === 'pretty') return prettify(body);
  if (view === 'hex') return hexPreview(body).text;
  return body;
}

/**
 * Has laying this body out actually changed anything?
 *
 * Used to decide whether the choice is worth offering: a body that is
 * already laid out, or cannot be, should not grow a control that does
 * nothing.
 */
export function canReformat(body: string): boolean {
  // prettify() returns the body itself when it cannot be laid out.
  return prettify(body) !== body;
}

/** Split raw HTTP text into its head and its body.
 *
 * The blank line is the separator HTTP defines. Returning the exact
 * separator that was found, rather than assuming one, keeps a request
 * written with bare newlines from being silently rewritten to CRLF.
 */
export function splitMessage(text: string): {
  head: string;
  separator: string;
  body: string;
} {
  const match = text.match(/\r?\n\r?\n/);
  if (!match || match.index === undefined) {
    return { head: text, separator: '', body: '' };
  }
  return {
    head: text.slice(0, match.index),
    separator: match[0],
    body: text.slice(match.index + match[0].length),
  };
}

/** Reformat only the body of a raw HTTP message, leaving the head alone.
 *
 * Rewriting the whole message would reorder or reindent headers, which
 * are not JSON and are often the thing being tested.
 */
export function formatMessageBody(text: string, view: BodyView): string {
  const { head, separator, body } = splitMessage(text);
  if (!separator) return text;
  return `${head}${separator}${formatBody(body, view)}`;
}

/** Whether a raw HTTP message has a body worth reformatting. */
export function messageCanReformat(text: string): boolean {
  return canReformat(splitMessage(text).body);
}

/** Classic hex dump: offset, bytes, printable ASCII. */
export function toHex(text: string, width = 16): string {
  return toHexBytes(new TextEncoder().encode(text), width);
}

/** Classic hex dump for bytes that came from the capture store. */
export function toHexBytes(bytes: Uint8Array, width = 16): string {
  const lines: string[] = [];
  for (let offset = 0; offset < bytes.length; offset += width) {
    const chunk = bytes.slice(offset, offset + width);
    const hex = [...chunk]
      .map((b) => b.toString(16).padStart(2, '0'))
      .join(' ')
      .padEnd(width * 3 - 1, ' ');
    const ascii = [...chunk]
      .map((b) => (b >= 0x20 && b < 0x7f ? String.fromCharCode(b) : '.'))
      .join('');
    lines.push(`${offset.toString(16).padStart(8, '0')}  ${hex}  |${ascii}|`);
  }
  return lines.join('\n');
}

/** A hex dump of at most HEX_LIMIT bytes, and whether it was cut. */
export function hexPreview(text: string): { text: string; truncated: number } {
  const bytes = new TextEncoder().encode(text);
  return hexPreviewBytes(bytes);
}

/** A bounded dump without decoding and re-encoding the captured bytes. */
export function hexPreviewBytes(
  bytes: Uint8Array,
  totalBytes = bytes.length,
): { text: string; truncated: number } {
  const shown = bytes.length > HEX_LIMIT ? bytes.slice(0, HEX_LIMIT) : bytes;
  return {
    text: toHexBytes(shown),
    truncated: Math.max(0, totalBytes - shown.length),
  };
}
