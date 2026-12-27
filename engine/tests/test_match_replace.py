from __future__ import annotations

import gzip
import json

import pytest
from mitmproxy.test import tflow, tutils

from app.addons.match_replace import (
    SETTING,
    MatchReplaceAddon,
    MatchReplaceError,
    preview,
)
from app.db.store import FlowStore
from app.events import EventBroker
from app.response_history import AUTO_MODIFIED as RESPONSE_AUTO_MODIFIED, ORIGINAL as RESPONSE_ORIGINAL


@pytest.fixture()
def addon(tmp_path) -> MatchReplaceAddon:
    return MatchReplaceAddon(FlowStore(tmp_path / "test.sqlite"), EventBroker())


def test_new_projects_start_with_disabled_browser_emulation_presets(addon) -> None:
    assert [rule["name"] for rule in addon.state()] == [
        "Emulate Android",
        "Emulate Firefox",
        "Emulate Safari",
    ]
    assert all(not rule["enabled"] for rule in addon.state())

    flow = tflow.tflow(req=tutils.treq(), resp=False)
    flow.request.headers["User-Agent"] = "original"
    addon.request(flow)
    assert flow.request.headers["User-Agent"] == "original"


def test_saving_no_rules_does_not_restore_presets(addon) -> None:
    addon.replace_rules([])
    loaded = MatchReplaceAddon(addon.store, EventBroker())
    assert loaded.state() == []


def test_existing_saved_rules_receive_presets_only_once(tmp_path) -> None:
    store = FlowStore(tmp_path / "existing.sqlite")
    store.set_setting(
        SETTING,
        json.dumps(
            [
                {
                    "id": "custom",
                    "name": "Custom",
                    "match": "before",
                    "replace": "after",
                }
            ]
        ),
    )

    addon = MatchReplaceAddon(store, EventBroker())
    assert [rule["name"] for rule in addon.state()] == [
        "Custom",
        "Emulate Android",
        "Emulate Firefox",
        "Emulate Safari",
    ]
    reloaded = MatchReplaceAddon(store, EventBroker())
    assert [rule["name"] for rule in reloaded.state()] == [
        "Custom",
        "Emulate Android",
        "Emulate Firefox",
        "Emulate Safari",
    ]


def test_browser_emulation_preset_replaces_the_user_agent(addon) -> None:
    rules = addon.state()
    rules[0]["enabled"] = True
    addon.replace_rules(rules)

    flow = tflow.tflow(req=tutils.treq(), resp=False)
    flow.request.headers["User-Agent"] = "original"
    addon.request(flow)
    assert "Android 13" in flow.request.headers["User-Agent"]


def test_replaces_request_url_header_and_body(addon) -> None:
    addon.replace_rules(
        [
            {"id": "url", "phase": "request", "target": "url", "match": "/old", "replace": "/new"},
            {"id": "header", "phase": "request", "target": "headers", "match": "X-Old: one", "replace": "X-New: two"},
            {"id": "body", "phase": "request", "target": "body", "match": "secret", "replace": "public"},
        ]
    )
    flow = tflow.tflow(req=tutils.treq(path=b"/old", content=b"secret"), resp=False)
    flow.request.headers["X-Old"] = "one"
    addon.request(flow)
    assert flow.request.path == "/new"
    assert flow.request.headers["X-New"] == "two"
    assert "X-Old" not in flow.request.headers
    assert flow.request.content == b"public"


def test_response_regex_can_be_case_insensitive(addon) -> None:
    addon.replace_rules(
        [{"id": "r", "phase": "response", "target": "body", "match": "TOKEN-[0-9]+", "replace": "redacted", "regex": True, "case_sensitive": False}]
    )
    flow = tflow.tflow(resp=tutils.tresp(content=b"token-123"))
    addon.response(flow)
    assert flow.response.content == b"redacted"
    assert flow.metadata[RESPONSE_ORIGINAL]["body"] == b"token-123"
    assert flow.metadata[RESPONSE_AUTO_MODIFIED]["body"] == b"redacted"


def test_invalid_regex_is_rejected(addon) -> None:
    with pytest.raises(MatchReplaceError):
        addon.replace_rules(
            [{"id": "bad", "phase": "request", "target": "body", "match": "[", "replace": "", "regex": True}]
        )


