import os
import re
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from guardian.adapters import REGISTRY

PRIVATE = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def public(ip: IPv4Address) -> bool:
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["fixture", "live"] = "fixture"
    data_dir: Path = Path("data")
    appliance: str = Field(default="Guardian", min_length=1, max_length=48)
    timezone: str = Field(default="", max_length=80)
    clock_24h: bool = Field(default=False, strict=True)
    device_alerts_enabled: bool = Field(default=True, strict=True)
    service_alerts_enabled: bool = Field(default=True, strict=True)
    integrations: tuple[str, ...] = ()
    agent_model: str = Field(default="", pattern=r"^[a-zA-Z0-9._-]{0,80}$")
    gateway_seconds: int = Field(default=30, ge=5, le=3600)
    external_seconds: int = Field(default=60, ge=10, le=3600)
    inventory_seconds: int = Field(default=300, ge=10, le=86400)
    timeout_seconds: float = Field(default=3, ge=0.5, le=8)
    ollama_host: str = Field(default="", max_length=15)
    ollama_model: str = Field(
        default="qwen3:8b", max_length=80,
        pattern=(r"^([a-zA-Z0-9][a-zA-Z0-9._-]*/)?[a-zA-Z0-9][a-zA-Z0-9._-]*"
                 r"(:[a-zA-Z0-9][a-zA-Z0-9._-]*)?$"),
    )
    muse_host: str = Field(default="", max_length=15)
    muse_model: str = Field(default="glimmer_1_5", max_length=80,
                            pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    agent_provider: Literal["disabled", "fake", "openai", "ollama", "muse"] = "disabled"
    agent_auto: bool = Field(default=True, strict=True)
    agent_active_probes: bool = Field(default=False, strict=True)
    agent_token_limit: int = Field(default=32000, ge=1, le=100000)
    agent_seconds: float = Field(default=60, ge=0.1, le=60)
    agent_max_calls: int = Field(default=8, ge=1, le=8)
    fixture_outage: bool = Field(default=False, strict=True)
    raw_days: int = Field(default=14, ge=1, le=3650)
    hourly_days: int = Field(default=90, ge=1, le=3650)
    incident_days: int = Field(default=180, ge=1, le=3650)
    live: "Live | None" = None

    @model_validator(mode="after")
    def check_mode(self) -> Self:
        if len(set(self.integrations)) != len(self.integrations) or set(self.integrations) - REGISTRY.keys():
            raise ValueError("unknown or duplicate integration")
        if (self.mode == "live") != (self.live is not None):
            raise ValueError("live settings required only in live mode")
        if self.agent_provider == "openai" and self.mode != "live":
            raise ValueError("cloud investigations require live mode")
        if self.agent_provider == "ollama" and not self.ollama_host:
            raise ValueError("Ollama requires an authorized laptop address")
        if self.agent_provider == "muse" and not self.muse_host:
            raise ValueError("Muse Inference requires an authorized laptop address")
        if self.ollama_host:
            host = IPv4Address(self.ollama_host)
            if not self.live or not self.live.permitted(host) or host == self.live.gateway:
                raise ValueError("Ollama must be on the authorized LAN")
        if self.muse_host:
            host = IPv4Address(self.muse_host)
            if not self.live or not self.live.permitted(host) or host == self.live.gateway:
                raise ValueError("Muse Inference must be on the authorized LAN")
        if "cloud" in self.ollama_model.lower():
            raise ValueError("choose a local Ollama model")
        if self.live and self.fixture_outage:
            raise ValueError("fixture outages are disabled in live mode")
        if self.live and self.live.active_inventory and self.inventory_seconds < 60:
            raise ValueError("active inventory requires inventory_seconds >= 60")
        return self

    @property
    def monitoring(self) -> bool:
        return not self.live or self.live.monitoring

    def freshness_limit(self, job: str, retry_factor: int) -> float:
        inventory_budget = 12 if self.live and self.live.active_inventory else 0
        return (self.intervals[job] * retry_factor * 1.1
                + max(10, 3 * self.timeout_seconds) + inventory_budget)

    @property
    def database(self) -> Path:
        return self.data_dir / f"{self.mode}.sqlite3"

    @property
    def intervals(self) -> dict[str, int]:
        intervals = {"gateway": self.gateway_seconds, "external": self.external_seconds,
                     "inventory": self.inventory_seconds}
        if self.live and self.live.restriction_control:
            intervals["restriction"] = max(60, self.external_seconds)
        return intervals


class Live(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    cidr: IPv4Network
    interface: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}$")
    gateway: IPv4Address
    resolver: IPv4Address
    allowed_hosts: tuple[str, ...] = Field(min_length=2, max_length=4)
    restriction_control: Literal["", "1.1.1.1", "8.8.8.8"] = ""
    discovery: bool = Field(default=False, strict=True)

    arp_targets: tuple[IPv4Address, ...] = Field(default=(), max_length=16)
    mdns: bool = Field(default=False, strict=True)
    monitoring: bool = Field(default=False, strict=True)

    @property
    def active_inventory(self) -> bool:
        return bool(self.arp_targets or self.mdns or self.monitoring)

    def permitted(self, ip: IPv4Address) -> bool:
        return ip in self.cidr and ip not in (self.cidr.network_address, self.cidr.broadcast_address)

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if not (24 <= self.cidr.prefixlen <= 30 and
                any(self.cidr.subnet_of(net) for net in PRIVATE) and self.permitted(self.gateway)):
            raise ValueError("require a private /24 to /30 with a usable gateway")
        if self.active_inventory and not self.discovery:
            raise ValueError("enable discovery before enabling active inventory")
        if len(set(self.arp_targets)) != len(self.arp_targets) or any(
            not self.permitted(ip) or ip == self.gateway for ip in self.arp_targets
        ):
            raise ValueError("use unique, in-scope device addresses for arp_targets")
        if not public(self.resolver):
            raise ValueError("require an explicitly approved public IPv4 DNS resolver")
        if len(set(self.allowed_hosts)) != len(self.allowed_hosts):
            raise ValueError("duplicate hosts")
        for host in self.allowed_hosts:
            labels = host.split(".")
            if (len(host) > 253 or len(labels) < 2 or not labels[-1].isalpha()
                    or not all(LABEL.fullmatch(label) for label in labels)):
                raise ValueError("expected lowercase DNS hostnames without URLs or ports")
        return self


def load() -> Settings:
    path = os.getenv("GUARDIAN_CONFIG")
    if not path:
        return Settings()
    try:
        return Settings.model_validate(yaml.safe_load(Path(path).read_text()))
    except (ValueError, yaml.YAMLError, OSError) as exc:
        # YAML and validation errors can include entire input lines or mappings.
        raise ValueError(f"Invalid Guardian configuration ({type(exc).__name__})") from None
