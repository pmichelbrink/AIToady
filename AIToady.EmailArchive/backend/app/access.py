"""Decide whether a request comes from the hosting machine.

Management features (extraction, indexing, job control) are only available to the host.
The check uses the TCP peer address, never client-supplied headers.
"""

import ipaddress
import socket
import time

from fastapi import HTTPException, Request

_CACHE: tuple[float, frozenset[str]] = (0.0, frozenset())
_TTL_SECONDS = 60.0


def _strip_scope(address: str) -> str:
    return address.split("%", 1)[0].lower()


def _host_addresses() -> frozenset[str]:
    """IP addresses assigned to this machine (refreshed every minute; DHCP can change them)."""
    global _CACHE
    now = time.monotonic()
    if now - _CACHE[0] < _TTL_SECONDS:
        return _CACHE[1]
    addresses = {"127.0.0.1", "::1"}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addresses.add(_strip_scope(str(info[4][0])))
    except OSError:
        pass
    _CACHE = (now, frozenset(addresses))
    return _CACHE[1]


def is_local_address(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(_strip_scope(host))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or str(ip) in _host_addresses()


def is_local(request: Request) -> bool:
    return is_local_address(request.client.host if request.client else None)


def require_local(request: Request) -> None:
    if not is_local(request):
        raise HTTPException(status_code=403, detail="This action is only available on the host machine.")