def test_entire_request_rewrites_start_line_and_across_header_body(addon) -> None:
    addon.replace_rules(
        [
            {"id": "line", "phase": "request", "target": "message", "match": "GET /old HTTP/1.1", "replace": "POST /new HTTP/1.1"},
            {"id": "body", "phase": "request", "target": "message", "match": "X-Token: old\r\n\r\nsecret", "replace": "X-Token: new\r\n\r\npublic"},
        ]
    )
    flow = tflow.tflow(req=tutils.treq(path=b"/old", content=b"secret"), resp=False)
    flow.request.headers["X-Token"] = "old"
    addon.request(flow)
    assert flow.request.method == "POST"
    assert flow.request.path == "/new"
    assert flow.request.headers["X-Token"] == "new"
    assert flow.request.content == b"public"
    assert flow.request.headers["content-length"] == "6"


def test_entire_response_rewrites_status_and_body(addon) -> None:
    addon.replace_rules(
        [{"id": "whole", "phase": "response", "target": "message", "match": "200 OK", "replace": "404 Missing"},
         {"id": "body", "phase": "response", "target": "message", "match": "before", "replace": "after"}]
    )
    flow = tflow.tflow(resp=tutils.tresp(content=b"before"))
    addon.response(flow)
    assert flow.response.status_code == 404
    assert flow.response.reason == "Missing"
    assert flow.response.content == b"after"


def test_entire_message_skips_invalid_live_change_but_preview_reports_it(addon) -> None:
    rule = {"id": "bad", "phase": "request", "target": "message", "match": "GET /old", "replace": "broken"}
    addon.replace_rules([rule])
    flow = tflow.tflow(req=tutils.treq(path=b"/old", content=b"secret"), resp=False)
    addon.request(flow)
    assert flow.request.method == "GET"
    assert flow.request.path == "/old"
    with pytest.raises(MatchReplaceError, match="invalid request line"):
        preview("GET /old HTTP/1.1\r\nHost: example.com\r\n\r\n", "request", [rule])


def test_preview_uses_unsaved_rules_without_changing_other_phase() -> None:
    raw = "GET /old HTTP/1.1\r\nHost: example.com\r\n\r\nsecret"
    rules = [
        {"phase": "request", "target": "url", "match": "/old", "replace": "/new"},
        {"phase": "request", "target": "message", "match": "secret", "replace": "public"},
        {"phase": "response", "target": "message", "match": "secret", "replace": "wrong"},
    ]
    result = preview(raw, "request", rules)
    assert result.startswith("GET /new HTTP/1.1")
    assert result.endswith("\r\n\r\npublic")
    assert "wrong" not in result


def test_invalid_regex_replacement_is_rejected(addon) -> None:
    with pytest.raises(MatchReplaceError, match="invalid regular expression"):
        addon.replace_rules(
            [{"phase": "request", "target": "message", "match": "plain", "replace": r"\1", "regex": True}]
        )


def test_entire_message_preserves_binary_body_when_only_header_changes(addon) -> None:
    addon.replace_rules(
        [{"phase": "request", "target": "message", "match": "X-Old: one", "replace": "X-New: two"}]
    )
    flow = tflow.tflow(req=tutils.treq(content=b"\xff\x00"), resp=False)
    flow.request.headers["X-Old"] = "one"
    addon.request(flow)
    assert flow.request.headers["X-New"] == "two"
    assert flow.request.content == b"\xff\x00"


@pytest.mark.parametrize("target", ["body", "message"])
@pytest.mark.parametrize("coding", ["gzip", "bz2"])
def test_coded_body_rules_skip_oversized_or_unsupported_bodies(addon, monkeypatch, target, coding):
    import bz2

    monkeypatch.setattr("app.addons.match_replace.MAX_RULE_BODY_BYTES", 1024)
    addon.replace_rules([
        {"phase": "response", "target": target, "match": "secret", "replace": "public"},
        {"phase": "response", "target": "headers", "match": "before", "replace": "after"},
    ])
    flow = tflow.tflow(resp=True)
    data = b"secret" * 200
    wire = gzip.compress(data) if coding == "gzip" else bz2.compress(data)
    flow.response.headers["Content-Encoding"] = coding
    flow.response.headers["X-State"] = "before"
    flow.response.raw_content = wire
    addon.response(flow)
    assert flow.response.raw_content == wire
    assert flow.response.headers["X-State"] == "after"


def test_message_edit_preserves_all_gzip_members(addon):
    addon.replace_rules([{"target": "message", "match": "before", "replace": "after"}])
    wire = gzip.compress(b"before") + gzip.compress(b" tail")
    flow = tflow.tflow(req=tutils.treq(content=wire), resp=False)
    flow.request.headers["Content-Encoding"] = "gzip"
    addon.request(flow)
    assert gzip.decompress(flow.request.raw_content) == b"after tail"


