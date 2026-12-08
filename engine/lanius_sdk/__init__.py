"""Public API for Lanius plugins.

Plugins should import from this package instead of importing engine internals.
The API is intentionally small and versioned so the host can evolve without
forcing every plugin to follow its internal module layout.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

API_VERSION = "1.8"

ActionLocation = Literal[
    "global", "history", "flow", "request", "response", "replay", "fuzzer", "target", "plugin"
]
SettingScope = Literal["project", "user"]
SettingKind = Literal["string", "boolean", "integer", "number", "enum"]
IssueSeverity = Literal["info", "low", "medium", "high", "critical"]
IssueConfidence = Literal["tentative", "firm", "certain"]
InsertionPointKind = Literal["query", "header", "path", "form", "json", "body", "request"]
MessageSide = Literal["request", "response"]
UiTab = Literal[
    "dashboard", "history", "intercept", "target", "replay", "fuzzer",
    "decoder", "diff", "issues", "logger",
]


class PluginApiError(ValueError):
    """A plugin attempted to register or use an invalid contribution."""


class Disposable:
    """A registration that can be removed before the plugin is unloaded."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback: Callable[[], None] | None = callback

    @property
    def disposed(self) -> bool:
        return self._callback is None

    def dispose(self) -> None:
        callback, self._callback = self._callback, None
        if callback is not None:
            callback()

    def __enter__(self) -> "Disposable":
        return self

    def __exit__(self, *_args: object) -> None:
        self.dispose()


@dataclass(frozen=True, slots=True)
class Image:
    """Image bytes an MCP tool can return, alone or in a list beside JSON data."""

    data: bytes
    mime_type: Literal["image/png", "image/jpeg"] = "image/png"


@dataclass(frozen=True, slots=True)
class SettingDefinition:
    """One field rendered in the plugin settings UI."""

    key: str
    title: str
    kind: SettingKind = "string"
    default: str | bool | int | float | None = None
    description: str | None = None
    scope: SettingScope = "project"
    choices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScanIssue:
    """A finding returned by a passive or active scanner check."""

    title: str
    severity: IssueSeverity
    detail: str
    confidence: IssueConfidence = "firm"
    remediation: str | None = None
    parameter: str | None = None
    evidence: Mapping[str, Any] | None = None
    fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class InsertionPoint:
    """One request value an active check can replace with a payload."""

    id: str
    kind: InsertionPointKind
    name: str
    base_value: str


class ActiveScanContext:
    """A rate-limited request sender for an explicitly started scan job."""

    def __init__(
        self,
        request: Mapping[str, Any],
        insertion_point: InsertionPoint,
        send: Callable[[str], Awaitable[Mapping[str, Any]]],
        send_with: Callable[[str | None, str, str], Awaitable[Mapping[str, Any]]] | None = None,
    ) -> None:
        self.request = request
        self.insertion_point = insertion_point
        self._send = send
        self._send_with = send_with

    async def send(self, payload: str) -> Mapping[str, Any]:
        return await self._send(payload)

    async def send_with(
        self, kind: Literal["query", "header", "cookie", "form", "json"] | None = None,
        name: str = "",
        value: str = "",
    ) -> Mapping[str, Any]:
        """Replay the original request, optionally adding one named input.

        Only request-level active checks receive this sender. ``kind=None``
        sends an unmodified control request. The host applies the same job
        limits and Replay scope policy as :meth:`send`.
        """
        if self._send_with is None:
            raise PluginApiError("send_with requires a request-level active check")
        return await self._send_with(kind, name, value)


