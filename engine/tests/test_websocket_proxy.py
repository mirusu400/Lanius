from __future__ import annotations

import asyncio

import pytest
from mitmproxy.test import tflow
from mitmproxy.websocket import WebSocketMessage

from app.addons.websocket_proxy import WebSocketProxyAddon, WebSocketProxyError
from app.events import EventBroker
from app.db.store import FlowStore


def websocket_flow():
    flow = tflow.twebsocketflow(messages=False)
    assert flow.websocket is not None
    return flow


@pytest.mark.asyncio
async def test_intercept_edit_and_forward() -> None:
    addon = WebSocketProxyAddon(EventBroker())
    addon.set_rules(enabled=True)
    flow = websocket_flow()
    message = WebSocketMessage(1, True, b"before")
    flow.websocket.messages.append(message)
    task = asyncio.create_task(addon.websocket_message(flow))
    await asyncio.sleep(0)
    [message_id] = addon.paused
    addon.forward(message_id, "after")
    await asyncio.wait_for(task, 1)
    assert message.content == b"after"
    assert addon.paused == {}


@pytest.mark.asyncio
async def test_intercept_drop() -> None:
    addon = WebSocketProxyAddon(EventBroker())
    addon.set_rules(enabled=True)
    flow = websocket_flow()
    message = WebSocketMessage(1, False, b"drop me")
    flow.websocket.messages.append(message)
    task = asyncio.create_task(addon.websocket_message(flow))
    await asyncio.sleep(0)
    addon.drop(next(iter(addon.paused)))
    await task
    assert message.dropped is True


def test_repeat_injects_into_active_connection() -> None:
    calls = []

    class Commands:
        def call(self, *args):
            calls.append(args)

    class Master:
        commands = Commands()

    addon = WebSocketProxyAddon(EventBroker())
    addon.attach(Master())
    flow = websocket_flow()
    addon.websocket_start(flow)
    addon.repeat(flow.id, to_client=False, content="again")
    assert calls[0][0] == "inject.websocket"
    assert calls[0][2] is False
    assert calls[0][3] == b"again"


def test_repeat_closed_connection_is_rejected() -> None:
    addon = WebSocketProxyAddon(EventBroker())
    with pytest.raises(WebSocketProxyError):
        addon.repeat("missing", to_client=False, content="x")


@pytest.mark.asyncio
async def test_message_bytes_and_pages_survive_restart(tmp_path) -> None:
    path = tmp_path / "websocket.sqlite"
    store = FlowStore(path)
    addon = WebSocketProxyAddon(EventBroker(), store=store)
    flow = websocket_flow()
    raw = b"\xff\x00binary"
    flow.websocket.messages.append(WebSocketMessage(2, True, raw))
    await addon.websocket_message(flow)
    first = store.page_websocket_messages(limit=1)
    assert first["items"][0]["size"] == len(raw)
    assert store.get_websocket_message_bytes(first["items"][0]["id"]) == raw
    store.close()

    reopened = FlowStore(path)
    assert reopened.page_websocket_messages()["items"][0]["size"] == len(raw)
    assert reopened.get_websocket_message_bytes(first["items"][0]["id"]) == raw
    reopened.clear_websocket_messages()
    assert reopened.page_websocket_messages()["items"] == []
    reopened.close()


@pytest.mark.asyncio
async def test_live_mitmproxy_flow_is_bounded_after_persisting_frames(tmp_path) -> None:
    store = FlowStore(tmp_path / "bounded.sqlite")
    addon = WebSocketProxyAddon(EventBroker(), store=store, flow_history_limit=2)
    flow = websocket_flow()
    for i in range(5):
        flow.websocket.messages.append(WebSocketMessage(1, True, f"frame-{i}".encode()))
        await addon.websocket_message(flow)
    assert len(flow.websocket.messages) == 2
    assert len(addon.messages) == 0
    assert [item["content"] for item in store.page_websocket_messages()["items"]] == [
        f"frame-{i}" for i in range(4, -1, -1)
    ]
    store.close()


def test_websocket_history_pages_beyond_old_memory_limit(tmp_path) -> None:
    store = FlowStore(tmp_path / "many.sqlite")
    for i in range(2005):
        store.append_websocket_message({
            "id": str(i), "connection_id": "c", "host": "example.com", "path": "/ws",
            "from_client": True, "is_text": True, "timestamp": float(i),
            "injected": False, "dropped": False, "paused": False,
        }, f"message {i}".encode())
    before = None
    seen = []
    while True:
        page = store.page_websocket_messages(limit=200, before=before)
        seen.extend(item["id"] for item in page["items"])
        if not page["has_more"]:
            break
        before = page["next_before"]
    assert len(seen) == 2005
    assert seen[0] == "2004" and seen[-1] == "0"
    matches = store.page_websocket_messages(limit=1, query="MESSAGE 12")
    assert matches["items"][0]["id"] == "1299"
    older = store.page_websocket_messages(limit=1, query="MESSAGE 12", before=matches["next_before"])
    assert older["items"][0]["id"] == "1298"
    assert store.page_websocket_messages(query="%")["items"] == []
    store.close()


