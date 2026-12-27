/** A Replay request from a cURL command, such as a browser's "Copy as cURL".
 *
 * The command is only read, never run: no variable, substitution or file in
 * it is looked at. An option that would change the request in a way Replay
 * cannot reproduce is reported instead of dropped, since a request that is
 * quietly different from the command is worse than none.
 */

import type { HttpMode } from './api/types';
import type { SharedRequest } from './requestShare';

export type CurlImport = { request: SharedRequest } | { unsupported: string };

const MAX_COMMAND_LENGTH = 32 * 1024 * 1024;
const CRLF = '\r\n';

/** Something in the command that has no equivalent here. */
class Unsupported extends Error {}

const SHORT_WITH_VALUE = 'AbcCdDeEFHKmoPQrtTuUwxXyYz';
/** Short names of the long options handled below. */
const LONG: Record<string, string> = {
  'user-agent': 'A', cookie: 'b', data: 'd', 'data-ascii': 'd', referer: 'e', form: 'F',
  get: 'G', header: 'H', head: 'I', config: 'K', range: 'r', 'upload-file': 'T', user: 'u',
  request: 'X', 'http1.0': '0',
};
const LONG_WITH_VALUE = new Set([
  'data-raw', 'data-binary', 'data-urlencode', 'json', 'form-string', 'url', 'url-query',
  'oauth2-bearer', 'aws-sigv4', 'request-target', 'variable',
  // These change how curl connects or reports, not the request itself.
  'cacert', 'capath', 'cert', 'cert-type', 'ciphers', 'connect-timeout', 'connect-to',
  'continue-at', 'cookie-jar', 'crlfile', 'curves', 'dns-servers', 'doh-url', 'dump-header',
  'engine', 'expect100-timeout', 'interface', 'keepalive-time', 'key', 'key-type', 'limit-rate',
  'local-port', 'max-filesize', 'max-redirs', 'max-time', 'netrc-file', 'noproxy', 'output',
  'output-dir', 'pass', 'pinnedpubkey', 'preproxy', 'proto', 'proto-default', 'proto-redir',
  'proxy', 'proxy-cacert', 'proxy-header', 'proxy-user', 'resolve', 'retry', 'retry-delay',
  'retry-max-time', 'socks4', 'socks4a', 'socks5', 'socks5-hostname', 'speed-limit',
  'speed-time', 'stderr', 'time-cond', 'tls-max', 'tls13-ciphers', 'trace', 'trace-ascii',
  'unix-socket', 'write-out',
]);
const REFUSED = new Set([
  'aws-sigv4', 'digest', 'ntlm', 'negotiate', 'anyauth', 'netrc', 'netrc-file', 'variable', 'next',
  'request-target', 'continue-at', 'time-cond',
]);

const ANSI_ESCAPES: Record<string, string> = {
  n: '\n', r: '\r', t: '\t', a: '\x07', b: '\b', e: '\x1b', E: '\x1b', f: '\f', v: '\v',
};

/** The inside of bash's $'...', which browsers use for unusual characters. */
function readAnsiQuote(input: string, start: number): [string, number] {
  let out = '';
  let bytes: number[] = [];
  const flush = () => {
    if (!bytes.length) return;
    try {
      out += new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(new Uint8Array(bytes));
    } catch {
      throw new Unsupported("$'\\x..'");
    }
    bytes = [];
  };
  let index = start;
  while (index < input.length && input[index] !== "'") {
    if (input[index] !== '\\') {
      flush();
      out += input[index];
      index += 1;
      continue;
    }
    const rest = input.slice(index + 1, index + 10);
    const byte = /^(?:x([0-9a-f]{1,2})|([0-7]{1,3}))/i.exec(rest);
    const unicode = /^(?:u([0-9a-f]{1,4})|U([0-9a-f]{1,8}))/i.exec(rest);
    if (byte) {
      bytes.push(byte[1] ? parseInt(byte[1], 16) : parseInt(byte[2], 8) & 0xff);
      index += 1 + byte[0].length;
    } else if (unicode && (rest[0] === 'u' || rest[0] === 'U')) {
      flush();
      const code = parseInt(unicode[1] ?? unicode[2], 16);
      if (code > 0x10ffff) throw new Unsupported("$'\\U..'");
      // \u can hold one half of a surrogate pair; the other half follows.
      out += code > 0xffff ? String.fromCodePoint(code) : String.fromCharCode(code);
      index += 1 + unicode[0].length;
    } else {
      flush();
      const next = input[index + 1] ?? '';
      out += ANSI_ESCAPES[next] ?? (`\\'"?`.includes(next) ? next : `\\${next}`);
      index += 2;
    }
  }
  flush();
  return [out, index];
}

