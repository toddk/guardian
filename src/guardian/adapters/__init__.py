"""Built-in read-only adapters. Neither paths nor executable names come from the UI."""
import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Counter = Annotated[int, Field(strict=True, ge=0, lt=2**64)]
Reader = Callable[[str], Awaitable[dict[str, int]]]


class Capability(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    label: str


class Descriptor(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    title: str
    description: str
    interval: int = Field(ge=60, le=3600)
    counters: tuple[Capability, ...] = Field(min_length=1, max_length=16)


@dataclass(frozen=True)
class Adapter:
    descriptor: Descriptor
    live: Reader
    fixture: Reader


INTERFACE = Descriptor(
    key="interface", title="Network interface counters", interval=60,
    description="Read packet, error and drop counters on Guardian’s configured interface. "
                "No packet contents, device identities or external requests.",
    counters=tuple(Capability(key=key, label=label) for key, label in (
        ("rx_packets", "Packets received"), ("tx_packets", "Packets sent"),
        ("rx_errors", "Receive errors"), ("tx_errors", "Send errors"),
        ("rx_dropped", "Receive drops"), ("tx_dropped", "Send drops"),
    )),
)


def read_interface(interface: str, root: Path = Path("/sys/class/net")) -> dict[str, int]:
    # The interface comes exclusively from the validated host configuration.
    if not interface or Path(interface).name != interface or interface in (".", ".."):
        raise ValueError("invalid interface")
    counters = {}
    for field in INTERFACE.counters:
        with (root / interface / "statistics" / field.key).open("rb") as stream:
            value = stream.read(22).strip()
        if not value.isdigit() or len(value) > 20:
            raise ValueError("invalid counter")
        counters[field.key] = int(value)
    return counters


async def interface_stats(interface: str) -> dict[str, int]:
    return await asyncio.to_thread(read_interface, interface)


async def simulated_stats(interface: str) -> dict[str, int]:
    tick = int(time.monotonic())
    return {"rx_packets": 8*tick, "tx_packets": 5*tick, "rx_errors": 0, "tx_errors": 0,
            "rx_dropped": 0, "tx_dropped": 0}


REGISTRY = {INTERFACE.key: Adapter(INTERFACE, interface_stats, simulated_stats)}
