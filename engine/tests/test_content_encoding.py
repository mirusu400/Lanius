from __future__ import annotations

import gzip
from unittest import mock

import pytest

from mitmproxy.test import tflow, tutils

from app.addons.capture import flow_to_record
from app.addons.intercept import apply_edits, paused_payload
from app.addons.match_replace import MatchReplaceAddon
from app.addons.replay import build_flow, render_raw
from app.content_encoding import decode_content, decode_content_prefix
from app.db.store import FlowRecord, FlowStore
from app.events import EventBroker


def test_flow_detail_decompresses_content_encoding_only_when_enabled() -> None:
    compressed = gzip.compress(b'{"hello":"world"}')
    record = FlowRecord(
        id="gzip",
        request_headers=[
            ("Content-Type", "application/json"),
            ("Content-Encoding", "gzip"),
        ],
        request_body=compressed,
    )

    decoded = record.detail(auto_decompress=True)
    raw = record.detail(auto_decompress=False)

    assert decoded["request_body"] == '{"hello":"world"}'
    assert decoded["request_body_decoded"] is True
    assert decoded["request_content_encoding"] == "gzip"
    assert raw["request_body"] != decoded["request_body"]
    assert raw["request_body_decoded"] is False


def test_match_replace_edits_compressed_body_and_keeps_it_compressed() -> None:
    store = FlowStore()
    addon = MatchReplaceAddon(store, EventBroker())
    addon.replace_rules(
        [
            {
                "id": "body",
                "phase": "request",
                "target": "body",
                "match": "before",
                "replace": "after",
            }
        ]
    )
    flow = tflow.tflow(req=tutils.treq(content=gzip.compress(b"before")), resp=False)
    flow.request.headers["Content-Encoding"] = "gzip"

    addon.request(flow)

    assert gzip.decompress(flow.request.raw_content or b"") == b"after"
    record = flow_to_record(flow)
    assert record.auto_modified is True
    assert record.modified is True
    variants = record.detail(auto_decompress=True)["request_variants"]
    assert variants["original"]["body"] == "before"
    assert variants["auto_modified"]["body"] == "after"
    assert variants["modified"]["body"] == "after"
    store.close()


def test_intercept_displays_and_reencodes_compressed_body() -> None:
    flow = tflow.tflow(req=tutils.treq(content=gzip.compress(b"before")), resp=False)
    flow.request.headers["Content-Encoding"] = "gzip"

    payload = paused_payload(flow, "request", auto_decompress=True)
    assert payload["request_body"] == "before"

    apply_edits(
        flow,
        "request",
        {"request_body": "after"},
        body_is_decoded=True,
    )
    assert gzip.decompress(flow.request.raw_content or b"") == b"after"


def test_replay_encodes_request_and_decodes_response() -> None:
    flow = build_flow(
        url="https://example.com/",
        method="POST",
        headers=[
            ["Content-Type", "text/plain"],
            ["Content-Encoding", "gzip"],
        ],
        body="hello",
        encode_content_body=True,
    )
    assert gzip.decompress(flow.request.raw_content or b"") == b"hello"

    record = FlowRecord(
        id="response",
        response_headers=[
            ("Content-Type", "text/plain"),
            ("Content-Encoding", "gzip"),
        ],
        response_body=gzip.compress(b"world"),
    )
    rendered = render_raw(record, auto_decompress=True)
    assert rendered["body"] == "world"
    assert rendered["body_decoded"] is True


def test_replay_bounds_compressed_response_expansion() -> None:
    compressed = gzip.compress(b"x" * 4096)
    record = FlowRecord(
        id="compressed-large",
        response_headers=[
            ("Content-Type", "text/plain"),
            ("Content-Encoding", "gzip"),
        ],
        response_body=compressed,
        response_size=len(compressed),
    )

    rendered = render_raw(record, auto_decompress=True, body_limit=128)

    assert rendered["body"] == "x" * 128
    assert rendered["body_decoded"] is True
    assert rendered["body_preview_size"] == 128
    assert rendered["body_truncated"] is True
    assert rendered["decode_error"] is None


