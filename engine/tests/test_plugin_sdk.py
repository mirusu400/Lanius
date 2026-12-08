"""Stable plugin SDK and owned contribution tests."""

from __future__ import annotations

import asyncio
import socket
import textwrap

import pytest

from app.addons import codecs
from app.addons.plugins import PluginError, PluginManager
from app.api.server import create_app
from app.config import Settings
from app.db.store import FlowRecord, FlowStore
from app.plugin_registry import ContributionRegistry, message_view_input
from fastapi.testclient import TestClient
from lanius_sdk import PluginApiError


class FakeAddons:
    def __init__(self) -> None:
        self.items: list[object] = []

    def add(self, obj: object) -> None:
        self.items.append(obj)

    def remove(self, obj: object) -> None:
        self.items.remove(obj)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


SDK_PLUGIN = textwrap.dedent(
    '''
    from lanius_sdk import SettingDefinition

    DESCRIPTION = "SDK contributions"

    def activate(context):
        context.log.info("SDK plugin activated")
        context.actions.register(
            "inspect", "Inspect", lambda payload: {
                "seen": payload.get("flow_id") or payload.get("target", {}).get("host")
            },
            locations=("flow", "history", "target"),
        )
        context.codecs.register(
            "inspect", "Brackets",
            encode=lambda value: f"[{value}]",
            decode=lambda value: value.removeprefix("[").removesuffix("]"),
        )
        context.payloads.register_generator(
            "sequence", "Sequence",
            lambda options: (str(index) for index in range(options.get("count", 2))),
        )
        context.payloads.register_processor(
            "prefix", "Prefix",
            lambda value, options: options.get("prefix", "") + value,
        )
        context.message_views.register(
            "reversed", "Reversed",
            lambda message: message["body"][::-1] if message["body"] else None,
            apply=lambda text, message: message["raw"][: len(message["raw"]) - len(message["body"])] + text[::-1],
        )
        context.message_views.register(
            "status", "Status", lambda message: message["start_line"],
            sides=("response",),
        )
        context.settings.define(
            SettingDefinition("enabled", "Enabled", kind="boolean", default=True),
            SettingDefinition(
                "tone", "Tone", kind="enum", default="quiet",
                choices=("quiet", "loud"), scope="user",
            ),
        )
        context.storage.set("activation_count", context.storage.get("activation_count", 0) + 1)
    '''
)


@pytest.fixture()
def sdk_manager(tmp_path):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "sdk.py").write_text(SDK_PLUGIN)
    store = FlowStore(tmp_path / "project.sqlite")
    manager = PluginManager(
        plugin_dir,
        store,
        addons=FakeAddons(),
        user_values_path=tmp_path / "user-values.json",
    )
    manager.discover()
    yield manager
    manager.disable("sdk") if manager.get("sdk").loaded else None
    store.close()


@pytest.mark.asyncio
async def test_sdk_plugin_registers_and_invokes_contributions(sdk_manager) -> None:
    plugin = sdk_manager.enable("sdk")

    assert plugin.loaded is True
    assert plugin.objects == []
    assert plugin.as_dict()["sdk_api_version"] == "1.8"
    assert plugin.as_dict()["contributions"] == {
        "actions": 1,
        "codecs": 1,
        "message_views": 2,
        "payload_generators": 1,
        "payload_processors": 1,
        "settings": 2,
        "passive_scanners": 0,
        "active_scanners": 0,
        "mcp_tools": 0,
    }
    assert await sdk_manager.registry.invoke_action(
        "sdk.inspect", {"location": "flow", "flow_id": "f-1"}
    ) == {"seen": "f-1"}
    assert await sdk_manager.registry.invoke_action(
        "sdk.inspect", {
            "location": "target",
            "target": {"scheme": "https", "host": "example.test", "port": 443},
        },
    ) == {"seen": "example.test"}
    assert await sdk_manager.registry.generate_payloads(
        "sdk.sequence", {"count": 3}
    ) == ["0", "1", "2"]
    assert await sdk_manager.registry.process_payload(
        "sdk.prefix", "value", {"prefix": "pre-"}
    ) == "pre-value"
    assert codecs.transform("value", "sdk.inspect", "encode") == "[value]"
    diagnostics = sdk_manager.registry.diagnostics("sdk")
    matching = [
        item for item in diagnostics["contributions"] if item["id"] == "sdk.inspect"
    ]
    assert {item["kind"] for item in matching} == {"actions", "codecs"}
    action = next(item for item in matching if item["kind"] == "actions")
    assert action["calls"] == 2
    assert action["errors"] == 0
    assert diagnostics["logs"][-1]["message"] == "SDK plugin activated"


