"""Reject any camera address that is not on this machine's own network."""

import ipaddress
import socket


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


def _private(ip):
    return ip.is_private or ip.is_loopback or ip.is_link_local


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