def test_bounded_decode_reads_whole_zstd_stream() -> None:
    import zstandard

    body = b"abc" * 70_000
    compressed = zstandard.ZstdCompressor().compress(body)
    assert decode_content(compressed, "zstd", max_output_bytes=len(body)) == body
    assert decode_content_prefix(
        compressed, "zstd", 1000, input_complete=True
    ) == (body[:1000], True)


def test_bounded_decode_rejects_corrupt_and_truncated_streams() -> None:
    import pytest

    with pytest.raises(ValueError):
        decode_content(b"\x1f\x8bnot gzip", "gzip", max_output_bytes=1024)
    compressed = gzip.compress(bytes(range(256)) * 64)
    with pytest.raises(ValueError):
        decode_content(compressed[:100], "gzip", max_output_bytes=1 << 20)
    # The same cut is expected when the input is known to be a prefix.
    shown, cut = decode_content_prefix(
        compressed[:100], "gzip", 1 << 20, input_complete=False
    )
    assert cut is True and (bytes(range(256)) * 64).startswith(shown)


def test_brotli_never_decodes_far_past_the_budget() -> None:
    """A few dozen Brotli bytes describe tens of megabytes; asking for a
    kilobyte must not allocate them first."""
    import tracemalloc

    import brotli

    from app.content_encoding import BodyDisplayTooLarge, brotli_prefix
    from app.preview import PreviewTooLarge, _decode_preview

    wire = brotli.compress(b"A" * (32 * 1024 * 1024), quality=6)
    assert len(wire) < 1024
    tracemalloc.start()
    try:
        shown, cut = decode_content_prefix(wire, "br", 1024, input_complete=True)
        assert shown == b"A" * 1024 and cut
        with pytest.raises(BodyDisplayTooLarge):
            decode_content(wire, "br", max_output_bytes=1024 * 1024)
        with mock.patch("app.preview.MAX_PREVIEW_BYTES", 1024 * 1024):
            with pytest.raises(PreviewTooLarge):
                _decode_preview(wire, "br")
        assert tracemalloc.get_traced_memory()[1] < 8 * 1024 * 1024
    finally:
        tracemalloc.stop()

    # Exactly at the budget is not cut, and a whole small stream still decodes.
    assert brotli_prefix(brotli.compress(b"x" * 100), 100) == (b"x" * 100, False, True)
    truncated = brotli.compress(b"xyz" * 50_000)[:-4]
    assert brotli_prefix(truncated, 1 << 20)[2] is False
    with pytest.raises(ValueError):
        decode_content(truncated, "br", max_output_bytes=1 << 20)


def test_search_index_does_not_expand_a_compression_bomb() -> None:
    """Indexing runs on every capture, so it must stay within its budget
    even when the body is never opened and display decoding is off."""
    import tracemalloc

    from app.db import search_index

    wire = gzip.compress(b"A" * (64 * 1024 * 1024), mtime=0)
    headers = [("Content-Type", "text/plain"), ("Content-Encoding", "gzip")]
    tracemalloc.start()
    try:
        assert search_index._body_text(wire, headers) == ""
        assert tracemalloc.get_traced_memory()[1] < 24 * 1024 * 1024
    finally:
        tracemalloc.stop()
    small = gzip.compress(b"needle in the body", mtime=0)
    assert "needle" in search_index._body_text(small, headers)


def test_index_and_preview_never_dispatch_unrecognized_compression_to_python_codecs() -> None:
    import bz2

    from app.db.search_index import _body_text

    wire = bz2.compress(b"A" * (1024 * 1024))
    with mock.patch("app.content_encoding.encoding.decode") as fallback:
        _body_text(wire, [("Content-Encoding", "bz2")])
        with pytest.raises(ValueError, match="unsupported content coding"):
            decode_content_prefix(wire, "bz2", 128, input_complete=True)
        fallback.assert_not_called()


@pytest.mark.parametrize("size", [1_000, 100_000, 300_000, 2_000_000])
@pytest.mark.parametrize("quality", [1, 5, 11])
def test_large_brotli_bodies_are_decoded_completely(size: int, quality: int) -> None:
    import brotli

    body = (b"<p>some repeated page text</p>\n" * (size // 31 + 1))[:size]
    wire = brotli.compress(body, quality=quality)

    assert decode_content(wire, "br", max_output_bytes=8 * 1024 * 1024) == body
