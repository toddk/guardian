"""Only the explicit allowlist can override host configuration."""
import json
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Connection, Engine, text

from guardian.config import Settings

GENERAL = ("appliance", "timezone", "clock_24h", "device_alerts_enabled", "service_alerts_enabled")
FIELDS = (*GENERAL, "integrations", "gateway_seconds", "external_seconds", "inventory_seconds", "timeout_seconds",
          "agent_provider", "agent_model", "ollama_host", "ollama_model", "agent_auto",
          "muse_host", "muse_model",
          "agent_active_probes", "agent_seconds",
          "agent_token_limit", "agent_max_calls", "raw_days", "hourly_days", "incident_days")
LIVE = ("restriction_control", "allowed_hosts", "arp_targets", "discovery", "mdns", "monitoring")


def network(base: Settings) -> list[str]:
    live = base.live
    if not live:
        return []
    return [live.interface, str(live.cidr), str(live.gateway), str(live.resolver)]


def stored(base: Settings, raw: str) -> dict[str, Any]:
    changes: dict[str, Any] = json.loads(raw)
    if changes.pop("_network", None) != network(base):
        if changes.get("agent_provider") in ("ollama", "muse"):
            changes["agent_provider"] = "disabled"
        for key in (*LIVE, "integrations", "agent_active_probes", "ollama_host", "muse_host"):
            changes.pop(key, None)
    return changes


def options(config: Settings) -> dict[str, Any]:
    values = config.model_dump(mode="json")
    result = {key: values[key] for key in FIELDS}
    if config.live:
        result.update({key: values["live"][key] for key in LIVE})
    return result


def apply(base: Settings, changes: dict[str, Any]) -> Settings:
    if not changes:
        return base
    if changes.keys() - options(base).keys():
        raise ValueError("unsupported option")
    values = base.model_dump()
    for key, value in changes.items():
        if key in LIVE:
            values["live"][key] = value
        else:
            values[key] = value
    config = Settings.model_validate(values)
    if not config.appliance.isprintable():
        raise ValueError("invalid name")
    if config.timezone:
        try:
            ZoneInfo(config.timezone)
        except ZoneInfoNotFoundError:
            raise ValueError("unknown timezone") from None
    return config


def effective(engine: Engine, base: Settings) -> Settings:
    with engine.connect() as db:
        raw = db.execute(text("SELECT overrides FROM administrator WHERE id=1")).scalar_one()
    return apply(base, stored(base, raw))


def audit(db: Connection, action: str, fields: list[str] | None = None) -> None:
    db.execute(text("""
        INSERT INTO admin_events(occurred,action,fields) VALUES(:now,:action,:fields)
    """), {"now": time.time(), "action": action, "fields": json.dumps(fields or [])})