@pytest.mark.asyncio
async def test_suspended_manager_refuses_every_sdk_execution_path(sdk_manager) -> None:
    sdk_manager.enable("sdk")
    sdk_manager.registry.register(
        "sdk",
        "passive_scanners",
        "audit",
        {"title": "Audit"},
        lambda _snapshot: None,
    )
    sdk_manager.lockdown_enabled = lambda: True

    with pytest.raises(PluginApiError, match="execution is suspended"):
        await sdk_manager.registry.invoke_action(
            "sdk.inspect", {"location": "flow", "flow_id": "f-1"}
        )
    with pytest.raises(PluginApiError, match="execution is suspended"):
        await sdk_manager.registry.generate_payloads("sdk.sequence", {"count": 1})
    with pytest.raises(PluginApiError, match="execution is suspended"):
        await sdk_manager.registry.process_payload("sdk.prefix", "value", {})
    with pytest.raises(PluginApiError, match="execution is suspended"):
        codecs.transform("value", "sdk.inspect", "encode")
    with pytest.raises(PluginApiError, match="execution is suspended"):
        await sdk_manager.registry.render_message_view("sdk.reversed", {
            "side": "request", "location": "history", "raw": "GET / HTTP/1.1\r\n\r\nabc",
        })
    assert sdk_manager.registry.scan_handlers("passive_scanners") == []


@pytest.mark.asyncio
async def test_queued_sync_action_rechecks_suspension_on_the_worker(
    sdk_manager, monkeypatch
) -> None:
    sdk_manager.enable("sdk")
    called: list[bool] = []
    sdk_manager.registry.register(
        "sdk",
        "actions",
        "queued",
        {"locations": ["global"]},
        lambda _payload: called.append(True),
    )

    async def suspend_before_worker(function, *args):
        sdk_manager.lockdown_enabled = lambda: True
        return function(*args)

    monkeypatch.setattr(asyncio, "to_thread", suspend_before_worker)
    with pytest.raises(PluginApiError, match="execution is suspended"):
        await sdk_manager.registry.invoke_action(
            "sdk.queued", {"location": "global"}
        )
    assert called == []


@pytest.mark.asyncio
async def test_managed_task_does_not_start_after_suspension() -> None:
    registry = ContributionRegistry(None)
    suspended = False
    registry.plugins_suspended = lambda: suspended
    context = registry.context("sdk")
    called: list[bool] = []

    async def worker() -> None:
        called.append(True)

    context.tasks.create(worker(), name="queued-worker")
    task = next(iter(registry._tasks["sdk"]))
    suspended = True
    await asyncio.gather(task, return_exceptions=True)

    assert called == []
    assert isinstance(task.exception(), PluginApiError)
    await registry.dispose_owner_async("sdk")


@pytest.mark.asyncio
async def test_message_views_render_and_apply_edits(sdk_manager) -> None:
    sdk_manager.enable("sdk")
    registry = sdk_manager.registry
    raw = "POST /e2e HTTP/1.1\r\nHost: example.test\r\nX-Key: a:b\r\n\r\ncba"
    message = {"side": "request", "location": "replay", "raw": raw, "flow_id": "f-1"}

    assert await registry.render_message_view("sdk.reversed", message) == "abc"
    assert await registry.apply_message_view("sdk.reversed", "xyz", message) == (
        "POST /e2e HTTP/1.1\r\nHost: example.test\r\nX-Key: a:b\r\n\r\nzyx"
    )
    # A view that does not apply to a message says so with None.
    assert await registry.render_message_view(
        "sdk.reversed", {**message, "raw": "GET / HTTP/1.1\n\n"}
    ) is None

    views = {item["id"]: item for item in registry.list("message_views")["message_views"]}
    assert views["sdk.reversed"]["editable"] is True
    assert views["sdk.reversed"]["sides"] == ["request", "response"]
    assert views["sdk.status"] == {
        "id": "sdk.status", "plugin": "sdk", "title": "Status",
        "description": None, "sides": ["response"], "editable": False,
    }

    with pytest.raises(PluginApiError, match="does not handle requests"):
        await registry.render_message_view("sdk.status", message)
    with pytest.raises(PluginApiError, match="read-only"):
        await registry.apply_message_view(
            "sdk.status", "x", {**message, "side": "response"}
        )
    with pytest.raises(PluginApiError, match="location"):
        await registry.render_message_view("sdk.reversed", {**message, "location": "x"})


