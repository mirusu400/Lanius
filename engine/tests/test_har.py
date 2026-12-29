"""Reading and writing HAR files."""

import base64
import gzip
import json

import pytest

from app import har
from app.db.store import FlowRecord, FlowStore


def entry(url="https://app.test/a?q=1", *, request=None, response=None, **values):
    return {
        "startedDateTime": "2026-01-02T03:04:05.678Z", "time": 12.5,
        "request": {"method": "GET", "url": url, "httpVersion": "h2", "headers": [], **(request or {})},
        "response": {"status": 200, "statusText": "OK", "httpVersion": "h2", "headers": [],
                     "content": {"size": 2, "mimeType": "text/plain", "text": "hi"}, **(response or {})},
        **values,
    }


def headers(**values):
    return [{"name": name.replace("_", "-"), "value": value} for name, value in values.items()]


def test_a_browser_entry_becomes_a_flow() -> None:
    record = har.read_entry(entry(
        request={
            "method": "POST",
            "headers": [{"name": ":authority", "value": "app.test"}, *headers(content_type="application/json")],
            "postData": {"mimeType": "application/json", "text": '{"a":"한"}'},
        },
        response={"headers": headers(Content_Encoding="br", Content_Type="text/html; charset=euc-kr",
                                     Set_Cookie="a=1\nb=2"),
                  "content": {"size": 4, "mimeType": "text/html", "text": "한글"}},
    ))
    assert record is not None
    assert (record.scheme, record.host, record.port, record.path, record.query) == ("https", "app.test", 443, "/a", "q=1")
    assert (record.method, record.http_version, record.source) == ("POST", "HTTP/2.0", "import")
    assert record.request_headers == [("content-type", "application/json")]
    assert record.request_body == '{"a":"한"}'.encode()
    assert record.response_body == "한글".encode("euc-kr")
    # The body is stored decoded, and Chrome joins repeated cookies.
    assert record.response_headers == [
        ("Content-Type", "text/html; charset=euc-kr"), ("Set-Cookie", "a=1"), ("Set-Cookie", "b=2"),
    ]
    assert record.started_at == pytest.approx(1767323045.678)
    assert record.duration_ms == 12.5


@pytest.mark.parametrize(("url", "expected"), [
    ("http://h", ("http", "h", 80, "/", None)),
    ("http://h/?", ("http", "h", 80, "/", "")),
    ("https://h:8443/x#y?z", ("https", "h", 8443, "/x", None)),
    ("wss://h/s", ("https", "h", 443, "/s", None)),
    ("http://[::1]:81/", ("http", "::1", 81, "/", None)),
])
def test_urls(url, expected) -> None:
    record = har.read_entry(entry(url))
    assert record is not None
    assert (record.scheme, record.host, record.port, record.path, record.query) == expected


@pytest.mark.parametrize("bad", [
    None, [], {}, entry("data:text/plain,x"), entry("chrome-extension://abc/x"), entry("http://h/a b"),
    entry("http://h/\r\nX: 1"), entry("http://h:99999/"), entry("http://h/\ud800"),
    entry(request={"method": "GET / HTTP/1.1\r\nX:"}), entry(request={"method": 5}),
    entry(request={"headers": headers(X="a\r\nY: b")}), entry(request={"headers": [{"name": "a b", "value": ""}]}),
    entry(request={"headers": None}), entry(response={"status": "200"}), entry(response={"status": 20}),
    entry(response={"content": {"text": "%%%", "encoding": "base64"}}), entry(response={"content": {"text": 5}}),
    entry(startedDateTime="yesterday"), entry(comment="\ud800"),
])
def test_an_unusable_entry_is_skipped(bad) -> None:
    assert har.read_entry(bad) is None


def test_failed_requests_and_dropped_bodies() -> None:
    failed = har.read_entry(entry(response={"status": 0}, _error="net::ERR_FAILED"))
    assert failed is not None
    assert (failed.status_code, failed.error) == (None, "net::ERR_FAILED")
    dropped = har.read_entry(entry(response={"content": {"size": 900, "mimeType": "image/png"}}))
    assert dropped is not None
    assert (dropped.response_size, dropped.response_body_omitted) == (900, True)


@pytest.mark.parametrize(("content_type", "body"), [
    ("application/json", '{"a":"한글"}'.encode()),
    ("text/html; charset=euc-kr", "한글".encode("euc-kr")),
    ("text/html; charset=utf-8", "한글".encode("euc-kr")),
    ("text/html", '<meta charset="euc-kr">한글'.encode("euc-kr")),
    ("text/plain; charset=base64", b"plain"),
    ("text/plain", b"\xef\xbb\xbfbom"),
    ("image/png", bytes(range(256))),
    (None, b"a\r\nb\0c"),
    ("text/plain", b""),
])
def test_bodies_survive_a_round_trip(content_type, body) -> None:
    typed = [("Content-Type", content_type)] if content_type else []
    record = FlowRecord(
        id="1", scheme="https", method="POST", host="h", port=8443, path="/p", query="a=1&b",
        http_version="HTTP/2.0", response_http_version="HTTP/2.0", request_headers=typed, request_body=body,
        started_at=1700000000.25, status_code=404, reason="Not Found",
        response_headers=[*typed, ("Content-Encoding", "gzip"), ("Set-Cookie", "s=1; Path=/")],
        response_body=gzip.compress(body), duration_ms=5.0, comment="note",
    )
    written = json.loads(json.dumps(har.write_entry(record)))
    assert written["request"]["url"] == "https://h:8443/p?a=1&b"
    assert written["response"]["cookies"] == [{"name": "s", "value": "1"}]
    back = har.read_entry(written)
    assert back is not None
    assert (back.request_body, back.response_body) == (body, body)
    assert back.response_headers == [*typed, ("Set-Cookie", "s=1; Path=/")]
    for name in ("scheme", "method", "host", "port", "path", "query", "http_version", "request_headers",
                 "started_at", "status_code", "reason", "duration_ms", "comment"):
        assert getattr(back, name) == getattr(record, name)


def test_a_body_that_does_not_decode_keeps_its_encoding() -> None:
    record = FlowRecord(id="1", scheme="http", method="GET", host="h", port=80, path="/", started_at=1.0,
                        status_code=200, response_headers=[("Content-Encoding", "gzip")], response_body=b"\xffbroken")
    written = har.write_entry(record)
    assert base64.b64decode(written["response"]["content"]["text"]) == b"\xffbroken"
    back = har.read_entry(written)
    assert back is not None
    assert (back.response_headers, back.response_body) == (record.response_headers, record.response_body)


def test_the_file_leaves_out_tcp_and_is_valid_json(tmp_path) -> None:
    store = FlowStore(tmp_path / "p.db")
    try:
        for name, kind in (("a", "http"), ("b", "tcp"), ("c", "http")):
            store.upsert(FlowRecord(id=name, type=kind, method="GET", scheme="http", host=name, path="/", started_at=1.0))
        document = json.loads(b"".join(har.write(iter([store.get_many(["a", "b"]), store.get_many(["c"])]))))
    finally:
        store.close()
    assert [item["request"]["url"] for item in har.entries(document)] == ["http://a/", "http://c/"]
    assert document["log"]["version"] == "1.2"


@pytest.mark.parametrize("document", [None, [], {}, {"log": []}, {"log": {"entries": {}}}])
def test_other_json_is_not_a_har(document) -> None:
    with pytest.raises(ValueError):
        har.entries(document)
