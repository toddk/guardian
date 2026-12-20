import fcntl
import re
import socket
import struct
import sys
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from guardian.collectors import Neighbor
from guardian.config import Live


def source_address(scope: Live, *, inventory: bool = False, connected_only: bool = False) -> str:
    if sys.platform != "linux":
        raise RuntimeError("Live mode requires Linux")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        request = struct.pack("256s", scope.interface.encode("ascii"))
        address = IPv4Address(fcntl.ioctl(sock, 0x8915, request)[20:24])  # SIOCGIFADDR
        if connected_only or (inventory and scope.active_inventory):
            mask = IPv4Address(fcntl.ioctl(sock, 0x891B, request)[20:24])  # SIOCGIFNETMASK
            connected = IPv4Network(f"{address}/{mask}", strict=False)
            if not scope.cidr.subnet_of(connected):
                raise ValueError("authorized scope exceeds the directly connected subnet")
    if not scope.permitted(address) or address == scope.gateway:
        raise ValueError("interface address outside authorized scope or equal to gateway")
    return str(address)


def neighbors(scope: Live, table: Path = Path("/proc/net/arp")) -> list[Neighbor]:
    if not scope.discovery:
        return []
    results = []
    with table.open() as rows:
        for row in rows:
            fields = row.split()
            if len(fields) != 6 or fields[-1] != scope.interface:
                continue
            ip, _, flags, mac, _, interface = fields
            try:
                if not int(flags, 16) & 2 or not scope.permitted(IPv4Address(ip)):
                    continue
            except ValueError:
                continue
            if (not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac)
                    or mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1):
                continue
            results.append(Neighbor("Unlabeled device", interface, ip, mac.lower(), "linux_arp"))
            if len(results) >= 254:
                break
    return results
