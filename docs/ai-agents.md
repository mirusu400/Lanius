# AI Agents

Lanius speaks [MCP](https://modelcontextprotocol.io/), so a coding agent can
browse your captured traffic, manage scope, hold and edit intercepted requests,
and replay them.

```jsonc
{
  "mcpServers": {
    "lanius": {
      "command": "/path/to/Lanius/engine/.venv/bin/python",
      "args": ["-m", "app.mcp"],
      "cwd": "/path/to/Lanius/engine"
    }
  }
}
```

While the app is running you can also connect over HTTP, which additionally
exposes the interception and replay tools. **Settings > AI agents** shows the
endpoint, lists every tool with whether it only reads or actually acts, and
has a configuration you can copy straight into your client.

Enabled plugins can add tools to this HTTP endpoint through SDK 1.3. Settings
shows the owning plugin and its declared read/write behavior. See
[Plugin MCP Tools](plugin-mcp.md) for the bundled MCP Notes sample and authoring
instructions. The standalone stdio process does not load plugins.

## Choosing MCP or SQLite

When an agent connects, Lanius tells it the database path for that MCP server
and the core `flows` columns. Use `list_flows` and `get_flow` for ordinary
capture lookup, and MCP tools for Replay, Intercept, scope changes and
bookmarks. For large aggregations or time ranges that those tools cannot
express, an agent running on the same machine can query the project SQLite
file directly. Open it read-only, for example:

```bash
sqlite3 -readonly -header -column '/path/to/project.sqlite' \
  'SELECT host, COUNT(*) AS flows FROM flows GROUP BY host ORDER BY flows DESC LIMIT 20'
```

Direct SQL returns raw headers and bodies, without MCP's header redaction.
It also remains possible for a filesystem-capable agent when MCP connections
are disabled. Do not edit the live database directly; use Lanius or its MCP
tools for changes. The in-memory test database has no file to query.

## Secrets and safety

Built-in flow tools redact sensitive headers unless the agent explicitly asks
to reveal them. Plugin tool results are author-provided JSON and do not inherit
that masking; only enable trusted plugins. Lockdown Mode and safe mode suspend
plugin tools while built-in tools retain their existing traffic policies.

An agent with these tools can send traffic through your proxy, change your
scope and release held requests. Untick **Allow agents to connect** and
connections are refused. The endpoint listens on this machine only, even when
the proxy itself is bound to the network.

## Authentication

The HTTP endpoint needs no credentials by default, so a local agent connects
without setup. Anything that can reach this machine's loopback can then use
it, including other OS users and local web pages on an allowed origin. Tick
**Require a bearer token** in **Settings > AI agents** to close that: Lanius
creates a token, and every MCP request must send
`Authorization: Bearer <token>` or receive 401. The copied client commands and
configuration include the token; Codex reads it from the `LANIUS_MCP_TOKEN`
environment variable. **Regenerate** replaces the token and the old one stops
working at once.

Connect MCP clients directly to the API port. The Lanius proxy blocks traffic
to its own management listener, including from clients on a LAN listener.
When using an upstream proxy, a CONNECT tunnel to another system on the
same port number must use a non-local IP address. The upstream proxy resolves
hostnames itself, so Lanius cannot verify the destination of a named tunnel
on that port.

The token is a project setting kept on this machine. Project exports leave it
out, and importing a project keeps the current one.

## Remote access

The API listener stays on loopback. To let an agent on another machine use
MCP, open **Remote access** in **Settings > AI agents** and pick a bind
address, the same way as for a proxy listener. Lanius then serves MCP alone
on that address: no `/api` route exists there, the bearer token is always
required (turning remote access on creates one, and it cannot be switched
off while the listener is open), and requests carrying an `Origin` header
are refused so a browser page cannot drive it. The Lanius proxy blocks
traffic to this listener as it does for the management listener.

The listener speaks plain HTTP, so the token is only as private as the
network it crosses. Prefer a VPN address such as Tailscale over all
interfaces. When Tailscale is connected, its address is marked as recommended
and selected for you; nothing opens until you turn remote access on. The chosen address is a local setting like the token: exports
leave it out, and it is reopened when the project starts. Lockdown Mode keeps
the listener closed and refuses to open it; the saved address returns when the
mode is turned off.

Both can also be decided before a project opens. **Advanced** on the startup
screen has **Require a bearer token for MCP**, which creates a token for a
project that has none, and an **MCP bind address** and port that open the
remote listener for the session. Like the startup proxy listener, these are
stored in the desktop settings rather than in the project, so they apply to
whichever project is opened next and leave the project's own remote setting
untouched. Turning remote access off in Settings ends the session override.

## Port

The API and MCP share a local port (default `12954`). Change it in
**Settings > AI agents**; Lanius restarts the active project's engine on the
new port. The project picker also lets you change it before opening a project
if the current port is busy. A launch-time override is also available:

```bash
LANIUS_API_PORT=8091 open -a Lanius
```

## HTTP version control

`send_request` and `replay_flow` accept an optional `http_mode`:
`"auto"`, `"http1.0"`, `"http1.1"`, or `"http2"`. Omit it (or send null) to
inherit the project default. Forced HTTP/2 requires HTTPS and successful h2
negotiation; it never falls back to HTTP/1.1. h2c is unsupported.

For example, call `send_request` with
`{"url":"https://example.test/","http_mode":"http1.1"}`.
Results include `http_mode`, `upstream_http_version` and
`response_http_version`; `http_version` describes the request object, which can
differ from the protocol used toward the server. A null upstream version means
it was not recorded, including captures made before this feature.

`get_http_mode` reads the project default. `set_http_mode` takes
`{"mode":"http2"}` (or another supported mode), saves it in the project and
restarts proxy connections, stopping active Replay/Fuzzer sends. Setting it to
`"auto"` restores automatic selection. These changes are available through
the running app's HTTP MCP endpoint; standalone MCP cannot change the engine.
