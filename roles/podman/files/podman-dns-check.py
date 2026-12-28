#!/usr/bin/env python3
"""Verify aardvark-dns is actively forwarding UDP DNS queries.

aardvark-dns < 1.17 (Debian 13) never watches /etc/resolv.conf, and >= 1.17
(Tumbleweed) loses its single-file inotify watch on atomic replacement across a
link blip, leaving its upstream list empty and silently dropping forwarded
queries until SIGHUP or restart.

Exits 0 whenever aardvark-dns is not running, no non-internal bridge gateway is
registered, /etc/resolv.conf has no nameserver, or the host's own upstream
nameservers do not return a valid root NS answer (so a WAN or router outage
never pages as an aardvark-dns failure). Exits 1 when host upstream DNS answers
while an active non-internal aardvark-dns gateway fails to return a valid answer
across two attempts.
"""

from __future__ import annotations

import ipaddress
import secrets
import selectors
import socket
import struct
import sys
import time
from pathlib import Path

# Real rootful hosts use /run/containers/networks/aardvark-dns; inside a user
# namespace (such as Incus containers) podman/netavark falls back to
# /run/containers/storage/networks/aardvark-dns.
AARDVARK_DIRS = (
    Path("/run/containers/networks/aardvark-dns"),
    Path("/run/containers/storage/networks/aardvark-dns"),
)
PID_FILENAME = "aardvark.pid"
RESOLV_CONF = Path("/etc/resolv.conf")
DNS_PORT = 53
# Pass 1 uses a short timeout to keep a wedged run's activating window small
# against SystemdUnitFailed; pass 2 matches glibc's 5s RES_TIMEOUT (and
# aardvark-dns's sequential failover budget across a dead primary nameserver).
FIRST_PROBE_TIMEOUT = 1.5
DNS_TIMEOUT = 5.0
RETRY_DELAY = 0.5
DNS_HEADER_LEN = 12
DNS_MAX_PACKET = 4096
DNS_FLAGS_RD = 0x0100
DNS_FLAG_QR = 0x8000
DNS_FLAG_TC = 0x0200
DNS_RCODE_MASK = 0x000F
DNS_TYPE_NS = 2
DNS_CLASS_IN = 1
MAX_NAMESERVERS = 3


def aardvark_running(aardvark_dir: Path) -> bool:
    try:
        pid = (
            (aardvark_dir / PID_FILENAME)
            .read_text(encoding="utf-8", errors="replace")
            .strip()
        )
    except OSError:
        return False
    if not (pid.isascii() and pid.isdigit()) or pid.startswith("0"):
        return False
    try:
        comm = (
            Path(f"/proc/{pid}/comm")
            .read_text(encoding="utf-8", errors="replace")
            .strip()
        )
    except OSError:
        return False
    return comm == "aardvark-dns"


def active_aardvark_dir() -> Path | None:
    for candidate in AARDVARK_DIRS:
        if aardvark_running(candidate):
            return candidate
    return None


