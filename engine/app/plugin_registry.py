"""Owned plugin contributions and the host side of :mod:`lanius_sdk`."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
import re
import tempfile
import threading
import time
import traceback
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, List, Literal

from lanius_sdk import (
    ActiveScanContext,
    ActionLocation,
    Disposable,
    Image,
    MessageSide,
    PluginApiError,
    PluginContext,
    ScanIssue,
    SettingDefinition,
    SettingScope,
    UiTab,
)

from .addons import codecs
from .plugin_output import capture_plugin_output
from .ui_bridge import MAX_CAPTURE_BYTES, UI_TABS, UiBridgeError

ContributionKind = Literal[
    "actions",
    "codecs",
    "message_views",
    "payload_generators",
    "payload_processors",
    "settings",
    "passive_scanners",
    "active_scanners",
    "mcp_tools",
]

_ID = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
# Plugin ids may contain dots, so contribution ids must not: the qualified
# "<plugin>.<local>" id then splits unambiguously at its last dot.
_LOCAL_ID = re.compile(r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$")
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_STORAGE_BYTES = 1024 * 1024
_MAX_GENERATED_PAYLOADS = 100_000
_MAX_RESOURCE_BYTES = 10 * 1024 * 1024
_MAX_ACTION_RESULT_BYTES = 1024 * 1024
_MAX_MESSAGE_VIEW_BYTES = 16 * 1024 * 1024
_MESSAGE_SIDES = ("request", "response")
_MESSAGE_LOCATIONS = ("history", "replay", "fuzzer", "intercept")
_CONTRIBUTION_TIMEOUT_SECONDS = 30.0
_MAX_PLUGIN_LOGS = 500
_MAX_PLUGIN_LOG_MESSAGE = 16 * 1024
_SCANNER_SUSPEND_AFTER_ERRORS = 5


async def _invoke_handler(
    handler: Any,
    *args: Any,
    before_invoke: Callable[[], None] | None = None,
) -> Any:
    if inspect.iscoroutinefunction(handler):
        if before_invoke is not None:
            before_invoke()
        return await handler(*args)

    def call_sync() -> Any:
        # A contribution can wait in the executor while Lockdown is being
        # enabled. Re-check on the worker immediately before plugin code runs.
        if before_invoke is not None:
            before_invoke()
        return handler(*args)

    result = await asyncio.to_thread(call_sync)
    if inspect.isawaitable(result):
        if before_invoke is not None:
            before_invoke()
        return await result
    return result


def _collect_payloads(values: Iterable[Any]) -> List[str]:
    result: List[str] = []
    for value in values:
        if len(result) >= _MAX_GENERATED_PAYLOADS:
            raise PluginApiError(
                f"payload generator exceeded {_MAX_GENERATED_PAYLOADS} values"
            )
        result.append(str(value))
    return result


def message_view_input(context: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize the message a view renders, splitting the raw HTTP text."""

    side = context.get("side")
    if side not in _MESSAGE_SIDES:
        raise PluginApiError("message side must be 'request' or 'response'")
    location = context.get("location")
    if location not in _MESSAGE_LOCATIONS:
        raise PluginApiError("unsupported message view location")
    raw = context.get("raw")
    if not isinstance(raw, str):
        raise PluginApiError("message raw text must be a string")
    if len(raw.encode("utf-8", "surrogatepass")) > _MAX_MESSAGE_VIEW_BYTES:
        raise PluginApiError("message exceeds 16 MiB")
    flow_id = context.get("flow_id")
    if flow_id is not None and not isinstance(flow_id, str):
        raise PluginApiError("flow_id must be a string")
    # Editors normalize to CRLF, captured text may use bare LF: take
    # whichever blank line comes first.
    ends = [(index, len(mark)) for mark in ("\r\n\r\n", "\n\n")
            if (index := raw.find(mark)) >= 0]
    if ends:
        index, width = min(ends)
        head, body = raw[:index], raw[index + width:]
    else:
        head, body = raw, ""
    lines = head.splitlines()
    headers: list[list[str]] = []
    for line in lines[1:]:
        name, separator, value = line.partition(":")
        if separator:
            headers.append([name.strip(), value.strip()])
    return {
        "side": side,
        "location": location,
        "flow_id": flow_id,
        "raw": raw,
        "start_line": lines[0] if lines else "",
        "headers": headers,
        "body": body,
        "body_truncated": bool(context.get("body_truncated", False)),
        "editable": bool(context.get("editable", False)),
    }


@dataclass(slots=True)
class Contribution:
    owner: str
    local_id: str
    kind: ContributionKind
    metadata: dict[str, Any]
    handler: Any

    @property
    def id(self) -> str:
        return f"{self.owner}.{self.local_id}"

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "plugin": self.owner, **self.metadata}


@dataclass(slots=True)
class ContributionHealth:
    calls: int = 0
    errors: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0
    last_ms: float = 0.0
    last_called_at: float | None = None
    last_error: str | None = None
    consecutive_errors: int = 0
    suspended: bool = False

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["average_ms"] = self.total_ms / self.calls if self.calls else 0.0
        return value


class _PluginLogHandler(logging.Handler):
    def __init__(
        self, registry: "ContributionRegistry", owner: str, source: str
    ) -> None:
        super().__init__(logging.DEBUG)
        self.registry = registry
        self.owner = owner
        self.source = source

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            message = record.getMessage()
        self.registry.append_log(
            self.owner,
            record.levelname.lower(),
            message,
            source=self.source,
        )