@pytest.mark.asyncio
async def test_protocol_and_malformed_text_survive_history_search(tmp_path):
    store = FlowStore(tmp_path / "protocol.sqlite")
    try:
        addon = WebSocketProxyAddon(EventBroker(), store=store)
        flow = websocket_flow()
        flow.request.headers["Sec-WebSocket-Protocol"] = "other, graphql-transport-ws"
        flow.response.headers["Sec-WebSocket-Protocol"] = "graphql-transport-ws"
        flow.websocket.messages.append(WebSocketMessage(1, True, b"\xff\x00"))
        await addon.websocket_message(flow)
        [record] = store.page_websocket_messages(query="GraphQL")["items"]
        assert record["protocol"] == "graphql-transport-ws"
        assert (record["encoding"], record["content"], record["is_text"]) == ("base64", "/wA=", True)
    finally:
        store.close()


@pytest.mark.parametrize(("path", "first", "expected"), [
    ("/ws?transport=websocket&EIO=4", b'42["chat",1]', "Socket.IO"),
    ("/ws?transport=websocket&EIO=4", b'2', "Engine.IO"),
    ("/ws", b'{"protocol":"json","version":1}\x1e', "SignalR/json"),
    ("/ws", b'{"event":"pusher:connection_established"}', "Pusher Channels"),
    ("/ws", b'["1","2","room","phx_join",{}]', "Phoenix Channels"),
    ("/ws", b'STOMP\naccept-version:1.2\n\n\x00', "STOMP"),
    ("/ws", b'42["chat",1]', None),
])
def test_handshake_detection_persists_for_connection(path, first, expected):
    flow = websocket_flow()
    flow.request.path = path
    for content in (first, b"{}"):
        record = WebSocketProxyAddon._message(flow, "m", WebSocketMessage(1, True, content), paused=False)
        assert record["protocol"] == expected


async def test_scope_restriction_applies_to_each_websocket_frame(tmp_path):
    from app.config import Settings
    from app.proxy import ProxyEngine

    settings = Settings(data_dir=tmp_path, confdir=tmp_path / "mitm")
    store = FlowStore(settings.db_path)
    broker = EventBroker()
    engine = ProxyEngine(settings, store, broker)
    flow = websocket_flow()
    addon = engine.websockets
    try:
        engine.scope.add_rule(kind="exclude", host=flow.request.pretty_host)
        queue = broker.subscribe()
        addon.websocket_start(flow)
        excluded = WebSocketMessage(1, False, b"excluded payload")
        flow.websocket.messages.append(excluded)
        await addon.websocket_message(flow)
        assert not excluded.dropped
        assert queue.empty()
        assert addon.state()["connections"] == []
        assert store.page_websocket_messages()["items"] == []

        engine.scope.set_restrict_capture(False)
        flow.websocket.messages.append(WebSocketMessage(1, True, b"allowed"))
        await addon.websocket_message(flow)
        engine.scope.set_restrict_capture(True)
        flow.websocket.messages.append(WebSocketMessage(1, True, b"excluded again"))
        await addon.websocket_message(flow)
        addon.websocket_end(flow)
        assert [row["content"] for row in store.page_websocket_messages()["items"]] == ["allowed"]
    finally:
        store.close()


@pytest.mark.parametrize("action", ["disable", "drop", "disconnect"])
async def test_release_while_frame_is_being_saved(tmp_path, monkeypatch, action):
    import threading

    store = FlowStore(tmp_path / "held.sqlite")
    addon = WebSocketProxyAddon(EventBroker(), store=store)
    flow = websocket_flow()
    flow.websocket.messages.append(WebSocketMessage(1, True, b"held"))
    addon.set_rules(enabled=True)
    started, release = threading.Event(), threading.Event()
    append = store.append_websocket_message

    def slow_append(item, content):
        started.set()
        assert release.wait(timeout=5)
        return append(item, content)

    monkeypatch.setattr(store, "append_websocket_message", slow_append)
    task = asyncio.create_task(addon.websocket_message(flow))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        if action == "disable":
            addon.set_rules(enabled=False)
        elif action == "drop":
            addon.drop_all()
        else:
            addon.websocket_end(flow)
    finally:
        release.set()
    try:
        await asyncio.wait_for(task, 3)
        [row] = store.page_websocket_messages()["items"]
        assert not addon.paused and not row["paused"]
        assert row["dropped"] == (action != "disable")
    finally:
        store.close()
