"""Plugins drive the window only through declared ui.* permissions."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from app.addons.plugins import PluginManager
from app.db.store import FlowStore
from app.events import EventBroker
from app.mcp import build_server
from app.plugin_packages import PluginPackageManager
from app.plugin_registry import ContributionRegistry
from app.plugin_samples import bundled_sample_archive
from app.ui_bridge import UiBridge, UiBridgeError
from lanius_sdk import Image, PluginApiError

from .test_api import client  # noqa: F401 - fixture

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


@contextlib.asynccontextmanager
async def fake_window(bridge: UiBridge, answer=None):
    """Answer ui.request events the way the desktop UI does."""

    seen: list[dict] = []

    async def serve(queue: asyncio.Queue) -> None:
        while True:
            event = await queue.get()
            if event["type"] != "ui.request":
                continue
            seen.append(event["data"])
            result = answer(event["data"]) if answer else (
                {"ok": True, "png": PNG} if event["data"]["action"] == "capture" else {"ok": True}
            )
            bridge.resolve(event["data"]["id"], result)

    async with bridge.broker.stream() as queue:
        task = asyncio.create_task(serve(queue))
        try:
            yield seen
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@pytest.mark.asyncio
async def test_bridge_requires_a_connected_window() -> None:
    bridge = UiBridge(EventBroker())
    with pytest.raises(UiBridgeError, match="not open"):
        await bridge.request("capture", {}, owner="acme.demo")


@pytest.mark.asyncio
async def test_bridge_reports_refusals_and_timeouts() -> None:
    bridge = UiBridge(EventBroker())
    async with fake_window(bridge, lambda _data: {"ok": False, "error": "needs the desktop app"}):
        with pytest.raises(UiBridgeError, match="needs the desktop app"):
            await bridge.request("capture", {}, owner="acme.demo")
    async with bridge.broker.stream():
        with pytest.raises(UiBridgeError, match="did not respond"):
            await bridge.request("capture", {}, owner="acme.demo", timeout=0.01)
    assert not bridge._pending


@pytest.mark.asyncio
async def test_ui_calls_need_their_manifest_permission() -> None:
    registry = ContributionRegistry(None)
    bridge = UiBridge(EventBroker())
    registry.ui_request = bridge.request
    undeclared = registry.context("acme.undeclared")
    with pytest.raises(PluginApiError, match="ui.capture"):
        await undeclared.ui.capture()
    with pytest.raises(PluginApiError, match="ui.navigate"):
        await undeclared.ui.navigate("replay")

    declared = registry.context("acme.declared", permissions=["ui.navigate", "ui.capture"])
    with pytest.raises(PluginApiError, match="tab must be one of"):
        await declared.ui.navigate("settings")  # type: ignore[arg-type]
    async with fake_window(bridge) as seen:
        await declared.ui.navigate("history")
        image = await declared.ui.capture()
    assert image == Image(PNG, "image/png")
    assert [(item["action"], item["plugin"]) for item in seen] == [
        ("navigate", "acme.declared"), ("capture", "acme.declared"),
    ]
    assert seen[0]["tab"] == "history"

    registry.plugins_suspended = lambda: True
    with pytest.raises(PluginApiError, match="suspended"):
        await declared.ui.capture()


@pytest.mark.asyncio
async def test_screenshot_sample_returns_and_saves_the_capture(tmp_path) -> None:
    packages = PluginPackageManager(tmp_path / "plugins")
    packages.install(bundled_sample_archive("lanius.screenshot"))
    store = FlowStore(tmp_path / "shots.sqlite")
    broker = EventBroker()
    manager = PluginManager(tmp_path / "plugins", store=store, packages=packages)
    bridge = UiBridge(broker)
    manager.registry.ui_request = bridge.request
    manager.discover()
    manager.enable("lanius.screenshot")
    server = build_server(store, SimpleNamespace(plugins=manager, broker=None))
    try:
        tools = {tool.name: tool for tool in await server.list_tools()}
        assert tools["lanius.screenshot.capture"].output_schema is None
        async with fake_window(bridge) as seen:
            opened = await server.call_tool("lanius.screenshot.navigate", {"tab": "replay"})
            first = await server.call_tool("lanius.screenshot.capture", {"path": str(tmp_path / "out")})
            second = await server.call_tool(
                "lanius.screenshot.capture", {"path": str(tmp_path / "shot.png")},
            )
            again = await server.call_tool(
                "lanius.screenshot.capture", {"path": str(tmp_path / "shot.png")},
            )
            with pytest.raises(ToolError, match="absolute"):
                await server.call_tool("lanius.screenshot.capture", {"path": "relative.png"})
        assert json.loads(opened.content[0].text) == {"tab": "replay"}
        assert [item["action"] for item in seen] == ["navigate"] + ["capture"] * 3

        image, details = first.content
        assert image.type == "image" and image.mime_type == "image/png"
        assert base64.b64decode(image.data) == PNG
        saved = json.loads(details.text)
        assert saved["path"].startswith(str(tmp_path / "out"))
        assert (tmp_path / "out").joinpath(saved["path"].rsplit("/", 1)[1]).read_bytes() == PNG

        assert json.loads(second.content[1].text)["path"] == str(tmp_path / "shot.png")
        assert json.loads(again.content[1].text)["path"] == str(tmp_path / "shot-2.png")
    finally:
        await server.close_plugin_tools()
        manager.disable("lanius.screenshot")
        store.close()


def test_ui_answer_endpoint_accepts_png_or_json(client) -> None:  # noqa: F811
    bridge = client.app.state.engine.ui
    loop = asyncio.new_event_loop()
    try:
        capture = loop.create_future()
        bridge._pending["capture"] = capture
        response = client.post(
            "/api/ui/requests/capture", content=PNG, headers={"Content-Type": "image/png"},
        )
        assert response.status_code == 200
        assert capture.result() == {"ok": True, "png": PNG}

        refused = loop.create_future()
        bridge._pending["refused"] = refused
        assert client.post(
            "/api/ui/requests/refused", json={"ok": False, "error": "desktop only"},
        ).status_code == 200
        assert refused.result() == {"ok": False, "error": "desktop only"}

        bridge._pending["fake"] = loop.create_future()
        assert client.post(
            "/api/ui/requests/fake", content=b"GIF89a", headers={"Content-Type": "image/png"},
        ).status_code == 422
        assert client.post("/api/ui/requests/missing", json={"ok": True}).status_code == 404
    finally:
        bridge._pending.clear()
        loop.close()