class _Host(Protocol):
    def register_mcp_tool(
        self, tool_id: str, handler: Callable[..., Any], *,
        description: str | None, read_only: bool,
    ) -> Disposable: ...

    def register_action(
        self,
        action_id: str,
        title: str,
        handler: Callable[[Mapping[str, Any]], Any],
        *,
        locations: Sequence[ActionLocation],
        description: str | None,
    ) -> Disposable: ...

    def register_codec(
        self,
        codec_id: str,
        title: str,
        *,
        encode: Callable[[str], str] | None,
        decode: Callable[[str], str] | None,
    ) -> Disposable: ...

    def register_message_view(
        self,
        view_id: str,
        title: str,
        render: Callable[[Mapping[str, Any]], str | None | Awaitable[str | None]],
        *,
        apply: Callable[[str, Mapping[str, Any]], str | Awaitable[str]] | None,
        sides: Sequence[MessageSide],
        description: str | None,
    ) -> Disposable: ...

    def register_payload_generator(
        self,
        generator_id: str,
        title: str,
        generator: Callable[[Mapping[str, Any]], Iterable[str] | Awaitable[Iterable[str]]],
        *,
        description: str | None,
    ) -> Disposable: ...

    def register_payload_processor(
        self,
        processor_id: str,
        title: str,
        processor: Callable[[str, Mapping[str, Any]], str | Awaitable[str]],
        *,
        description: str | None,
    ) -> Disposable: ...

    def define_settings(self, fields: Sequence[SettingDefinition]) -> Disposable: ...
    def get_setting(self, key: str) -> Any: ...
    def set_setting(self, key: str, value: Any) -> None: ...
    def get_storage(self, key: str, default: Any, scope: SettingScope) -> Any: ...
    def set_storage(self, key: str, value: Any, scope: SettingScope) -> None: ...
    def delete_storage(self, key: str, scope: SettingScope) -> None: ...
    def batch_storage(self, values: Mapping[str, Any], delete: Sequence[str]) -> None: ...
    def get_flow(self, flow_id: str, *, in_scope_only: bool) -> Mapping[str, Any]: ...
    def list_resources(self, prefix: str) -> Sequence[str]: ...
    def read_resource(self, path: str) -> bytes: ...
    def create_task(
        self, awaitable: Awaitable[Any], *, name: str | None
    ) -> Disposable: ...

    def register_passive_scan(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [Mapping[str, Any]],
            ScanIssue | Iterable[ScanIssue] | Awaitable[ScanIssue | Iterable[ScanIssue] | None] | None,
        ],
        *,
        description: str | None,
    ) -> Disposable: ...

    def register_active_scan(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [ActiveScanContext],
            ScanIssue | Iterable[ScanIssue] | Awaitable[ScanIssue | Iterable[ScanIssue] | None] | None,
        ],
        *,
        description: str | None,
        request_level: bool,
    ) -> Disposable: ...

    def page_flows(
        self, *, limit: int, cursor: str | None, anchor: int | None,
        in_scope_only: bool, body_limit: int,
    ) -> Mapping[str, Any]: ...

    async def start_active_scan(
        self, check_id: str, flow_id: str, *, concurrency: int,
        requests_per_second: float,
    ) -> Mapping[str, Any]: ...

    async def ui_navigate(self, tab: UiTab, *, flow_id: str | None = None) -> None: ...
    async def ui_capture(self) -> Image: ...


class Actions:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def register(
        self,
        action_id: str,
        title: str,
        handler: Callable[[Mapping[str, Any]], Any],
        *,
        locations: Sequence[ActionLocation] = ("global",),
        description: str | None = None,
    ) -> Disposable:
        return self._host.register_action(
            action_id,
            title,
            handler,
            locations=locations,
            description=description,
        )


class Codecs:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def register(
        self,
        codec_id: str,
        title: str,
        *,
        encode: Callable[[str], str] | None = None,
        decode: Callable[[str], str] | None = None,
    ) -> Disposable:
        return self._host.register_codec(
            codec_id, title, encode=encode, decode=decode
        )


