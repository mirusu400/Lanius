"""HAR 1.2: read captures made by other tools, and write ours for them."""

from __future__ import annotations

import base64
import binascii
import json
import re
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from . import __version__, charset
from .content_encoding import body_for_display
from .db.store import FlowRecord

SOURCE = "import"
#: Exact request bytes, for a body that JSON text cannot carry. HAR has no
#: field for this, and names of extra fields start with an underscore.
BASE64_FIELD = "_base64"
#: Set on a response body that could not be decoded, so it is still encoded.
ENCODED_FIELD = "_encoded"
#: Decoded size of one exported body; a larger one is written still encoded.
MAX_DECODED_BYTES = 256 * 1024 * 1024

_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_VERSIONS = {
    "http/1.0": "HTTP/1.0", "h2": "HTTP/2.0", "http/2": "HTTP/2.0", "http/2.0": "HTTP/2.0",
    "h3": "HTTP/3", "http/3": "HTTP/3", "http/3.0": "HTTP/3",
}
_SCHEMES = {"http": ("http", 80), "ws": ("http", 80), "https": ("https", 443), "wss": ("https", 443)}


# --- reading ---------------------------------------------------------------


def _object(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{name} is missing")
    return value


def _headers(value: Any) -> list[tuple[str, str]]:
    if not isinstance(value, list):
        raise ValueError("headers are missing")
    headers: list[tuple[str, str]] = []
    for item in value:
        name, content = item["name"], item["value"]
        # Browsers list HTTP/2 pseudo headers such as :path among the others.
        if name.startswith(":"):
            continue
        if not _TOKEN.fullmatch(name) or any(char in content for char in "\r\n\0"):
            # Chrome joins repeated Set-Cookie headers with a line break.
            if name.lower() == "set-cookie" and "\0" not in content:
                headers.extend((name, line) for line in content.splitlines() if line)
                continue
            raise ValueError("invalid header")
        headers.append((name, content))
    return headers


def _header(headers: list[tuple[str, str]] | None, name: str) -> str | None:
    return next((value for key, value in headers or [] if key.lower() == name), None)


def _encode(text: str, content_type: str | None) -> bytes:
    name = charset.normalise(charset.charset_from_headers(content_type))
    try:
        return text.encode(name)
    except (UnicodeEncodeError, LookupError):
        return text.encode("utf-8", "surrogatepass")


def _timestamp(value: Any) -> float:
    # Before Python 3.11, fromisoformat did not know the Z most tools write.
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def _milliseconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e12:
        return None
    return float(value)


def _version(value: Any) -> str:
    return _VERSIONS.get(str(value).lower(), "HTTP/1.1")


def _record(entry: Any) -> FlowRecord:
    entry = _object(entry, "entry")
    request = _object(entry.get("request"), "request")
    method = request["method"]
    if not _TOKEN.fullmatch(method):
        raise ValueError("invalid method")
    url = request["url"]
    if any(char <= " " or char == "\x7f" for char in url):
        raise ValueError("invalid URL")
    parts = urlsplit(url)
    if parts.scheme not in _SCHEMES or not parts.hostname:
        raise ValueError("not an HTTP URL")
    scheme, default_port = _SCHEMES[parts.scheme]
    headers = _headers(request.get("headers"))
    content_type = _header(headers, "content-type")
    post = request.get("postData") or {}
    if BASE64_FIELD in post:
        body = base64.b64decode(post[BASE64_FIELD], validate=True)
    else:
        body = _encode(post.get("text") or "", content_type)
    started = _timestamp(entry.get("startedDateTime"))
    record = FlowRecord(
        id=str(uuid.uuid4()),
        scheme=scheme,
        method=method,
        host=parts.hostname,
        port=parts.port or default_port,
        path=parts.path or "/",
        query=parts.query if "?" in url.partition("#")[0] else None,
        http_version=_version(request.get("httpVersion")),
        request_headers=headers,
        request_body=body,
        request_size=len(body),
        started_at=started,
        source=SOURCE,
        comment=str(entry["comment"]) if entry.get("comment") else None,
    )
    response = entry.get("response") or {}
    status = response.get("status")
    if not status:
        # Blocked and failed requests have status 0.
        record.error = str(entry.get("_error") or response.get("_error") or "No response in the HAR file")
        return record
    if isinstance(status, bool) or not isinstance(status, int) or not 100 <= status <= 999:
        raise ValueError("invalid status")
    response_headers = _headers(response.get("headers"))
    content = response.get("content") or {}
    if not content.get(ENCODED_FIELD):
        # HAR holds the decoded body, so it no longer is what this header says.
        response_headers = [item for item in response_headers if item[0].lower() != "content-encoding"]
    text = content.get("text")
    mime = _header(response_headers, "content-type") or content.get("mimeType") or None
    if text is None:
        # Chrome leaves out bodies it no longer has, but says how long they were.
        size = content.get("size")
        size = size if isinstance(size, int) and 0 < size < 1 << 53 else 0
        record.response_body, record.response_size = b"", size
        record.response_body_omitted = size > 0
    else:
        record.response_body = (
            base64.b64decode(text, validate=True)
            if content.get("encoding") == "base64" else _encode(text, mime)
        )
        record.response_size = len(record.response_body)
    record.status_code = status
    record.reason = str(response.get("statusText") or "")
    record.response_headers = response_headers
    record.response_mime = str(mime) if mime else None
    record.response_http_version = _version(response.get("httpVersion"))
    record.duration_ms = _milliseconds(entry.get("time"))
    record.completed_at = started + (record.duration_ms or 0) / 1000
    return record


def entries(document: Any) -> list[Any]:
    """The entries of a parsed HAR file; ValueError when it is not one."""
    log = document.get("log") if isinstance(document, dict) else None
    found = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(found, list):
        raise ValueError("not a HAR file")
    return found


def read_entry(entry: Any) -> FlowRecord | None:
    """One entry as a flow, or None when it is not a usable HTTP request."""
    try:
        record = _record(entry)
        # SQLite refuses lone surrogates, which JSON can spell.
        for text in (record.path, record.query, record.host, record.comment, record.error,
                     record.reason, record.response_mime):
            (text or "").encode()
        return record
    except (
        ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError, binascii.Error,
    ):
        return None


# --- writing ---------------------------------------------------------------


def _iso(moment: float | None) -> str:
    return datetime.fromtimestamp(moment or 0, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _pairs(items: Any) -> list[dict[str, str]]:
    return [{"name": name, "value": value} for name, value in items]


def _cookies(headers: list[tuple[str, str]] | None, name: str) -> list[dict[str, str]]:
    found = []
    for key, value in headers or []:
        if key.lower() != name:
            continue
        try:
            found += [{"name": item.key, "value": item.value} for item in SimpleCookie(value).values()]
        except CookieError:
            continue
    return found


def _text(content_type: str | None, body: bytes) -> str | None:
    """The body as text, or None when reading it back would change it."""
    text = charset.decode_body(content_type, body)
    return text if "\0" not in text and _encode(text, content_type) == body else None


def write_entry(record: FlowRecord) -> dict[str, Any]:
    url = f"{record.scheme or 'http'}://"
    host = record.host or ""
    url += f"[{host}]" if ":" in host else host
    if record.port and record.port != (443 if record.scheme == "https" else 80):
        url += f":{record.port}"
    url += record.path or "/"
    if record.query is not None:
        url += f"?{record.query}"
    request: dict[str, Any] = {
        "method": record.method or "GET",
        "url": url,
        "httpVersion": record.http_version or "HTTP/1.1",
        "cookies": _cookies(record.request_headers, "cookie"),
        "headers": _pairs(record.request_headers),
        "queryString": _pairs(parse_qsl(record.query or "", keep_blank_values=True)),
        "headersSize": -1,
        "bodySize": record.request_size,
    }
    if record.request_body:
        content_type = _header(record.request_headers, "content-type")
        text = _text(content_type, record.request_body)
        request["postData"] = {"mimeType": content_type or "", "text": text or ""}
        if text is None:
            request["postData"]["text"] = charset.decode_body(content_type, record.request_body)
            request["postData"][BASE64_FIELD] = base64.b64encode(record.request_body).decode()
    answered = record.status_code is not None
    headers = record.response_headers or []
    mime = _header(headers, "content-type") or record.response_mime
    content: dict[str, Any] = {"size": record.response_size, "mimeType": mime or ""}
    if answered and not record.response_body_omitted:
        shown, _encoding, _decoded, problem = body_for_display(
            headers, record.response_body, enabled=True, max_output_bytes=MAX_DECODED_BYTES
        )
        body = shown or b""
        if problem:
            content[ENCODED_FIELD] = True
        content["size"] = len(body)
        text = _text(mime, body)
        if text is None:
            content.update(text=base64.b64encode(body).decode(), encoding="base64")
        else:
            content["text"] = text
    duration = record.duration_ms or 0
    entry: dict[str, Any] = {
        "startedDateTime": _iso(record.started_at),
        "time": duration,
        "request": request,
        "response": {
            "status": record.status_code or 0,
            "statusText": record.reason or "",
            "httpVersion": record.response_http_version or record.http_version or "HTTP/1.1",
            "cookies": _cookies(headers, "set-cookie"),
            "headers": _pairs(headers),
            "content": content,
            "redirectURL": _header(headers, "location") or "",
            "headersSize": -1,
            "bodySize": record.response_size if answered else -1,
        },
        "cache": {},
        "timings": {"send": 0, "wait": duration, "receive": 0},
    }
    if record.error:
        entry["_error"] = record.error
    if record.comment:
        entry["comment"] = record.comment
    return entry


def write(batches: Iterator[list[FlowRecord]]) -> Iterator[bytes]:
    """A HAR file in pieces, so a long capture is never in memory at once."""
    creator = json.dumps({"name": "Lanius", "version": __version__})
    yield f'{{"log": {{"version": "1.2", "creator": {creator}, "entries": ['.encode()
    separator = ""
    for records in batches:
        text = ",\n".join(json.dumps(write_entry(record)) for record in records if record.type == "http")
        if text:
            yield f"{separator}{text}".encode()
            separator = ",\n"
    yield b"]}}"
