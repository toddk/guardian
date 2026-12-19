"""Bounded, local inventory enrichment. No raw sockets or external name lookups."""
import asyncio
import csv
import logging
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import lru_cache
from ipaddress import IPv4Address
from pathlib import Path

import dns.exception
import dns.flags
import dns.message
from dns.rdtypes.ANY.PTR import PTR
from dns.rdtypes.IN.A import A

from guardian.collectors import Check, Neighbor, Probe, Watch, linux
from guardian.config import LABEL, Live

logger = logging.getLogger(__name__)

MAX_WATCHES = 8
MDNS = ("224.0.0.251", 5353)
SERVICES = "_services._dns-sd._udp.local."


@lru_cache(maxsize=1)
def vendors(path: Path = Path("/usr/share/ieee-data/oui.csv")) -> dict[str, str]:
    result = {}
    try:
        with path.open(encoding="utf-8", errors="replace", newline="") as file:
            for row in csv.reader(file):
                if len(row) >= 3 and re.fullmatch("[0-9A-Fa-f]{6}", row[1]):
                    result[row[1].lower()] = row[2][:100]
    except (OSError, csv.Error):
        return {}
    return result


def manufacturer(mac: str) -> str | None:
    if int(mac[:2], 16) & 3:  # Locally assigned and multicast addresses have no reliable OUI.
        return None
    return vendors().get(mac.replace(":", "")[:6].lower())


def hostname(value: str) -> str | None:
    name = value.lower().rstrip(".")
    if (len(name) <= 253 and name.endswith(".local")
            and all(LABEL.fullmatch(label) for label in name.split("."))):
        return name
    return None


def reply_name(packet: bytes, peer: IPv4Address, questions: dict[int, str]) -> str | None:
    try:
        msg = dns.message.from_wire(packet)
    except (dns.exception.DNSException, ValueError):
        return None
    question = questions.get(msg.id)
    if not question or not msg.flags & dns.flags.QR or msg.rcode():
        return None
    reverse = peer.reverse_pointer + "."
    for rr in [*msg.answer, *msg.additional]:
        if not rr.ttl:
            continue
        for record in rr:
            if (isinstance(record, PTR) and question == reverse
                    and str(rr.name).lower() == reverse):
                return hostname(str(record.target))
            if isinstance(record, A) and record.address == str(peer):
                return hostname(str(rr.name))
    return None


async def mdns_names(scope: Live, source: str, peers: list[str]) -> dict[str, str]:
    # Ephemeral source port requests legacy unicast replies. Never send follow-up
    # requests to names, ports or addresses provided by respondents.
    names: dict[str, str] = {}
    loop = asyncio.get_running_loop()
    questions: dict[int, str] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        sock.bind((source, 0))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(source))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        for name in [SERVICES, *(IPv4Address(ip).reverse_pointer + "." for ip in peers[:16])]:
            request = dns.message.make_query(name, "PTR", flags=0)
            questions[request.id] = name
            await loop.sock_sendto(sock, request.to_wire(), MDNS)
        try:
            async with asyncio.timeout(1):
                for _ in range(64):
                    packet, (ip, port) = await loop.sock_recvfrom(sock, 4096)
                    peer = IPv4Address(ip)
                    if port == 5353 and ip != source and scope.permitted(peer):
                        value = reply_name(packet, peer, questions)
                        if value:
                            names[ip] = value
        except TimeoutError:
            pass
    return names


def target(scope: Live, source: str, watch: Watch, rows: list[Neighbor]) -> str | None:
    if watch.interface != scope.interface:
        return None
    current = {item.ip for item in rows if item.mac == watch.mac}
    if len(current) > 1:
        return None
    ip = next(iter(current), watch.ip)
    try:
        address = IPv4Address(ip)
    except ValueError:
        return None
    if (ip == source or not scope.permitted(address) or
            any(item.ip == ip and item.mac != watch.mac for item in rows)):
        return None
    return ip


async def inventory(scope: Live, source: str, watches: list[Watch],
                    probe: Callable[[str], Awaitable[str]], offset: int = 0) -> list[Neighbor | Probe | Check]:
    if not scope.discovery:
        return []
    rows = linux.neighbors(scope)
    selected = watches[:MAX_WATCHES] if scope.monitoring else []
    planned = [(watch, target(scope, source, watch, rows)) for watch in selected]
    ips = {str(ip) for ip in scope.arp_targets if str(ip) != source}
    ips.update(ip for _, ip in planned if ip)
    # One ICMP echo prompts Linux to resolve an uncached on-link neighbor via ARP.
    # Reuse the result if the address was also selected for monitoring.
    limit = asyncio.Semaphore(4)

    async def measure(ip: str) -> tuple[str, str]:
        async with limit:
            return ip, await probe(ip)

    results = dict(await asyncio.gather(*(measure(ip) for ip in sorted(ips))))
    if ips:
        rows = linux.neighbors(scope)
    names: dict[str, str] = {}
    if scope.mdns:
        peers = sorted(ips | {r.ip for r in rows if r.ip != source})
        if peers:
            start = offset % len(peers)
            peers = peers[start:] + peers[:start]
        try:
            async with asyncio.timeout(2):
                names = await mdns_names(scope, source, peers)
        except OSError as exc:
            logger.warning("mDNS lookup unavailable (%s)", type(exc).__name__)
        rows = linux.neighbors(scope)
    records: list[Neighbor | Probe | Check] = []
    for item in rows:
        if item.ip == source:
            continue
        records.append(replace(item, hostname=names.get(item.ip), vendor_hint=manufacturer(item.mac),
                               source="arp_ping" if results.get(item.ip) == "ok" else item.source))
    for watch, ip in planned:
        if not ip or target(scope, source, watch, rows) != ip:
            records.append(Check(watch, ip or watch.ip, "unknown", "address_uncertain"))
            continue
        result = results[ip]
        if result == "ok" and not any(r.mac == watch.mac and r.ip == ip for r in rows):
            result = "unconfirmed_mac"
        status = result if result in ("ok", "timeout") else "unknown"
        records.append(Check(watch, ip, status, result if status == "unknown" else None))
    return records
