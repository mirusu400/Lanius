"""MCP server exposing Lanius to coding agents (M8).

Tools are thin wrappers over the same store/addons the GUI uses. Secrets are
redacted by default and only revealed on an explicit opt-in (codex.md §10).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Sequence

from ..addons.intercept import InterceptError
from ..addons.replay import ReplayError, build_flow
from ..http_protocol import HttpMode
from ..addons.scope import ScopeError
from ..db.store import ANNOTATION_COLORS, FlowRecord, FlowStore

from ..codegen import SECRET_HEADERS, is_secret_header, rebuild_url

logger = logging.getLogger(__name__)

# One list of what counts as a secret, shared with the code generators,
# so a header added in one place is not still leaking in the other.
SENSITIVE_HEADERS = SECRET_HEADERS
REDACTED = "<redacted>"
MAX_BODY_CHARS = 20_000


def redact_headers(
    headers: Sequence[tuple[str, str]] | None, *, reveal: bool = False
) -> list[list[str]]:
    if not headers:
        return []
    if reveal:
        return [[k, v] for k, v in headers]
    return [
        [k, REDACTED if is_secret_header(k) else v] for k, v in headers
    ]


def truncate(text: str | None, limit: int = MAX_BODY_CHARS) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n… [truncated, {len(text)} chars total]"


def _body_preview(body: bytes | None, total_bytes: int | None = None) -> str:
    """Decode only enough bytes to satisfy the MCP text budget."""
    raw = body or b""
    # Four bytes per Unicode scalar covers UTF-8 without decoding an
    # arbitrarily large captured body first.
    sample = raw[: MAX_BODY_CHARS * 4]
    text = sample.decode("utf-8", errors="replace")
    text_truncated = len(text) > MAX_BODY_CHARS
    if text_truncated:
        text = text[:MAX_BODY_CHARS]
    total = max(len(raw), total_bytes or 0)
    if text_truncated or len(sample) < total:
        return f"{text}\n… [truncated, {total} captured bytes total]"
    return truncate(text)


def flow_summary(record: FlowRecord | dict[str, Any]) -> dict[str, Any]:
    get = record.get if isinstance(record, dict) else lambda key: getattr(record, key, None)
    return {
        "id": get("id"),
        "request_number": get("request_number"),
        "type": get("type"),
        "method": get("method"),
        "url": rebuild_url(
            scheme=get("scheme"), host=get("host"), port=get("port"),
            path=get("path"), query=get("query"),
        ),
        "status": get("status_code"),
        "size": get("response_size"),
        "duration_ms": get("duration_ms"),
        "source": get("source"),
        "error": get("error"),
        "bookmarked": bool(get("bookmarked")),
        "annotation_color": get("annotation_color"),
    }


def flow_detail(
    record: FlowRecord, *, reveal: bool = False,
    annotation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        **flow_summary(record),
        **(annotation or {}),
        "host": record.host,
        "port": record.port,
        "scheme": record.scheme,
        "path": record.path,
        "query": record.query,
        "http_version": record.http_version,
        "http_mode": record.http_mode,
        "upstream_http_version": record.upstream_http_version,
        "response_http_version": record.response_http_version,
        "request_headers": redact_headers(record.request_headers, reveal=reveal),
        "request_body": _body_preview(record.request_body, record.request_size),
        "response_headers": redact_headers(record.response_headers, reveal=reveal),
        "response_body": _body_preview(record.response_body, record.response_size),
        "redacted": not reveal,
    }


def storage_instructions(store: FlowStore) -> str:
    """Tell a local agent when a direct read-only query is useful."""
    if store.path == ":memory:":
        return "This server uses an in-memory database; direct SQLite access is unavailable."
    return (
        f"This server's capture SQLite database is at {Path(store.path).resolve()}. "
        "For ordinary flow lookup use list_flows/get_flow, and use MCP tools for "
        "Lanius actions. If you have access to the same filesystem and need "
        "bulk aggregation or time-range analysis, query SQLite read-only "
        "(sqlite3 -readonly). The flows table has id, request_number "
        "(NULL for older captures; use COALESCE(request_number, rowid)), "
        "started_at (Unix seconds), scheme, host, port, method, path, query, "
        "status_code, response_size, and duration_ms. A shared response has "
        "flows.response_body_id pointing to flow_response_bodies.id, where body stores the original bytes. "
        "The egress_ip_observations table records public IP "
        "address periods with family, ip, first_seen_at and last_seen_at "
        "(Unix seconds), check_count and observer_url. Query only needed "
        "columns and never modify the DB. "
        "Direct SQL exposes raw headers and bodies and bypasses MCP redaction."
    )


def build_server(store: FlowStore, engine: Any = None, name: str = "lanius") -> Any:
    """Create the MCP server. ``engine`` is optional for read-only use."""
    from .plugins import PluginMCPServer

    server = PluginMCPServer(
        engine=engine,
        name=name,
        instructions=(
            "Lanius web security proxy. Inspect captured HTTP traffic, manage "
            "scope, hold and edit intercepted requests, and replay requests. "
            "Bookmark a captured PoC with bookmark_flow using the flow ID "
            "returned by send_request or replay_flow. "
            "Built-in flow tools redact sensitive headers unless reveal_secrets=true. "
            "Plugin tools return author-provided JSON without automatic secret redaction. "
            + storage_instructions(store)
        ),
    )

    @server.tool(description=(
        "List captured flows, newest first. exclude_sources hides flows "
        "sent by 'replay' or 'fuzzer'."
    ))
    async def list_flows(
        limit: int = 50,
        offset: int = 0,
        anchor: int | None = None,
        cursor: str | None = None,
        host: str | None = None,
        method: str | None = None,
        status_code: int | None = None,
        search: str | None = None,
        bookmarked_only: bool = False,
        annotation_color: str | None = None,
        exclude_sources: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            page = await asyncio.to_thread(
                store.page_summaries,
                limit=max(1, min(limit, 500)),
                offset=max(0, offset),
                anchor=max(0, anchor) if anchor is not None else None,
                cursor=cursor,
                host=host,
                method=method,
                status_code=status_code,
                search=search,
                exclude_sources=exclude_sources,
                bookmarked_only=bookmarked_only,
                annotation_color=annotation_color,
            )
        except ValueError as exc:
            return {"error": str(exc)}
        return {"count": len(page["items"]), "has_more": page["has_more"],
                "anchor": page["anchor"],
                "next_cursor": page["next_cursor"],
                "flows": [flow_summary(item) for item in page["items"]]}

    @server.tool(
        description=(
            "List observed public egress IP address periods, newest first. "
            "Optionally filter to IPv4 or IPv6."
        )
    )
    async def list_egress_ip_history(
        family: int | None = None, limit: int = 100
    ) -> dict[str, Any]:
        try:
            history = await asyncio.to_thread(
                store.list_egress_ip_observations,
                family=family,
                limit=max(1, min(limit, 1000)),
            )
        except ValueError as exc:
            return {"error": str(exc)}
        return {"count": len(history), "history": history}

    @server.tool(
        description=(
            "Get one flow with headers and bodies. Sensitive headers are "
            "redacted unless reveal_secrets is true."
        )
    )
    async def get_flow(flow_id: str, reveal_secrets: bool = False) -> dict[str, Any]:
        preview = await asyncio.to_thread(
            store.get_preview, flow_id, body_limit=MAX_BODY_CHARS * 4
        )
        if preview is None:
            return {"error": f"flow {flow_id} not found"}
        record = preview[0]
        annotation = await asyncio.to_thread(store.get_annotation, flow_id)
        return flow_detail(record, reveal=reveal_secrets, annotation=annotation)

    @server.tool(
        description=(
            "Bookmark or unbookmark a captured flow by ID. Use the ID returned "
            "by send_request/replay_flow, or find a proxied PoC with list_flows. "
            "Optionally set a red, orange, yellow, green, blue or purple highlight. "
            "A new bookmark defaults to yellow; an existing highlight is preserved."
        )
    )
    async def bookmark_flow(
        flow_id: str, bookmarked: bool = True, color: str | None = None,
    ) -> dict[str, Any]:
        if color is not None and color not in ANNOTATION_COLORS:
            return {"error": "invalid annotation color"}
        changes: dict[str, Any] = {"bookmarked": bookmarked}
        if color is not None:
            changes["annotation_color"] = color
        annotation = await asyncio.to_thread(store.patch_annotation, flow_id, changes)
        if annotation is None:
            return {"error": f"flow {flow_id} not found"}
        if engine is not None:
            engine.broker.publish("flow.annotation", annotation)
        return annotation

    @server.tool(description="Summarise captured sites and their flow counts.")
    async def list_sites() -> dict[str, Any]:
        sites = await asyncio.to_thread(store.distinct_sites)
        return {"sites": sites}

    @server.tool(
        description="Group captured flows into endpoint templates with parameters."
    )
    async def list_endpoints(
        host: str | None = None, limit: int = 200, offset: int = 0,
    ) -> dict[str, Any]:
        page = await asyncio.to_thread(
            store.page_endpoints, host=host, limit=max(1, min(limit, 500)),
            offset=max(0, offset),
        )
        return {"endpoints": page["items"], "count": page["count"]}

    @server.tool(description="Show the current scope rules.")
    async def get_scope() -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        return engine.scope.scope.as_dict()

    @server.tool(description="Add an include or exclude scope rule from a URL.")
    async def add_scope_rule(url: str, kind: str = "include") -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        from ..addons.scope import rule_from_url

        try:
            template = rule_from_url(url, kind=kind)  # type: ignore[arg-type]
            fields = template.as_dict()
            fields.pop("id", None)
            rule = await engine.change_scope_rules(lambda: engine.scope.add_rule(**fields))
        except ScopeError as exc:
            return {"error": str(exc)}
        return rule.as_dict()

    @server.tool(description="List requests currently held at a breakpoint.")
    async def list_intercepted() -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        paused = engine.intercept.list_paused()
        for item in paused:
            for side in ("request", "response"):
                key = f"{side}_headers"
                if key in item:
                    item[key] = redact_headers(item[key])
                for variant in item.get(f"{side}_variants", {}).values():
                    variant["headers"] = redact_headers(variant["headers"])
        return {"paused": paused, "rules": engine.intercept.rules.as_dict()}

    @server.tool(description="Turn request/response interception on or off.")
    async def set_intercept(
        enabled: bool,
        intercept_requests: bool | None = None,
        intercept_responses: bool | None = None,
        host_filter: str | None = None,
    ) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        rules = engine.intercept.set_rules(
            enabled=enabled,
            intercept_requests=intercept_requests,
            intercept_responses=intercept_responses,
            host_filter=host_filter,
        )
        return rules.as_dict()

    @server.tool(
        description=(
            "Forward a paused flow, optionally editing method, path, headers "
            "or body first."
        )
    )
    async def forward_intercepted(
        flow_id: str,
        method: str | None = None,
        path: str | None = None,
        request_body: str | None = None,
        request_headers: list[list[str]] | None = None,
    ) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        edits: dict[str, Any] = {}
        if method is not None:
            edits["method"] = method
        if path is not None:
            edits["path"] = path
        if request_body is not None:
            edits["request_body"] = request_body
        if request_headers is not None:
            edits["request_headers"] = request_headers
        try:
            engine.intercept.forward(flow_id, edits)
        except InterceptError as exc:
            return {"error": str(exc)}
        return {"ok": True, "forwarded": flow_id}

    @server.tool(description="Drop a paused flow so it never reaches the server.")
    async def drop_intercepted(flow_id: str) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        try:
            engine.intercept.drop(flow_id)
        except InterceptError as exc:
            return {"error": str(exc)}
        return {"ok": True, "dropped": flow_id}

    @server.tool(
        description=(
            "Send a request through the proxy engine (Replay). Returns the "
            "response with redacted headers unless reveal_secrets is true. "
            "http_mode overrides the project default: auto, http1.0, http1.1, http2. "
            "Forced HTTP/2 requires HTTPS and fails without h2 negotiation."
        )
    )
    async def send_request(
        url: str,
        method: str = "GET",
        headers: list[list[str]] | None = None,
        body: str = "",
        reveal_secrets: bool = False,
        http_mode: HttpMode | None = None,
    ) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        try:
            flow = build_flow(
                url=url, method=method, headers=headers or [], body=body
            )
            record = await engine.replay.send(flow, http_mode=http_mode)
        except ReplayError as exc:
            return {"error": str(exc)}
        return flow_detail(record, reveal=reveal_secrets)

    @server.tool(
        description="Replay a captured flow, optionally editing it. http_mode overrides the project default (auto, http1.0, http1.1, http2); forced HTTP/2 requires HTTPS and never falls back."
    )
    async def replay_flow(
        flow_id: str,
        method: str | None = None,
        body: str | None = None,
        reveal_secrets: bool = False,
        http_mode: HttpMode | None = None,
    ) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        record = await asyncio.to_thread(store.get_request, flow_id)
        if record is None:
            return {"error": f"flow {flow_id} not found"}
        if record.scheme not in {"http", "https"} or not record.host:
            return {"error": "flow has no HTTP destination"}
        if body is None and (
            record.request_body_omitted or record.request_size > len(record.request_body)
        ):
            return {"error": "complete request body was not captured; supply a replacement body"}
        url = rebuild_url(
            scheme=record.scheme, host=record.host, port=record.port,
            path=record.path, query=record.query,
        )
        try:
            flow = build_flow(
                url=url,
                method=method or record.method or "GET",
                headers=[[k, v] for k, v in record.request_headers],
                http_version=record.http_version or "HTTP/1.1",
                body=record.request_body if body is None else body,
            )
            replayed = await engine.replay.send(flow, http_mode=http_mode)
        except ReplayError as exc:
            return {"error": str(exc)}
        return flow_detail(replayed, reveal=reveal_secrets)

    @server.tool(description="Decode or encode a value (base64, url, hex, jwt, ...).")
    async def decode_value(
        value: str, codec: str = "base64", direction: str = "decode"
    ) -> dict[str, Any]:
        from ..addons.codecs import CodecError, transform
        from ..plugin_registry import PluginApiError

        try:
            return {"output": transform(value, codec, direction)}  # type: ignore[arg-type]
        except (CodecError, PluginApiError) as exc:
            return {"error": str(exc)}

    @server.tool(description="Read the project upstream HTTP mode: auto, http1.0, http1.1 or http2. Forced HTTP/2 requires HTTPS and never falls back.")
    async def get_http_mode() -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        return engine.http_protocol_state()

    @server.tool(description="Set the project upstream HTTP mode (auto, http1.0, http1.1, http2). Restarts proxy connections and stops active Replay/Fuzzer requests. Per-request http_mode overrides this default.")
    async def set_http_mode(mode: HttpMode) -> dict[str, Any]:
        if engine is None:
            return {"error": "engine not available"}
        try:
            return await engine.set_http_protocol(mode)
        except (ValueError, RuntimeError) as exc:
            return {"error": str(exc)}

    return server


# Tools that change something: traffic sent, scope edited, a held request
# released. Worth naming so the UI can say what an agent could do, rather
# than presenting thirteen names as if they were all harmless lookups.
WRITING_TOOLS = frozenset(
    {
        "add_scope_rule",
        "bookmark_flow",
        "drop_intercepted",
        "forward_intercepted",
        "replay_flow",
        "send_request",
        "set_intercept",
        "set_http_mode",
    }
)


def describe_tools(server: Any) -> list[dict[str, Any]]:
    """Name and description of every tool this server exposes.

    Read from the server rather than written out again, so the Settings
    list cannot drift from what an agent actually gets.
    """
    manager = getattr(server, "_tool_manager", None)
    tools: list[Any] = getattr(manager, "list_tools", lambda: [])() if manager else []
    described: list[dict[str, Any]] = [
        {
            "name": getattr(tool, "name", ""),
            "description": (getattr(tool, "description", "") or "").strip(),
            "writes": getattr(tool, "name", "") in WRITING_TOOLS,
        }
        for tool in tools
    ]
    for item in getattr(server, "plugin_tools", lambda: [])():
        described.append({
            "name": item.id,
            "description": item.metadata["description"].strip(),
            "writes": not item.metadata["read_only"],
            "plugin": item.owner,
        })
    return sorted(described, key=lambda entry: entry["name"])


def transport_security() -> Any:
    """DNS-rebinding protection that allows any localhost port.

    The engine's API port is configurable, so the default (which pins MCP's
    own port) would reject valid local requests. We stay loopback-only
    (codex.md §10).
    """
    from mcp.server.transport_security import TransportSecuritySettings

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*"],
        allowed_origins=[
            "http://127.0.0.1",
            "http://127.0.0.1:*",
            "http://localhost",
            "http://localhost:*",
        ],
    )