def test_message_view_input_splits_headers_and_body() -> None:
    parsed = message_view_input({
        "side": "response", "location": "history",
        "raw": "HTTP/1.1 200 OK\nContent-Type: text/plain\n\nline\r\n\r\nmore",
        "body_truncated": True,
    })
    assert parsed["start_line"] == "HTTP/1.1 200 OK"
    assert parsed["headers"] == [["Content-Type", "text/plain"]]
    assert parsed["body"] == "line\r\n\r\nmore"
    assert parsed["body_truncated"] is True
    assert parsed["editable"] is False


@pytest.mark.asyncio
async def test_message_view_registration_is_validated(tmp_path) -> None:
    registry = ContributionRegistry(None)
    context = registry.context("views")
    with pytest.raises(PluginApiError, match="sides"):
        context.message_views.register("bad", "Bad", lambda m: "", sides=("body",))
    with pytest.raises(PluginApiError, match="sides"):
        context.message_views.register("bad", "Bad", lambda m: "", sides="request")
    with pytest.raises(PluginApiError, match="title and render"):
        context.message_views.register("bad", " ", lambda m: "")
    context.message_views.register("bytes", "Bytes", lambda m: b"nope")
    with pytest.raises(PluginApiError, match="must return a string"):
        await registry.render_message_view("views.bytes", {
            "side": "request", "location": "history", "raw": "GET / HTTP/1.1\r\n\r\n",
        })
    assert registry.diagnostics("views")["contributions"][0]["errors"] == 1


def test_sdk_settings_and_storage_persist_across_reload(sdk_manager) -> None:
    sdk_manager.enable("sdk")
    registry = sdk_manager.registry
    assert registry.settings("sdk")["values"] == {
        "enabled": True,
        "tone": "quiet",
    }
    registry.set_setting("sdk", "enabled", False)
    registry.set_setting("sdk", "tone", "loud")
    with pytest.raises(PluginApiError, match="invalid value"):
        registry.set_setting("sdk", "tone", "invalid")

    sdk_manager.reload("sdk")
    assert registry.settings("sdk")["values"] == {
        "enabled": False,
        "tone": "loud",
    }
    context = registry.context("sdk")
    assert context.storage.get("activation_count") == 2


def test_disabling_sdk_plugin_removes_every_contribution(sdk_manager) -> None:
    sdk_manager.enable("sdk")
    sdk_manager.disable("sdk")

    assert all(not values for values in sdk_manager.registry.list().values())
    with pytest.raises(codecs.CodecError, match="unknown codec"):
        codecs.transform("value", "sdk.inspect", "encode")


def test_sdk_resources_are_read_only_and_path_bounded(tmp_path) -> None:
    resources = tmp_path / "resources"
    (resources / "payloads").mkdir(parents=True)
    (resources / "payloads" / "names.txt").write_bytes(b"admin\nroot\n")
    registry = ContributionRegistry(None)
    context = registry.context("sdk", resources)

    assert context.resources.list() == ("payloads/names.txt",)
    assert context.resources.list("payloads") == ("payloads/names.txt",)
    assert context.resources.read_text("payloads/names.txt") == "admin\nroot\n"
    with pytest.raises(PluginApiError, match="stay inside"):
        context.resources.read_text("../secret")
    registry.dispose_owner("sdk")


def test_sdk_flow_pages_are_bounded_and_apply_project_scope(tmp_path) -> None:
    store = FlowStore(tmp_path / "project.sqlite")
    store.upsert(FlowRecord(
        id="inside", scheme="https", host="inside.test", port=443,
        path="/account", query="token=abc", request_body=b"request-body",
        response_body=b"response-body", status_code=200,
    ))
    store.upsert(FlowRecord(
        id="outside", scheme="https", host="outside.test", port=443,
        path="/", status_code=200,
    ))
    registry = ContributionRegistry(
        store, scope_predicate=lambda _scheme, host, _port, _path: host == "inside.test",
    )
    context = registry.context("reader")

    page = context.flows.page(body_limit=4)
    assert [item["flow_id"] for item in page["items"]] == ["inside"]
    assert page["items"][0]["request_body"] == "requ"
    assert len(context.flows.page(in_scope_only=False)["items"]) == 2
    with pytest.raises(PluginApiError, match="page limit"):
        context.flows.page(limit=101)
    store.close()


