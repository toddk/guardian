"""Bounded, explicitly authorized external service adapters."""
import asyncio
import json
import os
import re
import time
from typing import Annotated, Literal, Protocol, Self
from xml.etree import ElementTree

import dns.exception
import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from guardian.collectors import linux
from guardian.collectors.live import Failure, classify, resolve
from guardian.config import LABEL, Settings, public

Source = Literal["website", "statuspage", "rss", "atom", "isdown"]
Status = Literal["operational", "degraded", "partial_outage", "major_outage",
                 "maintenance", "unknown", "stale", "reachable", "failed"]
PATHS = {"website": "/", "statuspage": "/api/v2/summary.json",
         "rss": "/history.rss", "atom": "/history.atom"}
MAX_LINKED_DEVICES = 32
BAD = ("degraded", "partial_outage", "major_outage", "failed")


class Monitor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    website: str = Field(default="", max_length=253)
    provider: Literal["statuspage", "rss", "atom", "isdown"] = "statuspage"
    status_host: str = Field(default="", max_length=253)
    minutes: int = Field(default=5, ge=2, le=1440)
    devices: list[Annotated[int, Field(gt=0, lt=2**63)]] = Field(default_factory=list, max_length=MAX_LINKED_DEVICES)
    notify_outage: bool = False
    notify_recovery: bool = False

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if not self.name.isprintable() or not (self.website or self.status_host):
            raise ValueError("missing service")
        if len(set(self.devices)) != len(self.devices):
            raise ValueError("duplicate device")
        for field in ("website", "status_host"):
            host = getattr(self, field)
            if not host:
                continue
            if field == "status_host" and self.provider == "isdown":
                if not LABEL.fullmatch(host):
                    raise ValueError("invalid service slug")
                continue
            labels = host.split(".")
            if (len(labels) < 2 or not labels[-1].isalpha()
                    or labels[-1] in {"local", "localhost", "internal", "lan", "home"}
                    or not all(LABEL.fullmatch(label) for label in labels)):
                raise ValueError("expected public hostname")
        return self

    def sources(self) -> list[Source]:
        result: list[Source] = []
        if self.website:
            result.append("website")
        if self.status_host:
            result.append(self.provider)
        return result


class Reading(BaseModel):
    source: Source
    status: Status
    detail: str = Field(max_length=300)
    latency_ms: float | None = None
    code: int | None = None
    notice_only: bool = Field(default=False, exclude=True)


class Adapter(Protocol):
    async def __call__(self, config: Monitor, source: Source, settings: Settings) -> Reading: ...


def parse(source: Source, body: bytes) -> Reading:
    if source in ("rss", "atom"):
        # No DTD, entities or alternate encodings. Titles are plain display text only.
        raw = body.decode("utf-8")
        if "<!" in raw.upper().replace("<![CDATA[", "") or "\x00" in raw:
            raise ValueError("unsupported XML")
        root = ElementTree.fromstring(raw)
        titles = [node.text for node in root.findall(".//{*}entry/{*}title" if source == "atom"
                                                     else ".//item/title") if node.text]
        return Reading(source=source, status="unknown", notice_only=True,
                       detail=("Latest notice · " + titles[0])[:300] if titles else "No notices")
    data = json.loads(body)
    if source == "isdown":
        value = data["data"]["attributes"]["status"]
        states: dict[str, Status] = {"ok": "operational", "minor": "degraded",
                                    "major": "major_outage"}
        state = states.get(value, "unknown")
        return Reading(source=source, status=state, detail="Third-party report")
    mapping: dict[str, Status] = {"none": "operational", "minor": "degraded",
                                  "major": "partial_outage", "critical": "major_outage",
                                  "maintenance": "maintenance"}
    state = mapping.get(data["status"]["indicator"], "unknown")
    incidents = data.get("incidents", [])
    active = [m for m in data.get("scheduled_maintenances", [])
              if m["status"] in ("in_progress", "verifying")]
    if state == "operational" and incidents:
        state = "unknown"
    elif state == "operational" and active:
        state = "maintenance"
    names = [i["name"] for i in (incidents + active)[:3]]
    names.extend(c["name"] for c in data.get("components", []) if c["status"] != "operational")
    detail = " · ".join(names[:5])[:300]
    return Reading(source=source, status=state,
                   detail="".join(c if c.isprintable() else " " for c in detail))


async def request(config: Monitor, source: Source, settings: Settings) -> Reading:
    scope = settings.live
    if not scope or source not in config.sources():
        raise ValueError("service disabled")
    host = config.website if source == "website" else config.status_host
    headers = {"Accept-Encoding": "identity"}
    if source == "isdown":
        key = os.getenv("GUARDIAN_ISDOWN_KEY", "")
        if not re.fullmatch(r"[!-~]{1,512}", key):
            return Reading(source=source, status="unknown", detail="IsDown key unavailable")
        host, path = "isdown.app", "/api/v2/services/" + config.status_host
        headers["Authorization"] = "Bearer " + key
    else:
        path = PATHS[source]
    headers["Host"] = host
    try:
        local = linux.source_address(scope)
    except (OSError, ValueError, RuntimeError):
        return Reading(source=source, status="unknown", detail="Interface unavailable")
    started = time.monotonic()
    try:
        addresses = await resolve(scope, host, local, settings.timeout_seconds)
    except (dns.exception.DNSException, Failure, OSError) as exc:
        return Reading(source=source, status="failed" if source == "website" else "unknown",
                       detail="DNS · " + classify(exc))
    if not addresses or not all(public(ip) and str(ip) != "168.63.129.16" for ip in addresses):
        return Reading(source=source, status="unknown", detail="Address blocked")
    dns_ms = round((time.monotonic()-started)*1000)
    transport = httpx.AsyncHTTPTransport(local_address=local, trust_env=False)
    async with (
        httpx.AsyncClient(transport=transport, timeout=settings.timeout_seconds,
                          trust_env=False, follow_redirects=False) as client,
        client.stream("HEAD" if source == "website" else "GET",
                      f"https://{addresses[0]}{path}", headers=headers,
                      extensions={"sni_hostname": host}) as response,
    ):
        code = response.status_code
        if source == "website":
            return Reading(source=source, status="reachable" if code < 400 else "failed",
                           code=code, detail=f"DNS {dns_ms} ms · HTTP {code}",
                           latency_ms=round((time.monotonic()-started)*1000, 1))
        if code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            return Reading(source=source, status="unknown", code=code, detail="Feed unavailable")
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > 262144:
                raise ValueError("feed too large")
            body.extend(chunk)
        return parse(source, bytes(body))


async def sample(config: Monitor, source: Source, settings: Settings,
                 adapter: Adapter = request) -> Reading:
    if not settings.live:
        if source in ("rss", "atom"):
            return Reading(source=source, status="unknown", detail="Simulated notice", notice_only=True)
        state: Status = "reachable" if source == "website" else (
            "partial_outage" if settings.fixture_outage else "operational")
        return Reading(source=source, status=state, detail="Simulated service check")
    try:
        async with asyncio.timeout(settings.timeout_seconds * 2):
            return await adapter(config, source, settings)
    except Exception:  # noqa: BLE001 - isolate provider and transport failures
        return Reading(source=source, status="failed" if source == "website" else "unknown",
                       detail="Check unavailable")