/** Undo cmd.exe's ^ escapes, leaving the quoting curl itself reads. */
function removeCarets(input: string): string {
  // A caret before a line break joins the lines, and the character after
  // the break is taken literally: that is how a real line break is written.
  return input.replace(/\^(?:\n([\s\S])?|([\s\S]))/g, (_match, joined?: string, escaped?: string) =>
    escaped ?? joined ?? '');
}

/** Split the first command into words, or null when a quote is not closed. */
function splitWords(input: string, windows: boolean): string[] | null {
  const words: string[] = [];
  let word: string | null = null;
  let index = 0;
  while (index < input.length) {
    const char = input[index];
    if (/\s/.test(char)) {
      if (word !== null) words.push(word);
      word = null;
      // Outside cmd.exe an unescaped line break ends the command.
      if (char === '\n' && !windows && words.length) return words;
      index += 1;
    } else if (char === '"') {
      word ??= '';
      index += 1;
      while (index < input.length && input[index] !== '"') {
        const next = input[index + 1] ?? '';
        if (input[index] === '\\' && (windows ? '"\\' : '"\\$`\n').includes(next) && next) {
          if (next !== '\n') word += next;
          index += 2;
        } else {
          word += input[index];
          index += 1;
        }
      }
      if (index >= input.length) return null;
      index += 1;
    } else if (!windows && char === "'") {
      const end = input.indexOf("'", index + 1);
      if (end === -1) return null;
      word = (word ?? '') + input.slice(index + 1, end);
      index = end + 1;
    } else if (!windows && char === '$' && input[index + 1] === "'") {
      const [text, end] = readAnsiQuote(input, index + 2);
      if (end >= input.length) return null;
      word = (word ?? '') + text;
      index = end + 1;
    } else if (!windows && char === '\\') {
      if (input[index + 1] !== '\n') word = (word ?? '') + (input[index + 1] ?? '');
      index += 2;
    } else if ('|;<>'.includes(char) || (char === '&' && /^&(?:&|\s|$)/.test(input.slice(index, index + 2)))) {
      // The rest is another command or a redirection of the output. An &
      // inside a word is far more likely a URL pasted without quotes.
      if (word !== null && !(char === '>' && /^\d$/.test(word))) words.push(word);
      return words;
    } else {
      word = (word ?? '') + char;
      index += 1;
    }
  }
  if (word !== null) words.push(word);
  return words;
}

function base64(text: string): string {
  let binary = '';
  for (const byte of new TextEncoder().encode(text)) binary += String.fromCharCode(byte);
  return btoa(binary);
}