class MessageViews:
    """Extra tabs beside Pretty, Raw and Hex in message viewers and editors."""

    def __init__(self, host: _Host) -> None:
        self._host = host

    def register(
        self,
        view_id: str,
        title: str,
        render: Callable[[Mapping[str, Any]], str | None | Awaitable[str | None]],
        *,
        apply: Callable[[str, Mapping[str, Any]], str | Awaitable[str]] | None = None,
        sides: Sequence[MessageSide] = ("request", "response"),
        description: str | None = None,
    ) -> Disposable:
        """Add a tab that shows ``render(message)`` for one HTTP message.

        ``message`` holds ``side``, ``location``, ``flow_id``, ``raw``,
        ``start_line``, ``headers``, ``body``, ``body_truncated`` and
        ``editable``. Return ``None`` when the view does not apply.

        With ``apply``, the tab is editable wherever the raw message is (the
        Replay and Fuzzer request editors). ``apply(text, message)`` turns
        the edited tab text back into the complete raw message to send.
        """
        return self._host.register_message_view(
            view_id, title, render, apply=apply, sides=sides,
            description=description,
        )


class Payloads:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def register_generator(
        self,
        generator_id: str,
        title: str,
        generator: Callable[[Mapping[str, Any]], Iterable[str] | Awaitable[Iterable[str]]],
        *,
        description: str | None = None,
    ) -> Disposable:
        return self._host.register_payload_generator(
            generator_id, title, generator, description=description
        )

    def register_processor(
        self,
        processor_id: str,
        title: str,
        processor: Callable[[str, Mapping[str, Any]], str | Awaitable[str]],
        *,
        description: str | None = None,
    ) -> Disposable:
        return self._host.register_payload_processor(
            processor_id, title, processor, description=description
        )


class PluginSettings:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def define(self, *fields: SettingDefinition) -> Disposable:
        return self._host.define_settings(fields)

    def get(self, key: str) -> Any:
        return self._host.get_setting(key)

    def set(self, key: str, value: Any) -> None:
        self._host.set_setting(key, value)


class PluginStorage:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def get(
        self, key: str, default: Any = None, *, scope: SettingScope = "project"
    ) -> Any:
        return self._host.get_storage(key, default, scope)

    def set(
        self, key: str, value: Any, *, scope: SettingScope = "project"
    ) -> None:
        self._host.set_storage(key, value, scope)

    def delete(self, key: str, *, scope: SettingScope = "project") -> None:
        self._host.delete_storage(key, scope)

    def batch(self, values: Mapping[str, Any], *, delete: Sequence[str] = ()) -> None:
        """Atomically write/delete project values (1 MiB each, 48 MiB total).

        All keys belong to this plugin. Validation precedes any mutation.
        """
        self._host.batch_storage(values, delete)


class PluginTasks:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def create(
        self, awaitable: Awaitable[Any], *, name: str | None = None
    ) -> Disposable:
        return self._host.create_task(awaitable, name=name)


class PluginResources:
    """Read integrity-listed package data from the plugin's resources folder."""

    def __init__(self, host: _Host) -> None:
        self._host = host

    def list(self, prefix: str = "") -> tuple[str, ...]:
        return tuple(self._host.list_resources(prefix))

    def read_bytes(self, path: str) -> bytes:
        return self._host.read_resource(path)

    def read_text(self, path: str, *, encoding: str = "utf-8") -> str:
        return self.read_bytes(path).decode(encoding)


class Scanner:
    def __init__(self, host: _Host) -> None:
        self._host = host

    def register_passive(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [Mapping[str, Any]],
            ScanIssue | Iterable[ScanIssue] | Awaitable[ScanIssue | Iterable[ScanIssue] | None] | None,
        ],
        *,
        description: str | None = None,
    ) -> Disposable:
        return self._host.register_passive_scan(
            check_id, title, handler, description=description
        )

    def register_active(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [ActiveScanContext],
            ScanIssue | Iterable[ScanIssue] | Awaitable[ScanIssue | Iterable[ScanIssue] | None] | None,
        ],
        *,
        description: str | None = None,
        request_level: bool = False,
    ) -> Disposable:
        return self._host.register_active_scan(
            check_id, title, handler, description=description,
            request_level=request_level,
        )

    async def start(
        self, check_id: str, flow_id: str, *, concurrency: int = 2,
        requests_per_second: float = 5.0,
    ) -> Mapping[str, Any]:
        """Start only this plugin's active check on a selected captured flow."""
        return await self._host.start_active_scan(
            check_id, flow_id, concurrency=concurrency,
            requests_per_second=requests_per_second,
        )


