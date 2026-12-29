import { describe, expect, it } from 'vitest';

import { parseCurlCommand } from './curlImport';

function parsed(command: string) {
  const result = parseCurlCommand(command);
  if (!result || !('request' in result)) throw new Error(`not imported: ${JSON.stringify(result)}`);
  const [head, ...rest] = result.request.text.split('\r\n\r\n');
  const [line, ...headers] = head.split('\r\n');
  return { ...result.request, line, headers, body: rest.join('\r\n\r\n') };
}

describe('parseCurlCommand', () => {
  it('reads what a browser copies for bash', () => {
    const request = parsed(`curl 'https://app.test:8443/api/v1?x=%7B' \\
  -H 'accept: application/json' \\
  -H 'user-agent: Mozilla/5.0' \\
  -b 'sid=1; theme=dark' \\
  --data-raw $'{"name":"it\\'s\\u0021 \\ud55c","path":"C:\\\\\\\\x"}' \\
  --compressed`);
    expect(request.url).toBe('https://app.test:8443');
    expect(request.line).toBe('POST /api/v1?x=%7B HTTP/1.1');
    expect(request.headers).toEqual([
      'Host: app.test:8443',
      'Accept-Encoding: gzip, deflate, br, zstd',
      'Cookie: sid=1; theme=dark',
      'accept: application/json',
      'user-agent: Mozilla/5.0',
      'Content-Type: application/x-www-form-urlencoded',
    ]);
    expect(request.body).toBe(`{"name":"it's! 한","path":"C:\\\\x"}`);
  });

  it('reads what a browser copies for cmd', () => {
    const request = parsed([
      'curl ^"https://app.test/a?b=1^&c=%^41^" ^',
      '  -H ^"content-type: application/json^" ^',
      '  --data-raw ^"^{^\\^"a^\\^":^\\^"it\'s ^%^PATH^% ^^ ^',
      '',
      'end^\\^"^}^"',
    ].join('\r\n'));
    expect(request.line).toBe('POST /a?b=1&c=%41 HTTP/1.1');
    expect(request.headers).toContain('content-type: application/json');
    expect(request.body).toBe('{"a":"it\'s %PATH% ^ \nend"}');
  });

  it.each([
    ['curl app.test', 'GET / HTTP/1.1', ''],
    ['$ curl.exe -sSLk -XPUT http://app.test/a#top -o out', 'PUT /a HTTP/1.1', ''],
    ['curl -I http://app.test/../a', 'HEAD /../a HTTP/1.1', ''],
    ['curl http://app.test/?a=1&b=2 -d x=1 -d y=2 | jq .', 'POST /?a=1&b=2 HTTP/1.1', 'x=1&y=2'],
    ["curl -G http://app.test/?a=1 --data-urlencode 'q=a b&c'", 'GET /?a=1&q=a+b%26c HTTP/1.1', ''],
    ['curl -0 "http://app.test/a b"', 'GET /a%20b HTTP/1.0', ''],
  ])('reads %s', (command, line, body) => {
    const request = parsed(command);
    expect(request.url).toBe('http://app.test');
    expect(request.line).toBe(line);
    expect(request.body).toBe(body);
  });

  it('follows curl for headers that are removed, empty or set twice', () => {
    expect(parsed("curl http://a.test -H 'User-Agent:' -H 'Accept:' -H 'X-Empty;' -H 'Cookie: a=1' -b b=2").headers)
      .toEqual(['Host: a.test', 'X-Empty: ', 'Cookie: a=1']);
    expect(parsed('curl http://bob:s%40c@a.test').headers).toContain(`Authorization: Basic ${btoa('bob:s@c')}`);
    expect(parsed("curl http://a.test --json '{}'").headers)
      .toEqual(expect.arrayContaining(['Accept: application/json', 'Content-Type: application/json']));
  });

  it('builds a multipart body whose boundary matches the header', () => {
    const request = parsed(
      "curl http://a.test -H 'Content-Type: multipart/form-data; boundary=old' -F 'a=1;type=text/plain' --form-string 'b=@x'",
    );
    const boundary = /boundary=(\S+)/.exec(request.headers.join('\n'))![1];
    expect(boundary).not.toBe('old');
    expect(request.body).toBe([
      `--${boundary}`, 'Content-Disposition: form-data; name="a"', 'Content-Type: text/plain', '', '1',
      `--${boundary}`, 'Content-Disposition: form-data; name="b"', '', '@x', `--${boundary}--`, '',
    ].join('\r\n'));
  });

  it.each([
    ['curl http://a.test -d @secret.txt', '-d @secret.txt'],
    ['curl http://a.test -F f=@photo.png', '-F f=@photo.png'],
    ['curl http://a.test -b cookies.txt', '-b cookies.txt'],
    ['curl http://a.test -T file', '-T'],
    ['curl http://a.test --digest -u a:b', '--digest'],
    ['curl http://a.test http://b.test', 'http://b.test'],
    ['curl ftp://a.test/x', 'ftp://'],
    ["curl http://a.test -H $'X: 1\\r\\nY: 2'", '\\r\\n'],
    ["curl http://a.test --data-raw $'\\xff'", "$'\\x..'"],
  ])('names what it cannot reproduce in %s', (command, unsupported) => {
    expect(parseCurlCommand(command)).toEqual({ unsupported });
  });

  it.each(['', 'curl', 'curling http://a.test', 'GET / HTTP/1.1', 'curl -s', "curl 'http://a.test"])(
    'does not take %j for a command', (text) => {
      expect(parseCurlCommand(text)).toBeNull();
    },
  );
});
