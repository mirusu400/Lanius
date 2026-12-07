"""Keep proxy clients away from the engine's management listener."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Callable
from weakref import WeakValueDictionary

from mitmproxy import http
from mitmproxy.proxy.mode_specs import UpstreamMode
from mitmproxy.proxy.server import ConnectionHandler
from mitmproxy.proxy.server_hooks import ServerConnectionHookData

from ..config import Settings
from ..management import management_host, numeric_host

BLOCKED = "Proxy access to the Lanius management listener is blocked"


class ManagementGuardAddon:
    def __init__(
        self, settings: Settings, handler_for: Callable[[str], ConnectionHandler | None]
    ) -> None:
        self.settings = settings
        self.handler_for = handler_for
        # Retain the handler selected for this dial across proxy restarts.
        self._dialing: WeakValueDictionary[str, ConnectionHandler] = (
            WeakValueDictionary()
        )

    def allows_http(self, flow: http.HTTPFlow) -> bool:
        request = flow.request
        return request.port != self.settings.api_port or not any(
            management_host(host, self.settings.api_host)
            for host in (request.host, request.pretty_host)
        )

    def http_connect(self, flow: http.HTTPFlow) -> None:
        # A delegated CONNECT can carry opaque TCP. Only the upstream proxy
        # knows which socket a hostname ultimately names. On the management
        # port require a concrete non-management IP for this kind of tunnel.
        request = flow.request
        delegated_name = (
            request.port == self.settings.api_port
            and isinstance(flow.client_conn.proxy_mode, UpstreamMode)
            and numeric_host(request.host) is None
        )
        if flow.killable and (delegated_name or not self.allows_http(flow)):
            flow.kill()

    def requestheaders(self, flow: http.HTTPFlow) -> None:
        # In upstream mode the physical socket is the next proxy. Also check
        # the requested destination and Host, including edits on reused sockets.
        if not self.allows_http(flow) and flow.killable:
            flow.kill()

    def request(self, flow: http.HTTPFlow) -> None:
        self.requestheaders(flow)

    async def server_connect(self, data: ServerConnectionHookData) -> None:
        server = data.server
        if server.error or not server.address or server.transport_protocol != "tcp":
            return
        host, port = server.address
        if port != self.settings.api_port:
            return
        handler = self.handler_for(data.client.id)
        if handler is None or management_host(host, self.settings.api_host):
            server.error = BLOCKED
            return
        try:
            if numeric_host(host) is None:
                answers = await asyncio.get_running_loop().getaddrinfo(
                    host, port, type=socket.SOCK_STREAM
                )
                if not answers or any(
                    management_host(str(addr[0]), self.settings.api_host)
                    for _, _, _, _, addr in answers
                ):
                    server.error = BLOCKED
                    return
            self._dialing[server.id] = handler
        except (OSError, RuntimeError, UnicodeError, ValueError) as exc:
            server.error = (
                f"Cannot verify destination on the Lanius management port: {exc}"
            )

    def server_connected(self, data: ServerConnectionHookData) -> None:
        # mitmproxy may get a different DNS answer at dial time. The connected
        # hook runs before OpenConnectionCompleted and before any bytes are sent.
        # Leave address selection, connection pooling and TLS identity intact.
        server = data.server
        handler = self._dialing.pop(server.id, None)
        if handler is None:
            return
        if server.peername and not management_host(
            server.peername[0], self.settings.api_host
        ):
            return
        writer = handler.transports[server].writer
        assert writer is not None
        server.error = BLOCKED
        writer.close()

    def server_connect_error(self, data: ServerConnectionHookData) -> None:
        self._dialing.pop(data.server.id, None)
