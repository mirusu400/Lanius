from contextlib import closing
from dataclasses import replace

import pytest

from app.db.store import FlowRecord, FlowStore


def test_static_responses_share_bytes_across_urls_and_keep_exact_search_and_reads(tmp_path):
    body = b"/* stylesheet marker [*] */\n" * 100
    changed = body.replace(b"stylesheet", b"replacement")
    first = FlowRecord(id="css", method="GET", path="/assets/style.css", status_code=200,
                       response_headers=[("Content-Type", "text/css; charset=latin-1")],
                       response_body=body, response_size=len(body), scheme="https", host="a.test", port=443)
    second = replace(first, id="other-url", path="/stylesheet", host="b.test",
                     response_headers=[("Content-Type", "text/css"), ("X-Result", "second")])
    third = replace(first, id="changed", response_body=changed, response_size=len(changed))
    with closing(FlowStore(tmp_path / "capture.sqlite")) as store:
        store.upsert_many([first, second, third])
        refs = dict(store._conn.execute("SELECT id, response_body_id FROM flows WHERE response_body IS NULL"))
        assert refs["css"] == refs["other-url"] != refs["changed"]
        assert store._conn.execute("SELECT count(*) FROM flow_response_bodies").fetchone()[0] == 2
        assert [record.response_body for record in store.get_many(["changed", "other-url"])] == [changed, body]
        assert store.get("css").response_body == body
        assert store.get_request("css").response_body is None
        assert store.body_size("css", "response") == len(body)
        assert store.get_body_bytes("other-url", "response") == body
        assert store.get_body_chunk("other-url", "response", offset=10, limit=20) == (
            body[10:30], len(body), second.response_headers, False,
        )
        record, preview = store.get_preview("css", body_limit=0)
        assert record.response_body == b""
        assert preview["response_body_captured_size"] == len(body)
        assert preview["response_body_truncated"]
        assert store.page_charset("https://a.test/assets/style.css") == "iso8859-1"
        for term in ("stylesheet marker", "stylesheet marker [*]", "ER", "/* stylesheet marker [*] */\n/*"):
            expected = {"css", "other-url", "changed"} if term == "ER" else {"css", "other-url"}
            assert {row["id"] for row in store.page_summaries(search=term)["items"]} == expected
            assert {row.id for row in store.list(search=term)} == expected


@pytest.mark.parametrize(("path", "mime", "shared"), [
    ("/icons/logo", "image/png", True),
    ("/fonts/main.WOFF2", "application/octet-stream", True),
    ("/scripts/main%2Emjs", None, True),
    ("/scripts/main.js.map", "application/json", True),
    ("/module", "application/wasm", True),
    ("/api/main.js", "application/json", False),
    ("/api/results", "text/plain", False),
])
def test_static_response_classification(path, mime, shared):
    with closing(FlowStore()) as store:
        body = b"response" * 200
        store.upsert_many([
            FlowRecord(id=i, method="GET", path=path, status_code=200, response_mime=mime, response_body=body)
            for i in ("first", "second")
        ])
        assert store._conn.execute("SELECT count(*) FROM flow_response_bodies").fetchone()[0] == int(shared)
        assert [record.response_body for record in store.list()] == [body, body]


def test_shared_body_cleanup_handles_deletion_replacement_clear_and_failed_batches():
    body = b"asset-data" * 200
    first = FlowRecord(id="first", method="GET", path="/module.wasm", status_code=200, response_body=body)
    second = replace(first, id="second")
    with closing(FlowStore()) as store:
        with pytest.raises(ValueError, match="request_number"):
            store.upsert_many([first, replace(second, request_number=-1)])
        assert store._conn.execute("SELECT count(*) FROM flow_response_bodies").fetchone()[0] == 0
        store.upsert_many([first, second])
        assert store.delete(["first"]) == 1
        assert store.get_body_bytes("second", "response") == body
        store.upsert(replace(second, response_body=b""))
        assert store.get_body_bytes("second", "response") == b""
        assert store._conn.execute("SELECT count(*) FROM flow_response_bodies").fetchone()[0] == 0
        assert store.page_summaries(search="asset-data")["items"] == []
        store.upsert(first)
        store.clear()
        assert store._conn.execute("SELECT count(*) FROM flow_response_bodies").fetchone()[0] == 0
