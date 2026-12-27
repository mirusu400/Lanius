"""Finding text and extracting values in stored responses."""

import gzip

import pytest

from app.db.store import FlowRecord, FlowStore
from app.response_search import MAX_VALUE_LENGTH, ResponseSearch, search_responses, search_text


@pytest.mark.parametrize(("search", "expected"), [
    (ResponseSearch(find="error"), (2, None)),
    (ResponseSearch(find="error", match_case=True), (1, None)),
    (ResponseSearch(find=".*"), (0, None)),
    (ResponseSearch(after='token="', before='"'), (0, "a b")),
    (ResponseSearch(after="id: "), (0, "7")),
    (ResponseSearch(after='token="', before="missing"), (0, None)),
    (ResponseSearch(after="missing"), (0, None)),
])
def test_search_text(search, expected) -> None:
    assert search_text('Error error\r\nid: 7\r\ntoken="a b" token="c"', search) == expected


def test_a_long_value_is_cut() -> None:
    text = "<" + "x" * 5000 + ">"
    assert search_text(text, ResponseSearch(after="<", before=">"))[1] == "x" * MAX_VALUE_LENGTH


def test_search_reads_headers_and_the_decoded_body(tmp_path) -> None:
    store = FlowStore(tmp_path / "p.db")
    try:
        def save(flow_id, **values):
            store.upsert(FlowRecord(
                id=flow_id, method="GET", host="h", path="/", started_at=1.0, status_code=200, **values,
            ))
        save("gzip", response_headers=[("Content-Encoding", "gzip"), ("X-Id", "found")],
             response_body=gzip.compress("found 한글".encode()))
        save("euc", response_headers=[("Content-Type", "text/html; charset=euc-kr")],
             response_body="한글=값;".encode("euc-kr"))
        save("omitted", response_headers=[], response_body=None, response_body_omitted=True)
        items = search_responses(
            store, ["gzip", "euc", "omitted", "deleted"], ResponseSearch(find="found", after="한글=", before=";")
        )
    finally:
        store.close()
    assert [(item["flow_id"], item["count"], item["value"]) for item in items] == [
        ("gzip", 2, None), ("euc", 0, "값"), ("omitted", None, None), ("deleted", None, None),
    ]
