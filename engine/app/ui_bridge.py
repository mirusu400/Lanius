"""Ask the connected desktop UI to switch tabs or capture its window.

The engine has no window of its own. A request is broadcast on the event
stream; the first UI that answers through ``POST /api/ui/requests/{id}``
resolves it. Nothing here leaves the machine.
"""

from __future__ import annotations

import asyncio
import secrets
from typing import Any, get_args

from lanius_sdk import UiTab

# Settings and Plugins are left out of UiTab on purpose: they show tokens,
# keys and plugin controls that a plugin has no reason to put on screen.
UI_TABS: tuple[str, ...] = get_args(UiTab)
UI_REQUEST_TIMEOUT_SECONDS = 15.0
MAX_CAPTURE_BYTES = 32 * 1024 * 1024


class UiBridgeError(RuntimeError):
    """The UI is not connected, refused the request, or did not answer."""


class UiBridge:
    def __init__(self, broker: Any) -> None:
        self.broker = broker
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def request(
        self, action: str, params: dict[str, Any], *, owner: str,
        timeout: float = UI_REQUEST_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        if self.broker is None or self.broker.subscriber_count == 0:
            raise UiBridgeError("the Lanius window is not open")
        request_id = secrets.token_urlsafe(16)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            self.broker.publish(
                "ui.request",
                {"id": request_id, "action": action, "plugin": owner, **params},
            )
            try:
                result = await asyncio.wait_for(future, timeout)
            except TimeoutError:
                raise UiBridgeError("the Lanius window did not respond") from None
        finally:
            self._pending.pop(request_id, None)
        if not result.get("ok"):
            raise UiBridgeError(str(result.get("error") or "the Lanius window refused the request"))
        return result

    def resolve(self, request_id: str, result: dict[str, Any]) -> bool:
        """Deliver one answer; later answers for the same request are ignored."""

        future = self._pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(result)
        return True