class Flows:
    """Bounded, read-only access to captured project HTTP flows."""

    def __init__(self, host: _Host) -> None:
        self._host = host

    def get(self, flow_id: str, *, in_scope_only: bool = True) -> Mapping[str, Any]:
        """Copy one HTTP exchange, including exact base64 bodies (16 MiB total).

        Text previews are bounded; raw bodies are never silently truncated.
        Omitted capture bodies and absent responses are explicitly marked.
        """
        return self._host.get_flow(flow_id, in_scope_only=in_scope_only)

    def page(
        self, *, limit: int = 50, cursor: str | None = None,
        anchor: int | None = None, in_scope_only: bool = True,
        body_limit: int = 32 * 1024,
    ) -> Mapping[str, Any]:
        return self._host.page_flows(
            limit=limit, cursor=cursor, anchor=anchor,
            in_scope_only=in_scope_only, body_limit=body_limit,
        )


class PluginUi:
    """Drive the Lanius window. Each call needs its manifest permission."""

    def __init__(self, host: _Host) -> None:
        self._host = host

    async def navigate(self, tab: UiTab, *, flow_id: str | None = None) -> None:
        """Switch the main window to a workspace tab (``ui.navigate``).

        ``"history"`` and ``"intercept"`` open those views of the Proxy tab.
        With ``tab="history"``, ``flow_id`` also selects that flow so its
        request and response are shown. Settings and Plugins cannot be
        opened this way.
        """
        await self._host.ui_navigate(tab, flow_id=flow_id)

    async def capture(self) -> Image:
        """Return a PNG of the main window as currently shown (``ui.capture``).

        The user sees a notice each time. Window capture needs the desktop app.
        """
        return await self._host.ui_capture()


class McpTools:
    """Plugin-owned tools exposed by the running engine's HTTP MCP server."""

    def __init__(self, host: _Host) -> None:
        self._host = host

    def register_tool(
        self, tool_id: str, handler: Callable[..., Any], *,
        description: str | None = None, read_only: bool = False,
    ) -> Disposable:
        """Register a typed sync/async function; its result must be JSON data.

        A result may also be an :class:`Image`, or a list mixing images and
        JSON values. Names are qualified by plugin ID. ``read_only`` is a declaration for
        clients and the Settings UI, not a permission or sandbox boundary.
        """
        return self._host.register_mcp_tool(
            tool_id, handler, description=description, read_only=read_only,
        )


class PluginContext:
    """Capabilities given to a plugin's ``activate`` function."""

    def __init__(self, plugin_id: str, host: _Host) -> None:
        self.plugin_id = plugin_id
        self.api_version = API_VERSION
        self.actions = Actions(host)
        self.codecs = Codecs(host)
        self.message_views = MessageViews(host)
        self.payloads = Payloads(host)
        self.settings = PluginSettings(host)
        self.storage = PluginStorage(host)
        self.resources = PluginResources(host)
        self.tasks = PluginTasks(host)
        self.scanner = Scanner(host)
        self.flows = Flows(host)
        self.mcp = McpTools(host)
        self.ui = PluginUi(host)
        self.log = logging.getLogger(f"lanius.plugin.{plugin_id}")


__all__ = [
    "API_VERSION",
    "ActionLocation",
    "ActiveScanContext",
    "Disposable",
    "Image",
    "InsertionPoint",
    "InsertionPointKind",
    "IssueConfidence",
    "IssueSeverity",
    "PluginApiError",
    "PluginContext",
    "McpTools",
    "MessageSide",
    "MessageViews",
    "PluginResources",
    "PluginUi",
    "ScanIssue",
    "SettingDefinition",
    "SettingKind",
    "SettingScope",
    "UiTab",
]
