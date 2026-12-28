"""Intercept addon: breakpoints on requests/responses with edit + resume/drop.

Uses mitmproxy's own flow-interception primitive (``flow.intercept()`` /
``flow.resume()``) rather than reimplementing connection handling (codex.md §9).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Literal

from mitmproxy import http

from .. import charset
from ..content_encoding import auto_decompress_enabled, body_for_display
from ..db.store import FlowStore, RequestSnapshot
from ..events import EventBroker
from ..request_history import (
    AUTO_MODIFIED as REQUEST_AUTO_MODIFIED,
    ORIGINAL as REQUEST_ORIGINAL,
    snapshot as request_snapshot,
)
from ..response_history import (
    AUTO_MODIFIED as RESPONSE_AUTO_MODIFIED,
    ORIGINAL as RESPONSE_ORIGINAL,
    snapshot as response_snapshot,
)
from .capture import STREAMED_KEY

logger = logging.getLogger(__name__)

Phase = Literal["request", "response"]


class InterceptError(Exception):
    """Raised for invalid intercept operations (mapped to HTTP 4xx)."""


@dataclass(slots=True)
class InterceptRules:
    """What to pause on."""

    enabled: bool = False
    intercept_requests: bool = True
    intercept_responses: bool = False
    host_filter: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "intercept_requests": self.intercept_requests,
            "intercept_responses": self.intercept_responses,
            "host_filter": self.host_filter,
        }


def _matches(rules: InterceptRules, flow: http.HTTPFlow) -> bool:
    if not rules.enabled:
        return False
    if rules.host_filter and rules.host_filter not in flow.request.pretty_host:
        return False
    return True


def paused_payload(
    flow: http.HTTPFlow, phase: Phase, *, auto_decompress: bool = True
) -> dict[str, Any]:
    """Serialize a paused flow for the UI editor."""
    req = flow.request
    request_body, _, _, _ = body_for_display(
        req.headers.items(multi=True), req.raw_content, enabled=auto_decompress
    )
    payload: dict[str, Any] = {
        "id": flow.id,
        "phase": phase,
        "method": req.method,
        "scheme": req.scheme,
        "host": req.pretty_host,
        "port": req.port,
        "path": req.path,
        "http_version": req.http_version,
        "request_headers": [[k, v] for k, v in req.headers.items(multi=True)],
        "request_body": charset.decode_body(
            req.headers.get("content-type"), request_body
        ),
        # The editor sends text back; this is how to turn it into the bytes
        # the endpoint expects.
        "request_charset": charset.charset_of(
            req.headers.get("content-type"), request_body
        ),
    }
    if phase == "request":
        original = flow.metadata.get(REQUEST_ORIGINAL)
        automatic = flow.metadata.get(REQUEST_AUTO_MODIFIED)
        current = request_snapshot(req)
        if not isinstance(original, dict):
            original = current
        if not isinstance(automatic, dict):
            automatic = current
        if original != current or automatic != current:
            payload["request_variants"] = {
                "original": RequestSnapshot.from_mapping(original).detail(
                    auto_decompress=auto_decompress
                ),
                "auto_modified": RequestSnapshot.from_mapping(automatic).detail(
                    auto_decompress=auto_decompress
                ),
            }
    if flow.response is not None:
        resp = flow.response
        response_body, _, _, _ = body_for_display(
            resp.headers.items(multi=True),
            resp.raw_content,
            enabled=auto_decompress,
        )
        payload.update(
            status_code=resp.status_code,
            reason=resp.reason,
            response_body_size=len(resp.raw_content or b""),
            response_headers=[[k, v] for k, v in resp.headers.items(multi=True)],
            response_body=charset.decode_body(
                resp.headers.get("content-type"), response_body
            ),
            response_charset=charset.charset_of(
                resp.headers.get("content-type"), response_body
            ),
        )
        if phase == "response":
            original = flow.metadata.get(RESPONSE_ORIGINAL)
            automatic = flow.metadata.get(RESPONSE_AUTO_MODIFIED)
            current = response_snapshot(resp)
            if not isinstance(original, dict):
                original = current
            if not isinstance(automatic, dict):
                automatic = current
            if original != current or automatic != current:
                payload["response_variants"] = {
                    "original": _response_variant(original, auto_decompress),
                    "auto_modified": _response_variant(automatic, auto_decompress),
                }
    return payload


def _response_variant(value: dict[str, Any], auto_decompress: bool) -> dict[str, Any]:
    headers = [tuple(item) for item in value.get("headers", [])]
    shown, _, _, _ = body_for_display(
        headers, bytes(value.get("body") or b""), enabled=auto_decompress
    )
    content_type = next(
        (entry for name, entry in headers if name.lower() == "content-type"), None
    )
    return {
        "body_size": len(value.get("body") or b""),
        "http_version": str(value.get("http_version") or "HTTP/1.1"),
        "status_code": int(value.get("status_code") or 0),
        "reason": str(value.get("reason") or ""),
        "headers": headers,
        "body": charset.decode_body(content_type, shown),
    }


class InterceptAddon:
    """Holds flows at a breakpoint until the UI resolves them."""

    def __init__(
        self,
        broker: EventBroker,
        rules: InterceptRules | None = None,
        *,
        store: FlowStore | None = None,
        scope_predicate: Callable[[str, str, int, str], bool] | None = None,
        on_forwarded: Callable[[http.HTTPFlow], bool | None] | None = None,
        may_release: Callable[[http.HTTPFlow], bool] | None = None,
    ) -> None:
        self.broker = broker
        self.rules = rules or InterceptRules()
        self.store = store
        self.scope_predicate = scope_predicate
        self.on_forwarded = on_forwarded
        # Consulted for every released request, edited or not: a request can
        # be held across a change that now forbids all egress.
        self.may_release = may_release
        self.paused: dict[str, tuple[http.HTTPFlow, Phase]] = {}

    def _auto_decompress(self) -> bool:
        return self.store is None or auto_decompress_enabled(self.store)

    # --- mitmproxy hooks --------------------------------------------------
    def request(self, flow: http.HTTPFlow) -> None:
        if flow.is_replay == "request":
            return
        if self.rules.intercept_requests and _matches(self.rules, flow):
            self._hold(flow, "request")

    def wants_response(self, flow: http.HTTPFlow) -> bool:
        return self.rules.intercept_responses and _matches(self.rules, flow)

    def response(self, flow: http.HTTPFlow) -> None:
        # A streamed response has already reached the client, so there is
        # nothing left to edit if Intercept was turned on meanwhile.
        if STREAMED_KEY not in flow.metadata and self.wants_response(flow):
            self._hold(flow, "response")

    # --- control API ------------------------------------------------------
    def set_rules(self, **changes: Any) -> InterceptRules:
        for key, value in changes.items():
            if value is None or not hasattr(self.rules, key):
                continue
            setattr(self.rules, key, value)
        if not self.rules.enabled:
            self.resume_all()
        self.broker.publish("intercept.rules", self.rules.as_dict())
        return self.rules

    def list_paused(self) -> list[dict[str, Any]]:
        return [
            self._paused_payload(f, phase)
            for f, phase in self.paused.values()
        ]

    def response_for_download(self, flow_id: str, stage: str) -> dict[str, Any] | None:
        entry = self.paused.get(flow_id)
        if entry is None or entry[1] != "response":
            return None
        flow, _ = entry
        response = flow.response
        if response is None:
            return None
        key = {"original": RESPONSE_ORIGINAL, "auto_modified": RESPONSE_AUTO_MODIFIED}.get(stage)
        snapshot = flow.metadata.get(key) if key is not None else None
        return snapshot if isinstance(snapshot, dict) else response_snapshot(response)

    def _paused_payload(self, flow: http.HTTPFlow, phase: Phase) -> dict[str, Any]:
        payload = paused_payload(flow, phase, auto_decompress=self._auto_decompress())
        req = flow.request
        payload["in_scope"] = (
            self.scope_predicate(req.scheme, req.pretty_host, req.port, req.path)
            if self.scope_predicate is not None else True
        )
        annotation = self.store.get_annotation(flow.id) if self.store is not None else None
        payload["bookmarked"] = annotation["bookmarked"] if annotation else False
        payload["annotation_color"] = annotation["annotation_color"] if annotation else None
        return payload

    def forward(self, flow_id: str, edits: dict[str, Any] | None = None) -> None:
        entry = self.paused.get(flow_id)
        if entry is None:
            raise InterceptError(f"flow {flow_id} is not paused")
        flow, phase = entry
        allowed = True
        if edits:
            apply_edits(
                flow,
                phase,
                edits,
                body_is_decoded=self._auto_decompress(),
            )
            if self.on_forwarded is not None:
                allowed = self.on_forwarded(flow) is not False
        if allowed and phase == "request" and self.may_release is not None:
            allowed = self.may_release(flow)
        # Invalid edits must leave the request available for retry or Drop.
        self._take(flow_id)
        # Resume before kill: kill() clears ``intercepted`` without waking
        # wait_for_resume(), which would otherwise leave the hook hung.
        flow.resume()
        action = "forward"
        if not allowed:
            action = "drop"
            if flow.killable:
                flow.kill()
        self.broker.publish("intercept.resolved", {"id": flow_id, "action": action})

    def drop(self, flow_id: str) -> None:
        flow, _phase = self._take(flow_id)
        # Order matters: ``kill()`` clears ``intercepted`` *without* firing the
        # resume event, so killing first would leave the client hanging
        # forever. Resume wakes the paused hook, then the error makes
        # mitmproxy tear the exchange down instead of forwarding it.
        flow.resume()
        if flow.killable:
            flow.kill()
        self.broker.publish("intercept.resolved", {"id": flow_id, "action": "drop"})

    def resume_all(self) -> int:
        count = len(self.paused)
        for flow_id in list(self.paused):
            flow, _ = self.paused.pop(flow_id)
            flow.resume()
            self.broker.publish(
                "intercept.resolved", {"id": flow_id, "action": "forward"}
            )
        return count

    def drop_all(self) -> int:
        """Release and kill every paused flow during a security transition."""
        count = len(self.paused)
        for flow_id in list(self.paused):
            self.drop(flow_id)
        return count

    # --- internals --------------------------------------------------------
    def _hold(self, flow: http.HTTPFlow, phase: Phase) -> None:
        flow.intercept()
        self.paused[flow.id] = (flow, phase)
        self.broker.publish(
            "intercept.paused",
            self._paused_payload(flow, phase),
        )

    def _take(self, flow_id: str) -> tuple[http.HTTPFlow, Phase]:
        entry = self.paused.pop(flow_id, None)
        if entry is None:
            raise InterceptError(f"flow {flow_id} is not paused")
        return entry


def apply_edits(
    flow: http.HTTPFlow,
    phase: Phase,
    edits: dict[str, Any],
    *,
    body_is_decoded: bool = True,
) -> None:
    """Apply UI edits to a paused flow before resuming."""
    message = flow.request if phase == "request" else flow.response
    if message is None:
        raise InterceptError("flow has no response to edit")
    edited = message.copy()
    try:
        _edit_message(edited, phase, edits, body_is_decoded=body_is_decoded)
    except (TypeError, ValueError) as exc:
        raise InterceptError(f"invalid {phase} edits: {exc}") from exc
    # Preserve the message object held by the proxy while committing all
    # edits together. A rejected header/body must not partially alter it.
    message.set_state(edited.get_state())


def _edit_message(
    message: Any, phase: Phase, edits: dict[str, Any], *, body_is_decoded: bool,
) -> None:
    if phase == "request":
        req = message
        if (method := edits.get("method")) is not None:
            req.method = method
        if (path := edits.get("path")) is not None:
            req.path = path
        if (host := edits.get("host")) is not None:
            req.host = host
        if (port := edits.get("port")) is not None:
            req.port = int(port)
        before = message.copy()
        if (headers := edits.get("request_headers")) is not None:
            _replace_headers(req.headers, headers)
        if (body := edits.get("request_body")) is not None:
            _set_body(req, body, before, decoded=body_is_decoded)
        return

    resp = message
    if (status := edits.get("status_code")) is not None:
        resp.status_code = int(status)
    if (reason := edits.get("reason")) is not None:
        resp.reason = reason
    before = message.copy()
    if (headers := edits.get("response_headers")) is not None:
        _replace_headers(resp.headers, headers)
    if (body := edits.get("response_body")) is not None:
        _set_body(resp, body, before, decoded=body_is_decoded)


def _replace_headers(target: Any, headers: list[list[str]]) -> None:
    target.clear()
    for item in headers:
        if len(item) != 2:
            raise InterceptError(f"invalid header entry: {item!r}")
        target.add(item[0], item[1])


def _set_body(message: Any, body: str, before: Any, *, decoded: bool) -> None:
    """Set the body from the editor's text; ``before`` is the held message."""
    content_type = before.headers.get("content-type")
    shown, _, was_decoded, _ = body_for_display(
        before.headers.items(multi=True), before.raw_content, enabled=decoded
    )
    shown = shown or b""
    text = charset.decode_body(content_type, shown)
    same_coding = before.headers.get("content-encoding") == message.headers.get("content-encoding")
    if body == text:
        # The editor sends the body along with any other edit. Text cannot
        # stand in for every body (images, mixed charsets), so an untouched
        # one keeps its bytes.
        if same_coding or not was_decoded:
            if shown and "transfer-encoding" not in message.headers:
                message.headers["content-length"] = str(len(message.raw_content))
            return
        raw = shown
    else:
        # Back to the charset this message declares. Writing UTF-8 into a
        # EUC-KR request delivers mojibake to the server, and the header would
        # then be lying about its own body.
        declared = charset.charset_of(content_type, shown)
        new_type = message.headers.get("content-type")
        name = declared if new_type == content_type else charset.charset_of(new_type, None)
        raw = charset.encode_like(body, text, shown, declared, name)
    if decoded:
        # Setting logical content re-applies gzip/deflate/br/zstd according
        # to Content-Encoding and fixes Content-Length.
        message.content = raw
    else:
        message.raw_content = raw
        if "transfer-encoding" not in message.headers:
            message.headers["content-length"] = str(len(raw))