/** Percent-encode the way curl does for --data-urlencode. */
function urlEncode(text: string): string {
  return encodeURIComponent(text).replace(/[!'()*]/g, (char) =>
    `%${char.charCodeAt(0).toString(16).toUpperCase()}`).replace(/%20/g, '+');
}

function urlEncodeData(value: string, option: string): string {
  const split = /[=@]/.exec(value);
  if (!split) return urlEncode(value);
  if (split[0] === '@') throw new Unsupported(`${option} ${value}`);
  const name = value.slice(0, split.index);
  return `${name ? `${name}=` : ''}${urlEncode(value.slice(split.index + 1))}`;
}

function formPart(value: string, literal: boolean): string {
  const equals = value.indexOf('=');
  if (equals < 0) throw new Unsupported(`-F ${value}`);
  const name = value.slice(0, equals).replace(/"/g, '%22');
  let content = value.slice(equals + 1);
  let type = '';
  if (!literal) {
    // Files, and part options other than a plain type, are not reproduced.
    if (/^[@<(]/.test(content) || content.startsWith('"')) throw new Unsupported(`-F ${value}`);
    const options = /;\s*(type|filename|headers|encoder)=/i.exec(content);
    if (options) {
      const plain = /^;\s*type=([^;"]+)$/i.exec(content.slice(options.index));
      if (!plain) throw new Unsupported(`-F ${value}`);
      type = `Content-Type: ${plain[1].trim()}${CRLF}`;
      content = content.slice(0, options.index);
    }
  }
  return `Content-Disposition: form-data; name="${name}"${CRLF}${type}${CRLF}${content}${CRLF}`;
}

function parseOptions(words: string[]): SharedRequest | null {
  const headers: [string, string][] = [];
  const cookies: string[] = [];
  const query: string[] = [];
  const form: string[] = [];
  let method = '';
  let target: string | null = null;
  let body: string | null = null;
  let asQuery = false;
  let head = false;
  let json = false;
  let compressed = false;
  let agent: string | null = null;
  let referer: string | null = null;
  let range: string | null = null;
  let user: string | null = null;
  let bearer: string | null = null;
  let httpMode: HttpMode | null = null;

  const addData = (value: string, separator = '&') => {
    body = body === null ? value : `${body}${separator}${value}`;
  };
  const addUrl = (value: string) => {
    // One tab holds one request, and guessing which URL was meant is worse.
    if (target !== null) throw new Unsupported(value);
    target = value;
  };
  const apply = (name: string, value: string, option: string) => {
    if (REFUSED.has(name)) throw new Unsupported(option);
    switch (name) {
      case 'X': method = value; break;
      case 'H': {
        if (value.startsWith('@')) throw new Unsupported(`${option} ${value}`);
        const colon = value.indexOf(':');
        if (colon > 0) headers.push([value.slice(0, colon).trim(), value.slice(colon + 1).trim()]);
        else if (value.endsWith(';')) headers.push([value.slice(0, -1).trim(), ';']);
        break;
      }
      case 'A': agent = value; break;
      case 'e': referer = value.replace(/;auto$/, ''); break;
      case 'b':
        if (!value.includes('=')) throw new Unsupported(`${option} ${value}`);
        cookies.push(value);
        break;
      case 'u': user = value; break;
      case 'oauth2-bearer': bearer = value; break;
      case 'r': range = value; break;
      case 'd': case 'data-binary':
        if (value.startsWith('@')) throw new Unsupported(`${option} ${value}`);
        addData(value);
        break;
      case 'data-raw': addData(value); break;
      case 'data-urlencode': addData(urlEncodeData(value, option)); break;
      case 'json':
        if (value.startsWith('@')) throw new Unsupported(`${option} ${value}`);
        json = true;
        addData(value, '');
        break;
      case 'F': form.push(formPart(value, false)); break;
      case 'form-string': form.push(formPart(value, true)); break;
      case 'url': addUrl(value); break;
      case 'url-query':
        query.push(value.startsWith('+') ? value.slice(1) : urlEncodeData(value, option));
        break;
      case 'G': asQuery = true; break;
      case 'I': head = true; break;
      case 'compressed': compressed = true; break;
      case '0': httpMode = 'http1.0'; break;
      case 'http1.1': httpMode = 'http1.1'; break;
      case 'http2': case 'http2-prior-knowledge': httpMode = 'http2'; break;
      case 'K': case 'T': case 'C': case 'z': case 'n': throw new Unsupported(option);
      default: // Anything else leaves the request itself as it is.
    }
  };

  for (let index = 1; index < words.length; index += 1) {
    const word = words[index];
    const next = () => {
      index += 1;
      if (index >= words.length) throw new Unsupported(word);
      return words[index];
    };
    if (word.startsWith('--') && word.length > 2) {
      const long = word.slice(2);
      const name = LONG[long] ?? long;
      const takesValue = LONG_WITH_VALUE.has(long)
        || (name.length === 1 && SHORT_WITH_VALUE.includes(name));
      apply(name, takesValue ? next() : '', word);
    } else if (word.startsWith('-') && word.length > 1 && word !== '--') {
      for (let at = 1; at < word.length; at += 1) {
        const name = word[at];
        if (SHORT_WITH_VALUE.includes(name)) {
          apply(name, word.slice(at + 1) || next(), `-${name}`);
          break;
        }
        apply(name, '', `-${name}`);
      }
    } else if (word !== '--') {
      addUrl(word);
    }
  }

  if (target === null) return null;
  const url = /^(?:([a-z][a-z0-9+.-]*):\/\/)?([^/?#]*)([^#]*)/i.exec(target)!;
  const scheme = (url[1] ?? 'http').toLowerCase();
  if (scheme !== 'http' && scheme !== 'https') throw new Unsupported(`${scheme}://`);
  const at = url[2].lastIndexOf('@');
  const host = url[2].slice(at + 1);
  if (!host || /\s/.test(host)) return null;
  if (at >= 0 && user === null) {
    try {
      user = decodeURIComponent(url[2].slice(0, at));
    } catch {
      user = url[2].slice(0, at);
    }
  }
  if (form.length && body !== null) throw new Unsupported('-F -d');
  if (asQuery && body !== null) {
    query.push(body);
    body = null;
  }
  // The path stays as written, dot segments included.
  let path = url[3].startsWith('/') ? url[3] : `/${url[3]}`;
  if (query.length) path += (path.includes('?') ? '&' : '?') + query.join('&');
  path = path.replace(/\s/g, (char) => encodeURIComponent(char));

  const given = (name: string) => headers.some(([key]) => key.toLowerCase() === name);
  const lines: [string, string][] = [];
  const add = (name: string, value: string | null) => {
    if (value !== null && value !== '' && !given(name.toLowerCase())) lines.push([name, value]);
  };
  add('Host', host);
  if (user !== null) add('Authorization', `Basic ${base64(user.includes(':') ? user : `${user}:`)}`);
  else if (bearer !== null) add('Authorization', `Bearer ${bearer}`);
  add('User-Agent', agent ?? 'curl');
  add('Accept', json ? 'application/json' : '*/*');
  if (compressed) add('Accept-Encoding', 'gzip, deflate, br, zstd');
  add('Referer', referer);
  // curl leaves -b out when the command sets the header itself.
  add('Cookie', cookies.join('; '));
  add('Range', range === null ? null : `bytes=${range}`);
  // "Name:" removes a default header and "Name;" sends one without a value.
  for (const [name, value] of headers) if (value) lines.push([name, value === ';' ? '' : value]);

  let content = body ?? '';
  if (form.length) {
    const random = crypto.getRandomValues(new Uint8Array(12));
    const boundary = `------------------------${Array.from(random, (byte) => byte.toString(16).padStart(2, '0')).join('')}`;
    content = `${form.map((part) => `--${boundary}${CRLF}${part}`).join('')}--${boundary}--${CRLF}`;
    // The boundary has to be the one in the body, whatever was copied.
    const type = lines.find(([name]) => name.toLowerCase() === 'content-type');
    if (type) type[1] = `${type[1].replace(/;\s*boundary=[^;]*/i, '')}; boundary=${boundary}`;
    else lines.push(['Content-Type', `multipart/form-data; boundary=${boundary}`]);
  } else if (body !== null) {
    add('Content-Type', json ? 'application/json' : 'application/x-www-form-urlencoded');
  }

  const verb = method || (head ? 'HEAD' : body !== null || form.length ? 'POST' : 'GET');
  if (/\s/.test(verb) || lines.some(([name, value]) => /[\r\n]/.test(name + value) || !name)) {
    // It would become extra lines of the request.
    throw new Unsupported('\\r\\n');
  }
  const version = httpMode === 'http1.0' ? 'HTTP/1.0' : 'HTTP/1.1';
  const top = [`${verb} ${path} ${version}`, ...lines.map(([name, value]) => `${name}: ${value}`)];
  return { url: `${scheme}://${host}`, text: top.join(CRLF) + CRLF + CRLF + content, httpMode };
}

/** Read a cURL command, or null when the text is not one. */
export function parseCurlCommand(input: string): CurlImport | null {
  if (input.length > MAX_COMMAND_LENGTH) return null;
  let text = input.trim().replace(/\r\n/g, '\n').replace(/^\$\s+/, '');
  if (!/^(?:\S*[\\/])?curl(?:\.exe)?\s/i.test(text)) return null;
  // cmd.exe has its own escapes; only its commands put ^ before a quote or
  // at the end of a line.
  const windows = /\^"|\s\^\n/.test(text) && !/^\S+\s+'/.test(text);
  if (windows) text = removeCarets(text);
  try {
    const words = splitWords(text, windows);
    const request = words && parseOptions(words);
    return request ? { request } : null;
  } catch (error) {
    if (error instanceof Unsupported) return { unsupported: error.message.slice(0, 80) };
    throw error;
  }
}