def _request(host: str, **more):
    flow = tflow.tflow(req=tutils.treq(host="127.0.0.1", port=8000, path=b"/a?", **more), resp=False)
    flow.request.headers["Host"] = host
    return flow


def test_url_rule_leaves_other_requests_alone(addon) -> None:
    addon.replace_rules([{"target": "url", "match": "no-such-text", "replace": "x"}])
    flow = _request("admin.internal")
    before = flow.request.get_state()
    addon.request(flow)
    assert flow.request.get_state() == before


def test_url_rule_on_the_path_keeps_the_destination(addon) -> None:
    addon.replace_rules([{"target": "url", "match": "/a?", "replace": "/b?"}])
    flow = _request("admin.internal")
    addon.request(flow)
    assert (flow.request.host, flow.request.port, flow.request.path) == ("127.0.0.1", 8000, "/b?")
    assert flow.request.headers["Host"] == "admin.internal"


def test_url_rule_can_still_change_the_destination(addon) -> None:
    addon.replace_rules([{"target": "url", "match": "old.test", "replace": "new.test:81"}])
    flow = tflow.tflow(req=tutils.treq(host="old.test", port=80, path=b"/a"), resp=False)
    flow.request.headers["Host"] = "old.test"
    addon.request(flow)
    assert (flow.request.host, flow.request.port, flow.request.path) == ("new.test", 81, "/a")
    assert flow.request.headers["Host"] == "new.test:81"


@pytest.mark.parametrize("content", [
    b"\x89PNG\r\n\x1a\n\x00\xff http://a.test \xfe",
    "<p>한글 http://a.test</p>".encode() + b"\xff",
])
def test_body_rule_changes_only_the_match_in_a_binary_body(addon, content) -> None:
    addon.replace_rules([{"phase": "response", "target": "body", "match": "http://", "replace": "https://"}])
    flow = tflow.tflow(resp=tutils.tresp(content=content))
    addon.response(flow)
    assert flow.response.raw_content == content.replace(b"http://", b"https://")


def test_message_rule_keeps_the_charset_of_a_meta_tag(addon) -> None:
    page = '<meta charset="euc-kr">한글 before'
    addon.replace_rules([{"phase": "response", "target": "message", "match": "before", "replace": "after"}])
    flow = tflow.tflow(resp=tutils.tresp(content=page.encode("euc-kr")))
    flow.response.headers["Content-Type"] = "text/html"
    addon.response(flow)
    assert flow.response.raw_content == page.replace("before", "after").encode("euc-kr")


def test_message_rule_keeps_the_length_of_a_head_response(addon) -> None:
    addon.replace_rules([{"phase": "response", "target": "message", "match": "X-Old", "replace": "X-New"}])
    flow = tflow.tflow(resp=tutils.tresp(content=b""))
    flow.response.headers["X-Old"] = "1"
    flow.response.headers["Content-Length"] = "5000"
    addon.response(flow)
    assert flow.response.headers["X-New"] == "1"
    assert flow.response.headers["Content-Length"] == "5000"


@pytest.mark.parametrize(("content_type", "content", "expected"), [
    ("text/html; charset=euc-kr", "한글 before".encode(), "한글 새".encode()),
    ("text/html; charset=euc-kr", "한글 before".encode("euc-kr"), "한글 새".encode("euc-kr")),
    ("image/png", b"\x89\xff before", b"\x89\xff " + "새".encode()),
])
def test_body_rules_write_the_charset_the_body_really_uses(
    addon, content_type, content, expected
) -> None:
    addon.replace_rules([{"phase": "response", "target": "body", "match": "before", "replace": "새"}])
    flow = tflow.tflow(resp=tutils.tresp(content=content))
    flow.response.headers["Content-Type"] = content_type
    addon.response(flow)
    assert flow.response.raw_content == expected


@pytest.mark.parametrize("content", [
    b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nhi\n\r\n--b--\r\n',
    b"\x89PNG\r\n\x1a\n\x00\xff",
])
def test_message_rule_on_a_header_keeps_body_line_endings(addon, content) -> None:
    addon.replace_rules([{"target": "message", "match": "X-Old", "replace": "X-New"}])
    flow = tflow.tflow(req=tutils.treq(content=content), resp=False)
    flow.request.headers["X-Old"] = "1"
    addon.request(flow)
    assert flow.request.headers["X-New"] == "1"
    assert flow.request.raw_content == content