def discover_gateways(aardvark_dir: Path) -> list[tuple[Path, str]]:
    try:
        entries = sorted(aardvark_dir.iterdir())
    except OSError:
        return []
    seen: set[str] = set()
    gateways: list[tuple[Path, str]] = []
    for entry in entries:
        if entry.name == PID_FILENAME or entry.name.endswith("%int"):
            continue
        try:
            if not entry.is_file():
                continue
            with entry.open(encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().strip()
        except OSError:
            continue
        if not first_line:
            continue
        # Line 1 format: <bind_ip>[,<bind_ip>...][ <custom_dns>[,...]]
        for raw_ip in first_line.split()[0].split(","):
            try:
                ip = str(ipaddress.ip_address(raw_ip))
            except ValueError:
                continue
            if ip not in seen:
                seen.add(ip)
                gateways.append((entry, ip))
    return gateways


def host_nameservers() -> list[str]:
    try:
        lines = RESOLV_CONF.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    servers: list[str] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        match line.split():
            case ["nameserver", addr, *_]:
                try:
                    ipaddress.ip_address(addr)
                except ValueError:
                    continue
                servers.append(addr)
                if len(servers) >= MAX_NAMESERVERS:
                    break
    return servers


def open_probe_socket(server: str) -> tuple[socket.socket, int] | None:
    try:
        infos = socket.getaddrinfo(
            server,
            DNS_PORT,
            type=socket.SOCK_DGRAM,
            flags=socket.AI_NUMERICHOST | socket.AI_NUMERICSERV,
        )
    except OSError:
        return None
    if not infos:
        return None
    family, socktype, proto, _, sockaddr = infos[0]
    txid = secrets.randbits(16)
    query = struct.pack(
        "!HHHHHHBHH",
        txid,
        DNS_FLAGS_RD,
        1,
        0,
        0,
        0,
        0,
        DNS_TYPE_NS,
        DNS_CLASS_IN,
    )
    try:
        sock = socket.socket(family, socktype, proto)
    except OSError:
        return None
    try:
        sock.settimeout(0.0)
        sock.connect(sockaddr)
        sock.send(query)
    except OSError:
        sock.close()
        return None
    return sock, txid


def classify_reply(packet: bytes, expected_txid: int) -> bool | None:
    """Classify a UDP datagram against expected_txid.

    Returns True for a valid NOERROR reply carrying answers (or TC=1), False
    for a matching-txid error/empty reply (SERVFAIL, REFUSED, NXDOMAIN, NODATA),
    and None for an unrelated packet that should be ignored.
    """
    if len(packet) < DNS_HEADER_LEN:
        return None
    resp_txid, flags, _qdcount, ancount = struct.unpack("!HHHH", packet[:8])
    if resp_txid != expected_txid or (flags & DNS_FLAG_QR) == 0:
        return None
    return (flags & DNS_RCODE_MASK) == 0 and (ancount > 0 or (flags & DNS_FLAG_TC) != 0)


def read_probe_reply(
    sel: selectors.BaseSelector,
    key: selectors.SelectorKey,
) -> str | None:
    sock = key.fileobj
    server, expected_txid = key.data
    try:
        resp = sock.recv(DNS_MAX_PACKET)
    except BlockingIOError:
        return None
    except OSError:
        sel.unregister(sock)
        return None
    verdict = classify_reply(resp, expected_txid)
    if verdict is None:
        return None
    sel.unregister(sock)
    return server if verdict else None


def probe_servers(
    servers: list[str],
    *,
    timeout: float,
    stop_on_first: bool = False,
) -> set[str]:
    answered: set[str] = set()
    sockets: list[socket.socket] = []
    try:
        with selectors.DefaultSelector() as sel:
            for server in servers:
                opened = open_probe_socket(server)
                if opened is None:
                    continue
                sock, txid = opened
                sockets.append(sock)
                sel.register(sock, selectors.EVENT_READ, (server, txid))

            deadline = time.monotonic() + timeout
            while sel.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                for key, _ in sel.select(timeout=remaining):
                    replied = read_probe_reply(sel, key)
                    if replied is not None:
                        answered.add(replied)
                        if stop_on_first:
                            return answered
    finally:
        for sock in sockets:
            sock.close()
    return answered


def upstream_answers() -> bool:
    nameservers = host_nameservers()
    return bool(nameservers) and bool(
        probe_servers(nameservers, timeout=DNS_TIMEOUT, stop_on_first=True)
    )


def main() -> int:
    aardvark_dir = active_aardvark_dir()
    if aardvark_dir is None:
        return 0
    gateways = discover_gateways(aardvark_dir)
    if not gateways or not upstream_answers():
        return 0

    answered = probe_servers([gw for _, gw in gateways], timeout=FIRST_PROBE_TIMEOUT)
    failing = [item for item in gateways if item[1] not in answered]
    if not failing:
        return 0

    # Retry once after a short pause with the full 5s budget so a single dropped
    # UDP packet, mid-probe uplink blip, or sequential upstream failover inside
    # aardvark-dns does not leave the unit failed across the 20m timer interval.
    time.sleep(RETRY_DELAY)
    if not aardvark_running(aardvark_dir) or not upstream_answers():
        return 0

    retried = probe_servers([gw for _, gw in failing], timeout=DNS_TIMEOUT)
    if not aardvark_running(aardvark_dir):
        return 0

    failed = False
    for config_path, gateway in failing:
        if gateway in retried or not config_path.is_file():
            continue
        print(
            f"podman-dns-check: gateway {gateway} ({config_path.name}) "
            "did not return a valid DNS answer",
            file=sys.stderr,
        )
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