class UserValueStore:
    """Small atomic JSON store for values that follow the user, not a project."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _read(self) -> dict[str, Any]:
        if self.path is None:
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    def get(self, key: str) -> Any:
        with self._lock:
            return self._read().get(key)

    def set(self, key: str, value: Any) -> None:
        if self.path is None:
            return
        with self._lock:
            data = self._read()
            data[key] = value
            self._write(data)

    def delete(self, key: str) -> None:
        if self.path is None:
            return
        with self._lock:
            data = self._read()
            data.pop(key, None)
            self._write(data)

    def _write(self, data: dict[str, Any]) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", dir=self.path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


class ContributionRegistry:
    """Central registry with deterministic owner cleanup."""

    def __init__(
        self, store: Any | None, user_values_path: Path | None = None,
        *, scope_predicate: Callable[[str | None, str | None, int | None, str | None], bool] | None = None,
    ) -> None:
        self.store = store
        self.scope_predicate = scope_predicate
        self.active_scan_start: Callable[..., Awaitable[Any]] | None = None
        self.ui_request: Callable[..., Awaitable[dict[str, Any]]] | None = None
        self.plugins_suspended: Callable[[], bool] = lambda: False
        self._mcp_listeners: set[Callable[[], None]] = set()
        self._mcp_calls: dict[str, set[asyncio.Task[Any]]] = {}
        self.user_values = UserValueStore(user_values_path)
        self._items: dict[ContributionKind, dict[str, Contribution]] = {
            "actions": {},
            "codecs": {},
            "message_views": {},
            "payload_generators": {},
            "payload_processors": {},
            "settings": {},
            "passive_scanners": {},
            "active_scanners": {},
            "mcp_tools": {},
        }
        self._handles: dict[str, list[Disposable]] = {}
        self._tasks: dict[str, set[asyncio.Future[Any]]] = {}
        self._health: dict[tuple[ContributionKind, str], ContributionHealth] = {}
        self._logs: dict[str, deque[dict[str, Any]]] = {}
        self._log_sequences: dict[str, int] = {}
        self._log_dropped: dict[str, int] = {}
        self._log_handlers: dict[
            str, tuple[logging.Logger, _PluginLogHandler, int]
        ] = {}
        self._module_log_handlers: dict[
            str, tuple[logging.Logger, _PluginLogHandler, int]
        ] = {}
        self._diagnostics_lock = threading.RLock()

    def context(
        self, owner: str, resource_root: Path | None = None,
        permissions: Iterable[str] = (),
    ) -> PluginContext:
        self._validate_id(owner, "plugin id")
        self._attach_logger(owner)
        return PluginContext(owner, PluginHost(self, owner, resource_root, permissions))

    def subscribe_mcp_tools(self, listener: Callable[[], None]) -> Disposable:
        self._mcp_listeners.add(listener)
        return Disposable(lambda: self._mcp_listeners.discard(listener))

    def _mcp_changed(self) -> None:
        for listener in tuple(self._mcp_listeners):
            try:
                listener()
            except Exception:
                logging.getLogger(__name__).exception("MCP catalogue listener failed")

    def mcp_tools(self) -> list[Contribution]:
        if self.plugins_suspended():
            return []
        return sorted(self._items["mcp_tools"].values(), key=lambda item: item.id)

    def _require_mcp_tool(self, qualified_id: str, expected: Any) -> Contribution:
        if self.plugins_suspended():
            raise PluginApiError("plugin execution is suspended")
        if self.store is not None and self.store.get_setting("mcp_enabled") == "0":
            raise PluginApiError("MCP is turned off in Settings")
        item = self._get("mcp_tools", qualified_id)
        if item.handler is not expected:
            raise PluginApiError("plugin MCP tool was reloaded; refresh the tool list")
        return item

    async def invoke_mcp_tool(
        self, qualified_id: str, expected: Any, arguments: Mapping[str, Any],
    ) -> Any:
        item = self._require_mcp_tool(qualified_id, expected)
        started = self.begin_call(item)

        async def run() -> Any:
            self._require_mcp_tool(qualified_id, expected)
            with self.execution(item.owner):
                callback = expected.callback
                if inspect.iscoroutinefunction(callback):
                    result = await callback(**arguments)
                else:
                    def call_sync() -> Any:
                        # A queued worker must not start plugin code after a
                        # suspension or replacement on the engine thread.
                        self._require_mcp_tool(qualified_id, expected)
                        return callback(**arguments)

                    result = await asyncio.to_thread(call_sync)
                    if inspect.isawaitable(result):
                        self._require_mcp_tool(qualified_id, expected)
                        result = await result
                self._require_mcp_tool(qualified_id, expected)
                from .mcp.plugins import image_tool_result, split_images

                images, data = split_images(result)
                try:
                    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise PluginApiError("MCP tool result must be JSON compatible") from exc
                if len(encoded.encode()) > _MAX_ACTION_RESULT_BYTES:
                    raise PluginApiError("MCP tool result exceeds 1 MiB")
                if sum(len(image.data) for image in images) > MAX_CAPTURE_BYTES:
                    raise PluginApiError("MCP tool images exceed 32 MiB")
                if images:
                    converted = image_tool_result(result)
                else:
                    # Include output-schema failures in owned diagnostics, and
                    # run custom output validators exactly once.
                    converted = expected.tool.fn_metadata.convert_result(result)
                self._require_mcp_tool(qualified_id, expected)
                return converted

        task = asyncio.create_task(run(), name=f"plugin-mcp:{qualified_id}")
        calls = self._mcp_calls.setdefault(qualified_id, set())
        tasks = self._tasks.setdefault(item.owner, set())
        calls.add(task)
        tasks.add(task)

        def completed(finished: asyncio.Task[Any]) -> None:
            calls.discard(finished)
            tasks.discard(finished)
            if not calls and self._mcp_calls.get(qualified_id) is calls:
                self._mcp_calls.pop(qualified_id, None)
            # Timed-out/disconnected callers no longer await this task, but
            # cancellation cleanup stays owned until it actually finishes.
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(completed)
        try:
            done, _ = await asyncio.wait({task}, timeout=_CONTRIBUTION_TIMEOUT_SECONDS)
            if not done:
                task.cancel()
                raise PluginApiError("MCP tool call timed out")
            result = task.result()
        except asyncio.CancelledError:
            task.cancel()
            self.finish_call(item, started, PluginApiError("MCP tool call cancelled"))
            current_task = asyncio.current_task()
            if current_task is not None and current_task.cancelling():
                raise
            raise PluginApiError("MCP tool call cancelled because its plugin was unloaded") from None
        except Exception as exc:
            self.finish_call(item, started, exc)
            self.append_exception(item.owner, f"MCP tool {qualified_id}", exc)
            raise
        else:
            self.finish_call(item, started)
            return result

    def _attach_logger(self, owner: str) -> None:
        if owner in self._log_handlers:
            return
        logger = logging.getLogger(f"lanius.plugin.{owner}")
        previous_level = logger.level
        handler = _PluginLogHandler(self, owner, "sdk")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        self._log_handlers[owner] = (logger, handler, previous_level)

    def attach_module_logger(self, owner: str, module_name: str) -> None:
        """Capture ``logging.getLogger(__name__)`` from a plugin package."""

        if owner in self._module_log_handlers:
            return
        logger = logging.getLogger(module_name)
        previous_level = logger.level
        handler = _PluginLogHandler(self, owner, "logging")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        self._module_log_handlers[owner] = (logger, handler, previous_level)

    def _detach_logger(self, owner: str) -> None:
        attached = self._log_handlers.pop(owner, None)
        if attached is not None:
            logger, handler, previous_level = attached
            logger.removeHandler(handler)
            logger.setLevel(previous_level)

        module = self._module_log_handlers.pop(owner, None)
        if module is not None:
            module_logger, module_handler, module_level = module
            module_logger.removeHandler(module_handler)
            module_logger.setLevel(module_level)

    def append_log(
        self, owner: str, level: str, message: str, *, source: str = "sdk"
    ) -> None:
        with self._diagnostics_lock:
            entries = self._logs.setdefault(owner, deque(maxlen=_MAX_PLUGIN_LOGS))
            if len(entries) == entries.maxlen:
                self._log_dropped[owner] = self._log_dropped.get(owner, 0) + 1
            sequence = self._log_sequences.get(owner, 0) + 1
            self._log_sequences[owner] = sequence
            entries.append(
                {
                    "sequence": sequence,
                    "timestamp": time.time(),
                    "plugin": owner,
                    "source": source,
                    "level": level,
                    "message": str(message)[:_MAX_PLUGIN_LOG_MESSAGE],
                }
            )

    def append_exception(
        self, owner: str, where: str, error: BaseException
    ) -> None:
        detail = "".join(
            traceback.format_exception(type(error), error, error.__traceback__, limit=8)
        ).rstrip()
        self.append_log(owner, "error", f"{where}: {detail}", source="host")

    @contextmanager
    def execution(self, owner: str) -> Iterator[None]:
        """Attribute stdout/stderr emitted by managed plugin work."""

        with capture_plugin_output(
            owner,
            lambda source, level, message: self.append_log(
                owner, level, message, source=source
            ),
        ):
            yield

    def logs(self, owner: str, *, after: int = 0, limit: int = 500) -> dict[str, Any]:
        with self._diagnostics_lock:
            entries = [
                entry
                for entry in self._logs.get(owner, ())
                if int(entry["sequence"]) > after
            ][:limit]
            latest = self._log_sequences.get(owner, 0)
            return {
                "plugin": owner,
                "items": entries,
                "count": len(entries),
                # Advance only through entries actually returned. Otherwise a
                # client using a small limit would skip the rest of the page.
                # When the buffer is empty (for example after DELETE), move to
                # the latest allocated sequence so cleared entries stay gone.
                "next_sequence": (
                    int(entries[-1]["sequence"]) if entries else max(after, latest)
                ),
                "dropped": self._log_dropped.get(owner, 0),
            }

    def clear_logs(self, owner: str) -> dict[str, Any]:
        with self._diagnostics_lock:
            self._logs.pop(owner, None)
            self._log_dropped.pop(owner, None)
        return self.logs(owner, after=self._log_sequences.get(owner, 0))

    @staticmethod
    def _validate_id(value: str, label: str) -> None:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise PluginApiError(
                f"{label} must use lowercase letters, digits, dots, dashes or underscores"
            )

    @staticmethod
    def _validate_local_id(value: str, label: str) -> None:
        if not isinstance(value, str) or not _LOCAL_ID.fullmatch(value):
            raise PluginApiError(
                f"{label} must use lowercase letters, digits, dashes or underscores"
            )

    @staticmethod
    def _validate_key(key: str) -> None:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise PluginApiError("storage key contains unsupported characters")

    def _remember(self, owner: str, handle: Disposable) -> Disposable:
        self._handles.setdefault(owner, []).append(handle)
        return handle

    def adopt(self, owner: str, handle: Disposable) -> Disposable:
        """Attach a plugin-returned disposable to the owner's lifecycle."""

        return self._remember(owner, handle)

    def register(
        self,
        owner: str,
        kind: ContributionKind,
        local_id: str,
        metadata: dict[str, Any],
        handler: Any,
        *,
        on_dispose: Callable[[], None] | None = None,
    ) -> Disposable:
        self._validate_local_id(local_id, f"{kind} id")
        qualified = f"{owner}.{local_id}"
        bucket = self._items[kind]
        if qualified in bucket:
            raise PluginApiError(f"duplicate {kind} contribution: {qualified}")
        item = Contribution(owner, local_id, kind, metadata, handler)
        bucket[qualified] = item
        with self._diagnostics_lock:
            health = self._health.setdefault((kind, qualified), ContributionHealth())
            health.consecutive_errors = 0
            health.suspended = False

        def remove() -> None:
            if bucket.get(qualified) is item:
                bucket.pop(qualified, None)
                if on_dispose is not None:
                    on_dispose()
                if kind == "mcp_tools":
                    for task in self._mcp_calls.pop(qualified, set()):
                        task.cancel()
                    self._mcp_changed()

        handle = self._remember(owner, Disposable(remove))
        if kind == "mcp_tools":
            self._mcp_changed()
        return handle

    def list(self, kind: ContributionKind | None = None) -> dict[str, list[dict[str, Any]]]:
        kinds: Sequence[ContributionKind] = (
            (kind,) if kind else tuple(self._items)
        )
        return {
            name: [item.as_dict() for item in self._items[name].values()]
            for name in kinds
        }

    def counts(self, owner: str) -> dict[str, int]:
        return {
            kind: sum(item.owner == owner for item in bucket.values())
            for kind, bucket in self._items.items()
        }

    def _get(self, kind: ContributionKind, qualified_id: str) -> Contribution:
        try:
            return self._items[kind][qualified_id]
        except KeyError as exc:
            raise PluginApiError(f"unknown {kind} contribution: {qualified_id}") from exc

    def require_execution(self) -> None:
        """Refuse every plugin callback while its manager is suspended."""

        if self.plugins_suspended():
            raise PluginApiError("plugin execution is suspended")

    def scan_handlers(
        self, kind: Literal["passive_scanners", "active_scanners"]
    ) -> List[Contribution]:
        if self.plugins_suspended():
            return []
        with self._diagnostics_lock:
            return [
                item
                for item in self._items[kind].values()
                if not self._health[(item.kind, item.id)].suspended
            ]

    def begin_call(self, item: Contribution) -> float:
        return time.perf_counter()

    def finish_call(
        self,
        item: Contribution,
        started: float,
        error: BaseException | None = None,
        *,
        suspend_after: int | None = None,
    ) -> None:
        elapsed = (time.perf_counter() - started) * 1000
        with self._diagnostics_lock:
            health = self._health.setdefault(
                (item.kind, item.id), ContributionHealth()
            )
            health.calls += 1
            health.total_ms += elapsed
            health.max_ms = max(health.max_ms, elapsed)
            health.last_ms = elapsed
            health.last_called_at = time.time()
            if error is None:
                health.consecutive_errors = 0
                return
            health.errors += 1
            health.consecutive_errors += 1
            health.last_error = f"{type(error).__name__}: {error}"[:4096]
            if suspend_after is None and item.kind in {
                "passive_scanners",
                "active_scanners",
            }:
                suspend_after = _SCANNER_SUSPEND_AFTER_ERRORS
            if suspend_after is not None and health.consecutive_errors >= suspend_after:
                health.suspended = True

    def diagnostics(self, owner: str) -> dict[str, Any]:
        with self._diagnostics_lock:
            contributions = []
            for (kind, qualified_id), health in self._health.items():
                if qualified_id.rpartition(".")[0] != owner:
                    continue
                item = self._items[kind].get(qualified_id)
                contributions.append(
                    {
                        "id": qualified_id,
                        "kind": kind,
                        "title": item.metadata.get("title") if item is not None else None,
                        **health.as_dict(),
                    }
                )
            return {
                "plugin": owner,
                "contributions": contributions,
                "logs": list(self._logs.get(owner, ())),
            }

    def reset_diagnostics(self, owner: str) -> dict[str, Any]:
        with self._diagnostics_lock:
            for kind, qualified_id in list(self._health):
                if qualified_id.rpartition(".")[0] == owner:
                    self._health[(kind, qualified_id)] = ContributionHealth()
        return self.diagnostics(owner)

    async def invoke_action(
        self, qualified_id: str, payload: Mapping[str, Any]
    ) -> Any:
        self.require_execution()
        item = self._get("actions", qualified_id)
        location = payload.get("location")
        locations = item.metadata["locations"]
        if location is not None and location not in locations:
            raise PluginApiError(
                f"action {qualified_id} is not available at {location!r}"
            )
        started = self.begin_call(item)
        try:
            with self.execution(item.owner):
                result = await asyncio.wait_for(
                    _invoke_handler(
                        item.handler,
                        payload,
                        before_invoke=self.require_execution,
                    ),
                    timeout=_CONTRIBUTION_TIMEOUT_SECONDS,
                )
        except TimeoutError as exc:
            error = PluginApiError(f"action {qualified_id} timed out")
            self.finish_call(item, started, error)
            self.append_exception(item.owner, f"action {qualified_id}", error)
            raise error from exc
        except Exception as exc:
            self.finish_call(item, started, exc)
            self.append_exception(item.owner, f"action {qualified_id}", exc)
            raise
        try:
            size = len(json.dumps(result, ensure_ascii=False).encode())
        except (TypeError, ValueError) as exc:
            error = PluginApiError("action result must be JSON compatible")
            self.finish_call(item, started, error)
            raise error from exc
        if size > _MAX_ACTION_RESULT_BYTES:
            error = PluginApiError("action result exceeds 1 MiB")
            self.finish_call(item, started, error)
            raise error
        self.finish_call(item, started)
        return result

    async def generate_payloads(
        self, qualified_id: str, options: Mapping[str, Any]
    ) -> List[str]:
        self.require_execution()
        item = self._get("payload_generators", qualified_id)
        started = self.begin_call(item)
        try:
            with self.execution(item.owner):
                values = await asyncio.wait_for(
                    _invoke_handler(
                        item.handler,
                        options,
                        before_invoke=self.require_execution,
                    ),
                    timeout=_CONTRIBUTION_TIMEOUT_SECONDS,
                )

                def collect() -> List[str]:
                    # A generator body does not run until it is iterated.
                    self.require_execution()
                    return _collect_payloads(values)

                result = await asyncio.wait_for(
                    asyncio.to_thread(collect),
                    timeout=_CONTRIBUTION_TIMEOUT_SECONDS,
                )
        except TimeoutError as exc:
            error = PluginApiError(
                f"payload generator {qualified_id} timed out"
            )
            self.finish_call(item, started, error)
            self.append_exception(item.owner, f"payload generator {qualified_id}", error)
            raise error from exc
        except Exception as exc:
            self.finish_call(item, started, exc)
            self.append_exception(item.owner, f"payload generator {qualified_id}", exc)
            raise
        self.finish_call(item, started)
        return result

    async def process_payload(
        self, qualified_id: str, value: str, context: Mapping[str, Any]
    ) -> str:
        self.require_execution()
        item = self._get("payload_processors", qualified_id)
        started = self.begin_call(item)
        try:
            with self.execution(item.owner):
                result = await asyncio.wait_for(
                    _invoke_handler(
                        item.handler,
                        value,
                        context,
                        before_invoke=self.require_execution,
                    ),
                    timeout=_CONTRIBUTION_TIMEOUT_SECONDS,
                )
        except TimeoutError as exc:
            error = PluginApiError(
                f"payload processor {qualified_id} timed out"
            )
            self.finish_call(item, started, error)
            self.append_exception(item.owner, f"payload processor {qualified_id}", error)
            raise error from exc
        except Exception as exc:
            self.finish_call(item, started, exc)
            self.append_exception(item.owner, f"payload processor {qualified_id}", exc)
            raise
        if not isinstance(result, str):
            error = PluginApiError("payload processor must return a string")
            self.finish_call(item, started, error)
            raise error
        self.finish_call(item, started)
        return result

    async def _invoke_message_view(
        self, item: Contribution, label: str, *args: Any
    ) -> Any:
        started = self.begin_call(item)
        try:
            with self.execution(item.owner):
                result = await asyncio.wait_for(
                    _invoke_handler(*args, before_invoke=self.require_execution),
                    timeout=_CONTRIBUTION_TIMEOUT_SECONDS,
                )
            if result is not None and not isinstance(result, str):
                raise PluginApiError(f"{label} must return a string")
            if result is not None and len(
                result.encode("utf-8", "surrogatepass")
            ) > _MAX_MESSAGE_VIEW_BYTES:
                raise PluginApiError(f"{label} result exceeds 16 MiB")
        except TimeoutError as exc:
            error = PluginApiError(f"{label} timed out")
            self.finish_call(item, started, error)
            self.append_exception(item.owner, label, error)
            raise error from exc
        except Exception as exc:
            self.finish_call(item, started, exc)
            self.append_exception(item.owner, label, exc)
            raise
        self.finish_call(item, started)
        return result

    def _message_view(
        self, qualified_id: str, message: Mapping[str, Any]
    ) -> Contribution:
        self.require_execution()
        item = self._get("message_views", qualified_id)
        if message["side"] not in item.metadata["sides"]:
            raise PluginApiError(
                f"message view {qualified_id} does not handle {message['side']}s"
            )
        return item

    async def render_message_view(
        self, qualified_id: str, context: Mapping[str, Any]
    ) -> str | None:
        """Return the view's text, or None when it does not apply."""

        message = message_view_input(context)
        item = self._message_view(qualified_id, message)
        return await self._invoke_message_view(
            item, f"message view {qualified_id}", item.handler["render"], message,
        )

    async def apply_message_view(
        self, qualified_id: str, text: str, context: Mapping[str, Any]
    ) -> str:
        """Turn edited view text back into the complete raw message."""

        if not isinstance(text, str):
            raise PluginApiError("edited view text must be a string")
        message = message_view_input({**context, "editable": True})
        item = self._message_view(qualified_id, message)
        apply = item.handler["apply"]
        if apply is None:
            raise PluginApiError(f"message view {qualified_id} is read-only")
        result = await self._invoke_message_view(
            item, f"message view {qualified_id} apply", apply, text, message,
        )
        if result is None:
            raise PluginApiError("message view apply must return a string")
        return result

    def settings(self, owner: str) -> dict[str, Any]:
        fields = [
            item
            for item in self._items["settings"].values()
            if item.owner == owner
        ]
        definitions = [item.handler for item in fields]
        return {
            "plugin": owner,
            "fields": [asdict(field) for field in definitions],
            "values": {field.key: self.get_setting(owner, field.key) for field in definitions},
        }

    def _setting(self, owner: str, key: str) -> SettingDefinition:
        item = self._get("settings", f"{owner}.{key}")
        return item.handler

    @staticmethod
    def _validate_setting_value(field: SettingDefinition, value: Any) -> Any:
        valid = (
            (field.kind == "string" and isinstance(value, str))
            or (field.kind == "boolean" and isinstance(value, bool))
            or (
                field.kind == "integer"
                and isinstance(value, int)
                and not isinstance(value, bool)
            )
            or (
                field.kind == "number"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            )
            or (
                field.kind == "enum"
                and isinstance(value, str)
                and value in field.choices
            )
        )
        if not valid:
            raise PluginApiError(f"invalid value for setting {field.key!r}")
        return value

    def _value_key(self, category: str, owner: str, key: str) -> str:
        # "/" appears in neither plugin ids nor keys, so owners cannot collide.
        return f"plugins.{category}.{owner}/{key}"

    def _read_value(self, key: str, scope: SettingScope) -> Any:
        raw = (
            self.store.get_setting(key) if scope == "project" and self.store else None
        )
        if scope == "user":
            return self.user_values.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def _write_value(self, key: str, value: Any, scope: SettingScope) -> None:
        try:
            encoded = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise PluginApiError("plugin values must be JSON serializable") from exc
        if len(encoded.encode("utf-8")) > _MAX_STORAGE_BYTES:
            raise PluginApiError("plugin value exceeds 1 MiB")
        if scope == "user":
            self.user_values.set(key, value)
        elif self.store is not None:
            self.store.set_setting(key, encoded)

    def _delete_value(self, key: str, scope: SettingScope) -> None:
        if scope == "user":
            self.user_values.delete(key)
        elif self.store is not None:
            self.store.delete_setting(key)

    def get_setting(self, owner: str, key: str) -> Any:
        field = self._setting(owner, key)
        stored = self._read_value(
            self._value_key("settings", owner, key), field.scope
        )
        return field.default if stored is None else stored

    def set_setting(self, owner: str, key: str, value: Any) -> None:
        field = self._setting(owner, key)
        self._write_value(
            self._value_key("settings", owner, key),
            self._validate_setting_value(field, value),
            field.scope,
        )

    def get_storage(
        self, owner: str, key: str, default: Any, scope: SettingScope
    ) -> Any:
        self._validate_key(key)
        value = self._read_value(self._value_key("storage", owner, key), scope)
        return default if value is None else value

    def set_storage(
        self, owner: str, key: str, value: Any, scope: SettingScope
    ) -> None:
        self._validate_key(key)
        self._write_value(self._value_key("storage", owner, key), value, scope)

    def delete_storage(self, owner: str, key: str, scope: SettingScope) -> None:
        self._validate_key(key)
        self._delete_value(self._value_key("storage", owner, key), scope)

    def track_task(self, owner: str, task: asyncio.Future[Any]) -> Disposable:
        tasks = self._tasks.setdefault(owner, set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

        def cancel() -> None:
            tasks.discard(task)
            if not task.done():
                task.cancel()

        return self._remember(owner, Disposable(cancel))

    def dispose_owner(self, owner: str) -> None:
        for handle in reversed(self._handles.pop(owner, [])):
            handle.dispose()
        for task in self._tasks.pop(owner, set()):
            if not task.done():
                task.cancel()
        self._detach_logger(owner)

    async def dispose_owner_async(self, owner: str) -> None:
        tasks = list(self._tasks.get(owner, set()))
        self.dispose_owner(owner)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class PluginHost:
    """Owner-bound implementation behind the public context services."""

    def __init__(
        self,
        registry: ContributionRegistry,
        owner: str,
        resource_root: Path | None = None,
        permissions: Iterable[str] = (),
    ) -> None:
        self.registry = registry
        self.owner = owner
        self.resource_root = resource_root
        self.permissions = frozenset(permissions)

    def _require_permission(self, permission: str) -> None:
        if permission not in self.permissions:
            raise PluginApiError(f"plugin manifest does not declare {permission}")

    async def _ui_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        self.registry.require_execution()
        if self.registry.ui_request is None:
            raise PluginApiError("the Lanius window is unavailable")
        try:
            return await self.registry.ui_request(action, params, owner=self.owner)
        except UiBridgeError as exc:
            raise PluginApiError(str(exc)) from exc

    async def ui_navigate(self, tab: UiTab, *, flow_id: str | None = None) -> None:
        self._require_permission("ui.navigate")
        if tab not in UI_TABS:
            raise PluginApiError(f"tab must be one of: {', '.join(UI_TABS)}")
        params: dict[str, Any] = {"tab": tab}
        if flow_id is not None:
            if tab != "history":
                raise PluginApiError("flow_id can only be opened in the history tab")
            if not isinstance(flow_id, str) or not flow_id:
                raise PluginApiError("flow_id must be a non-empty string")
            if self.registry.store is None:
                raise PluginApiError("project flow history is unavailable")
            if not await asyncio.to_thread(self.registry.store.has_flow, flow_id):
                raise PluginApiError(f"flow {flow_id} not found")
            params["flow"] = flow_id
        await self._ui_request("navigate", params)

    async def ui_capture(self) -> Image:
        self._require_permission("ui.capture")
        result = await self._ui_request("capture", {})
        return Image(result["png"], "image/png")

    def register_mcp_tool(
        self, tool_id: str, handler: Callable[..., Any], *,
        description: str | None, read_only: bool,
    ) -> Disposable:
        self.registry._validate_local_id(tool_id, "MCP tool id")
        qualified = f"{self.owner}.{tool_id}"
        if len(qualified) > 128:
            raise PluginApiError("qualified MCP tool name exceeds 128 characters")
        if not callable(handler) or not isinstance(read_only, bool):
            raise PluginApiError("MCP tools need a callable handler and boolean read_only")
        if description is not None and not isinstance(description, str):
            raise PluginApiError("MCP tool description must be a string")
        from .mcp.plugins import RegisteredTool

        try:
            registered = RegisteredTool(self.registry, qualified, handler, description, read_only)
        except Exception as exc:
            raise PluginApiError(f"invalid MCP tool signature: {qualified}") from exc
        return self.registry.register(
            self.owner, "mcp_tools", tool_id,
            {"description": registered.tool.description, "read_only": read_only,
             "input_schema": registered.tool.parameters},
            registered,
        )

    def batch_storage(self, values: Mapping[str, Any], delete: Sequence[str]) -> None:
        if self.registry.store is None:
            raise PluginApiError("project storage is unavailable")
        if not isinstance(values, Mapping) or isinstance(delete, (str, bytes)):
            raise PluginApiError("storage batch needs a mapping and a key sequence")
        if len(values) > 4096 or len(delete) > 100000:
            raise PluginApiError("storage batch exceeds 4096 writes or 100000 deletions")
        encoded = {}
        removed = []
        total = 0
        for key, value in values.items():
            self.registry._validate_key(key)
            try:
                raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise PluginApiError("plugin values must be JSON serializable") from exc
            size = len(raw.encode("utf-8"))
            if size > _MAX_STORAGE_BYTES:
                raise PluginApiError("plugin value exceeds 1 MiB")
            total += size
            encoded[self.registry._value_key("storage", self.owner, key)] = raw
        if total > 48 * 1024 * 1024:
            raise PluginApiError("storage batch exceeds 48 MiB")
        for key in delete:
            self.registry._validate_key(key)
            removed.append(self.registry._value_key("storage", self.owner, key))
        self.registry.store.batch_settings(encoded, removed)

    def get_flow(self, flow_id: str, *, in_scope_only: bool) -> Mapping[str, Any]:
        if self.registry.store is None:
            raise PluginApiError("project flow history is unavailable")
        if not isinstance(flow_id, str) or not flow_id or not isinstance(in_scope_only, bool):
            raise PluginApiError("expected a flow ID and boolean in_scope_only")
        request_bytes = self.registry.store.body_size(flow_id, "request")
        response_bytes = self.registry.store.body_size(flow_id, "response")
        if request_bytes is None or response_bytes is None:
            raise PluginApiError("HTTP exchange not found")
        if request_bytes + response_bytes > 16 * 1024 * 1024:
            raise PluginApiError("exchange bodies exceed the 16 MiB snapshot limit")
        record = self.registry.store.get(flow_id)
        if record is None or record.type != "http":
            raise PluginApiError("HTTP exchange not found")
        predicate = self.registry.scope_predicate
        if in_scope_only and predicate and not predicate(
            record.scheme, record.host, record.port, record.path,
        ):
            raise PluginApiError("HTTP exchange is outside project scope")
        # Decode only a bounded preview. Base64 below preserves the captured bytes,
        # including compressed and binary bodies, independently of that preview.
        preview = replace(
            record, request_body=record.request_body[:16384],
            response_body=(record.response_body[:16384] if record.response_body is not None else None),
            request_original=None, request_auto_modified=None,
        ).detail(auto_decompress=False)
        preview.pop("request_variants", None)
        for side in ("request", "response"):
            body = getattr(record, f"{side}_body")
            preview[f"{side}_body_base64"] = (
                base64.b64encode(body).decode("ascii") if body is not None else None
            )
            preview[f"{side}_captured_bytes"] = len(body or b"")
            preview[f"{side}_preview_truncated"] = len(body or b"") > 16384
        preview["response_present"] = record.response_headers is not None or record.status_code is not None
        return preview

    def page_flows(
        self, *, limit: int, cursor: str | None, anchor: int | None,
        in_scope_only: bool, body_limit: int,
    ) -> Mapping[str, Any]:
        if self.registry.store is None:
            raise PluginApiError("project flow history is unavailable")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise PluginApiError("flow page limit must be between 1 and 100")
        if isinstance(body_limit, bool) or not isinstance(body_limit, int) or not 0 <= body_limit <= 65536:
            raise PluginApiError("flow body limit must be between 0 and 65536")
        if anchor is not None and (isinstance(anchor, bool) or not isinstance(anchor, int) or anchor < 0):
            raise PluginApiError("flow anchor must be a non-negative integer")
        # The public SDK returns copies of bounded snapshots, never FlowRecord
        # objects or direct access to the project's SQLite connection.
        from .addons.scanner import request_snapshot

        try:
            page = self.registry.store.page_summaries(
                limit=limit, cursor=cursor, anchor=anchor,
                scope_predicate=(self.registry.scope_predicate if in_scope_only else None),
            )
        except ValueError as exc:
            raise PluginApiError(str(exc)) from exc
        items: list[dict[str, Any]] = []
        for summary in page["items"]:
            preview = self.registry.store.get_preview(
                summary["id"], body_limit=body_limit
            )
            record = preview[0] if preview is not None else None
            if record is None or record.type != "http":
                continue
            snapshot = request_snapshot(record)
            snapshot["request_body"] = snapshot["request_body"][:body_limit]
            snapshot["response_body"] = snapshot["response_body"][:body_limit]
            items.append(snapshot)
        return {**page, "items": items}

    async def start_active_scan(
        self, check_id: str, flow_id: str, *, concurrency: int,
        requests_per_second: float,
    ) -> Mapping[str, Any]:
        qualified = f"{self.owner}.{check_id}"
        checks = self.registry.scan_handlers("active_scanners")
        if not any(check.id == qualified for check in checks):
            raise PluginApiError(f"active check is not enabled: {qualified}")
        if not isinstance(flow_id, str) or not flow_id:
            raise PluginApiError("a captured flow id is required")
        if self.registry.active_scan_start is None:
            raise PluginApiError("active scanner is unavailable")
        job = await self.registry.active_scan_start(
            flow_id, check_ids=[qualified], concurrency=concurrency,
            requests_per_second=requests_per_second,
        )
        return job.as_dict()

    def _resource_path(self, value: str, *, allow_empty: bool = False) -> Path:
        if not isinstance(value, str):
            raise PluginApiError("resource path must be a string")
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in value
            or (not allow_empty and (not value or value.endswith("/")))
        ):
            raise PluginApiError("resource path must stay inside resources/")
        if self.resource_root is None:
            raise PluginApiError("plugin has no packaged resources")
        root = self.resource_root.resolve()
        candidate = (root / path.as_posix()).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise PluginApiError("resource path must stay inside resources/") from exc
        return candidate

    def list_resources(self, prefix: str) -> Sequence[str]:
        if self.resource_root is None:
            return ()
        root = self.resource_root.resolve()
        if not root.is_dir():
            return ()
        start = self._resource_path(prefix, allow_empty=True) if prefix else root
        if not start.exists():
            return ()
        files = [start] if start.is_file() else start.rglob("*")
        return tuple(
            sorted(
                candidate.relative_to(root).as_posix()
                for candidate in files
                if candidate.is_file()
            )
        )

    def read_resource(self, path: str) -> bytes:
        candidate = self._resource_path(path)
        if not candidate.is_file():
            raise PluginApiError(f"plugin resource not found: {path}")
        size = candidate.stat().st_size
        if size > _MAX_RESOURCE_BYTES:
            raise PluginApiError("plugin resource exceeds 10 MiB")
        value = candidate.read_bytes()
        if len(value) > _MAX_RESOURCE_BYTES:
            raise PluginApiError("plugin resource exceeds 10 MiB")
        return value

    def register_action(
        self,
        action_id: str,
        title: str,
        handler: Callable[[Mapping[str, Any]], Any],
        *,
        locations: Sequence[ActionLocation],
        description: str | None,
    ) -> Disposable:
        if not title.strip() or not callable(handler):
            raise PluginApiError("an action needs a title and callable handler")
        allowed = {
            "global", "history", "flow", "request", "response", "replay", "fuzzer", "target", "plugin"
        }
        if not locations or any(location not in allowed for location in locations):
            raise PluginApiError("action has an unsupported location")
        return self.registry.register(
            self.owner,
            "actions",
            action_id,
            {
                "title": title,
                "description": description,
                "locations": list(dict.fromkeys(locations)),
            },
            handler,
        )

    def register_codec(
        self,
        codec_id: str,
        title: str,
        *,
        encode: Callable[[str], str] | None,
        decode: Callable[[str], str] | None,
    ) -> Disposable:
        if not callable(encode) and not callable(decode):
            raise PluginApiError("a codec needs an encode or decode function")
        self.registry._validate_local_id(codec_id, "codecs id")
        qualified = f"{self.owner}.{codec_id}"

        def guarded(handler: Callable[[str], str] | None) -> Callable[[str], str] | None:
            if handler is None:
                return None

            def invoke(value: str) -> str:
                self.registry.require_execution()
                return handler(value)

            return invoke

        codecs.register_codec(
            qualified,
            encode=guarded(encode),
            decode=guarded(decode),
        )
        try:
            return self.registry.register(
                self.owner,
                "codecs",
                codec_id,
                {
                    "title": title,
                    "directions": [
                        direction
                        for direction, function in (("encode", encode), ("decode", decode))
                        if callable(function)
                    ],
                },
                {"encode": encode, "decode": decode},
                on_dispose=lambda: codecs.unregister_codec(qualified),
            )
        except Exception:
            codecs.unregister_codec(qualified)
            raise

    def register_message_view(
        self,
        view_id: str,
        title: str,
        render: Callable[[Mapping[str, Any]], str | None | Awaitable[str | None]],
        *,
        apply: Callable[[str, Mapping[str, Any]], str | Awaitable[str]] | None,
        sides: Sequence[MessageSide],
        description: str | None,
    ) -> Disposable:
        if not isinstance(title, str) or not title.strip() or not callable(render):
            raise PluginApiError("a message view needs a title and render function")
        if apply is not None and not callable(apply):
            raise PluginApiError("message view apply must be callable")
        if (
            isinstance(sides, str)
            or not sides
            or any(side not in _MESSAGE_SIDES for side in sides)
        ):
            raise PluginApiError("message view sides must be 'request' and/or 'response'")
        return self.registry.register(
            self.owner,
            "message_views",
            view_id,
            {
                "title": title,
                "description": description,
                "sides": list(dict.fromkeys(sides)),
                "editable": apply is not None,
            },
            {"render": render, "apply": apply},
        )

    def register_payload_generator(
        self,
        generator_id: str,
        title: str,
        generator: Callable[[Mapping[str, Any]], Iterable[str] | Awaitable[Iterable[str]]],
        *,
        description: str | None,
    ) -> Disposable:
        if not callable(generator):
            raise PluginApiError("payload generator must be callable")
        return self.registry.register(
            self.owner,
            "payload_generators",
            generator_id,
            {"title": title, "description": description},
            generator,
        )

    def register_payload_processor(
        self,
        processor_id: str,
        title: str,
        processor: Callable[[str, Mapping[str, Any]], str | Awaitable[str]],
        *,
        description: str | None,
    ) -> Disposable:
        if not callable(processor):
            raise PluginApiError("payload processor must be callable")
        return self.registry.register(
            self.owner,
            "payload_processors",
            processor_id,
            {"title": title, "description": description},
            processor,
        )

    def define_settings(self, fields: Sequence[SettingDefinition]) -> Disposable:
        handles: list[Disposable] = []
        try:
            for field in fields:
                if field.kind == "enum" and not field.choices:
                    raise PluginApiError(f"enum setting {field.key!r} needs choices")
                if field.default is not None:
                    self.registry._validate_setting_value(field, field.default)
                handles.append(
                    self.registry.register(
                        self.owner,
                        "settings",
                        field.key,
                        {
                            "title": field.title,
                            "description": field.description,
                            "kind": field.kind,
                            "scope": field.scope,
                            "choices": list(field.choices),
                        },
                        field,
                    )
                )
        except Exception:
            for handle in reversed(handles):
                handle.dispose()
            raise
        def dispose_fields() -> None:
            for handle in reversed(handles):
                handle.dispose()

        return self.registry._remember(self.owner, Disposable(dispose_fields))

    def get_setting(self, key: str) -> Any:
        return self.registry.get_setting(self.owner, key)

    def set_setting(self, key: str, value: Any) -> None:
        self.registry.set_setting(self.owner, key, value)

    @staticmethod
    def _scope(scope: SettingScope) -> SettingScope:
        if scope not in ("project", "user"):
            raise PluginApiError("scope must be 'project' or 'user'")
        return scope

    def get_storage(self, key: str, default: Any, scope: SettingScope) -> Any:
        return self.registry.get_storage(self.owner, key, default, self._scope(scope))

    def set_storage(self, key: str, value: Any, scope: SettingScope) -> None:
        self.registry.set_storage(self.owner, key, value, self._scope(scope))

    def delete_storage(self, key: str, scope: SettingScope) -> None:
        self.registry.delete_storage(self.owner, key, self._scope(scope))

    def create_task(
        self, awaitable: Awaitable[Any], *, name: str | None
    ) -> Disposable:
        started = False

        async def managed() -> Any:
            nonlocal started
            self.registry.require_execution()
            started = True
            try:
                with self.registry.execution(self.owner):
                    return await awaitable
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.registry.append_exception(self.owner, "managed task", exc)
                raise

        task = asyncio.ensure_future(managed())
        def close_unstarted(done: asyncio.Future[Any]) -> None:
            if not started:
                close = getattr(awaitable, "close", None)
                if close is not None:
                    close()

        task.add_done_callback(close_unstarted)
        if isinstance(task, asyncio.Task):
            task.set_name(name or f"plugin-{self.owner}-task")
        return self.registry.track_task(self.owner, task)

    def register_passive_scan(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [Mapping[str, Any]],
            ScanIssue
            | Iterable[ScanIssue]
            | Awaitable[ScanIssue | Iterable[ScanIssue] | None]
            | None,
        ],
        *,
        description: str | None,
    ) -> Disposable:
        if not callable(handler):
            raise PluginApiError("passive scanner check must be callable")
        return self.registry.register(
            self.owner,
            "passive_scanners",
            check_id,
            {"title": title, "description": description, "mode": "passive"},
            handler,
        )

    def register_active_scan(
        self,
        check_id: str,
        title: str,
        handler: Callable[
            [ActiveScanContext],
            ScanIssue
            | Iterable[ScanIssue]
            | Awaitable[ScanIssue | Iterable[ScanIssue] | None]
            | None,
        ],
        *,
        description: str | None,
        request_level: bool,
    ) -> Disposable:
        if not callable(handler):
            raise PluginApiError("active scanner check must be callable")
        return self.registry.register(
            self.owner,
            "active_scanners",
            check_id,
            {"title": title, "description": description, "mode": "active", "request_level": request_level},
            handler,
        )