def test_failed_activation_rolls_back_partial_contributions(tmp_path) -> None:
    (tmp_path / "broken.py").write_text(
        textwrap.dedent(
            '''
            def activate(context):
                context.actions.register("partial", "Partial", lambda payload: None)
                raise RuntimeError("activation failed")
            '''
        )
    )
    manager = PluginManager(tmp_path, addons=FakeAddons())
    manager.discover()

    with pytest.raises(PluginError, match="activation failed"):
        manager.enable("broken")
    assert all(not values for values in manager.registry.list().values())


@pytest.mark.asyncio
async def test_plugin_tasks_are_cancelled_on_disable(tmp_path) -> None:
    (tmp_path / "worker.py").write_text(
        textwrap.dedent(
            '''
            import asyncio

            async def worker():
                await asyncio.Event().wait()

            def activate(context):
                context.tasks.create(worker(), name="sdk-worker")
            '''
        )
    )
    manager = PluginManager(tmp_path, addons=FakeAddons())
    manager.discover()
    await manager.enable_async("worker")
    task = next(task for task in asyncio.all_tasks() if task.get_name() == "sdk-worker")

    await manager.disable_async("worker")

    assert task.cancelled()


def test_sdk_contributions_are_available_through_the_api(tmp_path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "sdk.py").write_text(SDK_PLUGIN)
    settings = Settings(
        proxy_port=free_port(),
        api_port=free_port(),
        data_dir=tmp_path,
        db_path=tmp_path / "api.sqlite",
        confdir=tmp_path / "mitm",
        plugins_dir=plugin_dir,
    )

    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        assert client.post("/api/plugins/sdk/enable").status_code == 200
        catalogue = client.get("/api/plugin-contributions").json()
        assert catalogue["actions"][0]["id"] == "sdk.inspect"

        invoked = client.post(
            "/api/plugin-actions/sdk.inspect/invoke",
            json={"context": {"location": "flow", "flow_id": "flow-9"}},
        )
        assert invoked.json() == {"result": {"seen": "flow-9"}}

        diagnostics = client.get("/api/plugins/sdk/diagnostics")
        assert diagnostics.status_code == 200
        assert diagnostics.json()["logs"][-1]["message"] == "SDK plugin activated"
        reset = client.post("/api/plugins/sdk/diagnostics/reset")
        assert reset.json()["logs"][-1]["message"] == "SDK plugin activated"

        catalogue = client.get("/api/plugin-contributions").json()
        assert {view["id"] for view in catalogue["message_views"]} == {
            "sdk.reversed", "sdk.status",
        }
        message = {"side": "request", "location": "replay", "raw": "GET / HTTP/1.1\r\n\r\ncba"}
        rendered = client.post(
            "/api/plugin-message-views/sdk.reversed/render", json={"message": message}
        )
        assert rendered.json() == {"text": "abc"}
        applied = client.post(
            "/api/plugin-message-views/sdk.reversed/apply",
            json={"text": "xy", "message": message},
        )
        assert applied.json() == {"raw": "GET / HTTP/1.1\r\n\r\nyx"}
        assert client.post(
            "/api/plugin-message-views/sdk.missing/render", json={"message": message}
        ).status_code == 404
        assert client.post(
            "/api/plugin-message-views/sdk.status/apply",
            json={"text": "x", "message": {**message, "side": "response"}},
        ).status_code == 400

        generated = client.post(
            "/api/plugin-payload-generators/sdk.sequence/generate",
            json={"options": {"count": 3}},
        )
        assert generated.json() == {"values": ["0", "1", "2"], "count": 3}

        updated = client.patch(
            "/api/plugins/sdk/settings", json={"values": {"enabled": False}}
        )
        assert updated.json()["values"]["enabled"] is False


def test_plugin_log_api_pages_and_clears_logs_without_resetting_health(tmp_path) -> None:
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "sdk.py").write_text(SDK_PLUGIN)
    settings = Settings(
        proxy_port=free_port(),
        api_port=free_port(),
        data_dir=tmp_path,
        db_path=tmp_path / "logs.sqlite",
        confdir=tmp_path / "mitm",
        plugins_dir=plugin_dir,
    )

    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        assert client.post("/api/plugins/sdk/enable").status_code == 200
        assert client.post(
            "/api/plugin-actions/sdk.inspect/invoke",
            json={"context": {"location": "flow", "flow_id": "f-1"}},
        ).status_code == 200
        page = client.get("/api/plugins/sdk/logs").json()
        assert page["count"] == 1
        assert page["items"][0]["source"] == "sdk"
        assert page["items"][0]["plugin"] == "sdk"
        cursor = page["next_sequence"]
        assert client.get(
            "/api/plugins/sdk/logs", params={"after": cursor}
        ).json()["items"] == []

        cleared = client.delete("/api/plugins/sdk/logs").json()
        assert cleared["items"] == []
        diagnostics = client.get("/api/plugins/sdk/diagnostics").json()
        inspect = next(item for item in diagnostics["contributions"] if item["id"] == "sdk.inspect")
        assert inspect["calls"] == 1


