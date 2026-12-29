"""Store only the latest bounded counter snapshot, outside the incident pipeline."""
import asyncio
import time
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import Connection, Engine, text

from guardian.adapters import REGISTRY, Adapter, Counter, Descriptor
from guardian.config import Settings
from guardian.preferences import apply, network, stored


class Snapshot(BaseModel):
    scope: list[str]
    attempted: float = Field(ge=0, lt=253402300799, allow_inf_nan=False)
    completed: float | None = Field(default=None, ge=0, lt=253402300799, allow_inf_nan=False)
    interval: int | None = None
    values: dict[str, Counter] = Field(default_factory=dict, max_length=16)
    changes: dict[str, Counter] = Field(default_factory=dict, max_length=16)
    error: Literal["unavailable", "timeout", "invalid_data"] | None = None


class Status(BaseModel):
    key: str
    state: Literal["waiting", "ready", "stale", "unavailable", "timeout", "invalid_data"]
    attempted: datetime | None = None
    completed: datetime | None = None
    interval: int | None = None
    values: dict[str, Counter] = Field(default_factory=dict)
    changes: dict[str, Counter] = Field(default_factory=dict)


def forget(db: Connection, key: str) -> None:
    db.execute(text("DELETE FROM network_events WHERE type='adapter_sample' AND dedupe_key=:key"),
               {"key": key})


def load(db: Connection, config: Settings, descriptor: Descriptor) -> Snapshot | None:
    raw = db.scalar(text("""
        SELECT evidence_refs FROM network_events WHERE type='adapter_sample' AND dedupe_key=:key
        ORDER BY id DESC LIMIT 1
    """), {"key": descriptor.key})
    if raw is None:
        return None
    try:
        sample = Snapshot.model_validate_json(raw)
    except ValidationError:
        return None
    keys = {field.key for field in descriptor.counters}
    if sample.scope != network(config) or (sample.completed is not None) != bool(sample.values):
        return None
    if any(values and values.keys() != keys for values in (sample.values, sample.changes)):
        return None
    return sample


def statuses(db: Connection, config: Settings, now: float) -> list[Status]:
    result = []
    for key in config.integrations:
        descriptor = REGISTRY[key].descriptor
        sample = load(db, config, descriptor)
        status = Status(key=key, state="waiting")
        if sample:
            stale = not 0 <= now-sample.attempted <= 2*descriptor.interval
            status = Status.model_validate({
                **sample.model_dump(), "key": key,
                "state": sample.error or ("stale" if stale else "ready"),
            })
        result.append(status)
    return result


async def collect(engine: Engine, base: Settings, adapter: Adapter) -> bool:
    # Refresh consent just before collection. Never hold a transaction during adapter I/O.
    with engine.connect() as db:
        row = db.execute(text("SELECT revision,overrides FROM administrator WHERE id=1")).one()
    config = apply(base, stored(base, row.overrides))
    descriptor = adapter.descriptor
    key = descriptor.key
    if key not in config.integrations:
        return False
    interface = config.live.interface if config.live else "demo0"
    reader = adapter.live if config.live else adapter.fixture
    sample = Snapshot(scope=network(config), attempted=time.time())
    try:
        async with asyncio.timeout(config.timeout_seconds):
            values = await reader(interface)
        if values.keys() != {field.key for field in descriptor.counters}:
            raise ValueError("unexpected counters")
        sample = Snapshot(scope=sample.scope, attempted=sample.attempted,
                          completed=time.time(), values=values)
    except TimeoutError:
        sample.error = "timeout"
    except (ValueError, TypeError):
        sample.error = "invalid_data"
    except Exception:  # noqa: BLE001 - isolate optional adapters at the worker boundary
        # An optional integration cannot expose exception text or stop other collectors.
        sample.error = "unavailable"

    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        if row.revision != db.scalar(text("SELECT revision FROM administrator WHERE id=1")):
            return False
        previous = load(db, config, descriptor)
        if previous and previous.completed is not None:
            if sample.error:
                if 0 <= sample.attempted - previous.completed < config.raw_days*86400:
                    sample.completed = previous.completed
                    sample.values = previous.values
            elif sample.completed and previous.values:
                elapsed = sample.completed - previous.completed
                deltas = {k: v-previous.values[k] for k, v in sample.values.items()}
                if 1 <= elapsed <= 2*descriptor.interval and min(deltas.values()) >= 0:
                    sample.changes = deltas
                    sample.interval = round(elapsed)
        forget(db, key)
        db.execute(text("""
            INSERT INTO network_events(type,severity,timestamp,dedupe_key,evidence_refs)
            VALUES ('adapter_sample','info',:now,:key,:data)
        """), {"now": sample.attempted, "key": key, "data": sample.model_dump_json()})
    return sample.error is None
