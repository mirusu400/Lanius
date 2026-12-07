"""Address checks for the engine's REST, MCP and WebSocket listener."""

from __future__ import annotations

import ipaddress
import socket

import psutil
from starlette.requests import HTTPConnection

from .config import Settings


def numeric_host(host: str) -> str | None:
    """Canonical socket address, including mapped IPv6 and legacy IPv4 forms."""
    if ":" in host:
        try:
            address = ipaddress.IPv6Address(host.partition("%")[0])
        except ValueError:
            return None
        return str(address.ipv4_mapped or address)
    try:
        return socket.inet_ntoa(socket.inet_aton(host))
    except (ValueError, OSError):
        return None


def management_host(host: str, bind_host: str) -> bool:
    host = host.lower().rstrip(".")
    if host in {"localhost", bind_host.lower().rstrip(".")}:
        return True
    address = numeric_host(host)
    if address is None:
        return False
    ip = ipaddress.ip_address(address)
    if ip.is_loopback or ip.is_unspecified or address == numeric_host(bind_host):
        return True
    # A wildcard or named bind may serve the API on a LAN interface too.
    if numeric_host(bind_host) in {None, "0.0.0.0", "::"}:
        try:
            interfaces = psutil.net_if_addrs()
        except (OSError, RuntimeError):
            return True  # Cannot rule out a local interface on this port.
        return any(
            numeric_host(entry.address) == address
            for entries in interfaces.values()
            for entry in entries
            if entry.family in (socket.AF_INET, socket.AF_INET6)
        )
    return False


def valid_management_host(request: HTTPConnection, settings: Settings) -> bool:
    # Match the complete authority. Parsing only the part before a colon
    # would confuse bracketed IPv6, malformed ports or userinfo with a host.
    hosts = {"localhost", "127.0.0.1", "::1", settings.api_host.lower()}
    if local := request.scope.get("server"):
        # Uvicorn supplies the accepted socket's address, including the
        # particular interface used when listening on a wildcard address.
        if numeric_host(local[0]) is not None:
            hosts.add(local[0].lower())
    authorities = {f"[{host}]" if ":" in host else host for host in hosts}
    values = request.headers.getlist("host")
    return len(values) == 1 and values[0].lower() in (
        authorities | {f"{host}:{settings.api_port}" for host in authorities}
    )