def test_dotted_plugin_ids_cannot_collide_with_each_other(tmp_path) -> None:
    from lanius_sdk import PluginApiError

    registry = ContributionRegistry(None, tmp_path / "user-values.json")
    with pytest.raises(PluginApiError, match="dashes or underscores"):
        registry.register("acme", "actions", "demo.hello", {}, lambda payload: None)

    registry.set_storage("acme", "demo.token", "outer", "user")
    assert registry.get_storage("acme.demo", "token", None, "user") is None
    registry.set_storage("acme.demo", "token", "inner", "user")
    assert registry.get_storage("acme", "demo.token", None, "user") == "outer"

    registry.register("acme", "actions", "hello", {}, lambda payload: None)
    registry.register("acme.demo", "actions", "hello", {}, lambda payload: None)
    assert [item["id"] for item in registry.diagnostics("acme")["contributions"]] == [
        "acme.hello"
    ]
    registry.reset_diagnostics("acme")
    assert [
        item["id"] for item in registry.diagnostics("acme.demo")["contributions"]
    ] == ["acme.demo.hello"]


def test_exchange_snapshots_are_exact_bounded_and_scope_checked(tmp_path):
    import base64
    store = FlowStore(tmp_path / 'snapshot.sqlite')
    raw = b'\x00\xff' * 40000
    store.upsert(FlowRecord(id='binary', scheme='https', host='inside.test', port=443,
                           path='/', request_body=raw, response_headers=[], response_body=b''))
    registry = ContributionRegistry(store, scope_predicate=lambda _s, host, _p, _path: host == 'inside.test')
    context = registry.context('reader')
    snapshot = context.flows.get('binary')
    assert base64.b64decode(snapshot['request_body_base64']) == raw
    assert snapshot['request_preview_truncated'] is True
    assert snapshot['request_captured_bytes'] == len(raw)
    assert snapshot['response_body_base64'] == ''
    assert snapshot['response_present'] is True
    snapshot['request_headers'].append(('X-Mutation', 'local'))
    assert store.get('binary').request_headers == []
    store.upsert(FlowRecord(id='outside', scheme='https', host='outside.test'))
    with pytest.raises(PluginApiError, match='outside project scope'):
        context.flows.get('outside')
    assert context.flows.get('outside', in_scope_only=False)['id'] == 'outside'
    with pytest.raises(PluginApiError, match='not found'):
        context.flows.get('missing')
    store.upsert(FlowRecord(id='large', request_body=b'x' * (16 * 1024 * 1024 + 1)))
    with pytest.raises(PluginApiError, match='16 MiB'):
        context.flows.get('large', in_scope_only=False)
    store.close()


def test_project_storage_batch_validates_before_writing_and_is_atomic(tmp_path):
    store = FlowStore(tmp_path / 'batch.sqlite')
    registry = ContributionRegistry(store)
    one = registry.context('one').storage
    two = registry.context('two').storage
    one.batch({'meta': {'count': 1}, 'chunk.0': 'bytes'})
    two.set('meta', 'other plugin')
    with pytest.raises(PluginApiError, match='1 MiB'):
        one.batch({'meta': {'count': 2}, 'oversized': 'x' * (1024 * 1024)})
    assert one.get('meta') == {'count': 1}
    assert one.get('oversized') is None
    with pytest.raises(PluginApiError):
        one.batch({'../invalid': 1})
    one.batch({'meta': {'count': 0}}, delete=['chunk.0'])
    assert one.get('chunk.0') is None
    assert two.get('meta') == 'other plugin'
    store._conn.execute("CREATE TRIGGER reject_batch BEFORE INSERT ON settings WHEN NEW.key LIKE '%/fail' BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(Exception, match='test failure'):
        one.batch({'meta': {'count': 3}, 'fail': True})
    assert one.get('meta') == {'count': 0}
    store.close()
