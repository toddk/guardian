from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Neighbor:
    name: str
    interface: str
    ip: str
    mac: str
    source: str
    hostname: str | None = None
    vendor_hint: str | None = None


@dataclass(frozen=True)
class Watch:
    device_id: int
    interface: str
    mac: str
    ip: str
    since: float


@dataclass(frozen=True)
class Check:
    watch: Watch
    ip: str
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class Probe:
    probe_type: str
    target: str
    vantage: str
    resolver: str | None
    status: str
    latency_ms: float | None
    error_code: str | None = None


class Collector(Protocol):
    async def collect(self, job: str) -> list[Neighbor | Probe | Check]: ...
