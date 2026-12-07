"""Reject any camera address that is not on this machine's own network."""

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urlparse, urlunparse


class LanOnlyError(ValueError):
    pass


def _split_host_port(raw):
    text = raw.strip()
    if not text or any(ch.isspace() for ch in text):
        raise LanOnlyError("Enter the camera IP only")
    if "://" in text or "/" in text or "@" in text:
        raise LanOnlyError("Enter the camera IP only")
    if text.startswith("["):
        raise LanOnlyError("IPv6 is not supported")
    host, sep, port = text.rpartition(":")
    if sep and port.isdigit():
        if not host:
            raise LanOnlyError("Enter the camera IP only")
        return host, port
    return text, ""


# RFC1918, loopback, and link-local only. Python's ip.is_private also
# accepts documentation and other special-use ranges, which are not this LAN.
_LAN = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)


def _private(ip):
    return any(ip in net for net in _LAN)


def _check_ip(text):
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version != 4:
        raise LanOnlyError("IPv6 is not supported")
    if not _private(ip):
        raise LanOnlyError("Camera address must be a private LAN IP")
    return ip


def assert_lan_host(raw, resolver=None):
    """Return host:port for a private, loopback, or link-local address.

    A hostname is accepted only when every resolved IPv4 address is private.
    IPv6 answers are ignored. A name with no IPv4 address is rejected.
    """
    host, port = _split_host_port(raw)
    if _check_ip(host) is not None:
        return host if not port else f"{host}:{port}"
    lookup = resolver or socket.getaddrinfo
    try:
        answers = lookup(host, None)
    except socket.gaierror as exc:
        raise LanOnlyError("Camera hostname did not resolve") from exc
    v4 = []
    for item in answers:
        addr = item[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise LanOnlyError("Camera hostname did not resolve to an IP") from exc
        if ip.version == 4:
            v4.append(ip)
    if not v4:
        raise LanOnlyError("Camera hostname has no IPv4 address")
    for ip in v4:
        if not _private(ip):
            raise LanOnlyError("Camera hostname resolved to a public IP")
    # Use the address we checked, so a later DNS change cannot redirect the session.
    chosen = str(v4[0])
    return chosen if not port else f"{chosen}:{port}"


def pin_stream(
    url: str, resolver: Callable[..., object] | None = None
) -> str:
    """RTMP URL using the private IPv4 that was checked.

    An address that is already that IPv4 is returned unchanged.
    """
    parsed = urlparse(url)
    if (
        parsed.scheme != "rtmp"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise LanOnlyError("Stream URL is not RTMP")
    pinned = assert_lan_host(parsed.hostname, resolver=resolver)
    host = pinned.split(":", 1)[0]
    if parsed.hostname == host:
        return url
    port = f":{parsed.port}" if parsed.port else ""
    return urlunparse(parsed._replace(netloc=host + port))
