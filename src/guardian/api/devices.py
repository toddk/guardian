import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine, text

from guardian.api.auth import authorize
from guardian.collectors.discovery import MAX_WATCHES
from guardian.config import Settings
from guardian.preferences import effective

Trust = Literal["approved", "unknown", "ignored"]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


class Device(BaseModel):
    id: int
    display_name: str
    label: str
    vendor_hint: str | None
    hostname: str | None
    interface: str
    mac: str
    ip: str
    first_seen: datetime
    last_seen: datetime
    trust_status: Trust
    monitored: bool
    checked_at: datetime | None
    check_status: str | None
    check_reason: str | None
    alert: bool


class Observation(BaseModel):
    observed_at: datetime
    interface: str
    ip: str
    mac: str
    source: str
    confidence: str
    hostname: str | None
    previous_ip: str | None


class Reading(BaseModel):
    id: int
    checked_at: datetime
    status: str
    ip: str
    reason: str | None


class Change(BaseModel):
    changed_at: datetime
    display_name: str
    label: str
    trust_status: Trust
    monitored: bool


class Detail(Device):
    observations: list[Observation]
    checks: list[Reading]
    changes: list[Change]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=40)
    trust_status: Trust | None = None
    monitored: bool | None = Field(default=None, strict=True)

    @field_validator("display_name", "label")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("non-printable device text")
        return value


DEVICES = """
    SELECT d.*, (SELECT ip FROM device_observations WHERE device_id=d.id
        ORDER BY observed_at DESC, id DESC LIMIT 1) AS ip,
        c.checked_at,c.status AS check_status,c.reason AS check_reason,
        EXISTS(SELECT 1 FROM incidents WHERE dedupe_key='device_reachability:'||d.id
               AND state='open') AS alert
    FROM devices d LEFT JOIN device_checks c ON c.id=(
        SELECT id FROM device_checks WHERE device_id=d.id AND checked_at>=d.monitor_since
        ORDER BY checked_at DESC LIMIT 1)
"""


def register_devices(app: FastAPI, store: Engine, config: Settings, token: str) -> None:
    @app.get("/api/v1/devices")
    def devices(limit: Limit = 50, offset: Offset = 0) -> list[Device]:
        with store.connect() as db:
            rows = db.execute(text(DEVICES + " ORDER BY d.last_seen DESC,d.id LIMIT :n OFFSET :i"),
                              {"n": limit, "i": offset}).mappings()
            return [Device.model_validate(row) for row in rows]

    @app.get("/api/v1/devices/{device_id}")
    def detail(device_id: int, limit: Limit = 50, offset: Offset = 0) -> Detail:
        if not 0 < device_id < 2**63:
            raise HTTPException(404, "device_not_found")
        params = {"id": device_id, "n": limit, "i": offset}
        with store.connect() as db:
            device = db.execute(text(DEVICES + " WHERE d.id=:id"), params).mappings().first()
            if device is None:
                raise HTTPException(404, "device_not_found")
            histories = {"observations": list(db.execute(text("""
                SELECT o.*, (SELECT ip FROM device_observations prev
                    WHERE prev.device_id=o.device_id AND (prev.observed_at,prev.id)<(o.observed_at,o.id)
                    ORDER BY observed_at DESC,id DESC LIMIT 1) AS previous_ip
                FROM device_observations o WHERE o.device_id=:id
                ORDER BY observed_at DESC,id DESC LIMIT :n OFFSET :i
            """), params).mappings())}
            for key, table, stamp in (
                ("checks", "device_checks", "checked_at"),
                ("changes", "device_changes", "changed_at"),
            ):
                histories[key] = list(db.execute(text(f"""
                    SELECT * FROM {table} WHERE device_id=:id
                    ORDER BY {stamp} DESC,id DESC LIMIT :n OFFSET :i
                """), params).mappings())
            return Detail.model_validate({**device, **histories})

    @app.patch("/api/v1/devices/{device_id}")
    def edit(device_id: int, update: Edit, request: Request) -> Device:
        authorize(request, token)
        current_settings = effective(store, config)
        if not 0 < device_id < 2**63:
            raise HTTPException(404, "device_not_found")
        fields = update.model_dump(exclude_none=True)
        if not fields or fields.keys() != update.model_fields_set:
            raise HTTPException(422, "invalid_parameters")
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            key = {"id": device_id}
            current = db.execute(text("SELECT * FROM devices WHERE id=:id"), key).mappings().first()
            if current is None:
                raise HTTPException(404, "device_not_found")
            params = {**current, **fields, "now": time.time()}
            changed = any(current[k] != v for k, v in fields.items())
            if current["monitored"] != params["monitored"]:
                if params["monitored"]:
                    if not current_settings.monitoring:
                        raise HTTPException(403, "monitoring_disabled")
                    count = db.scalar(text("SELECT count(*) FROM devices WHERE monitored=1"))
                    if count is not None and count >= MAX_WATCHES:
                        raise HTTPException(409, "monitor_limit")
                    params["monitor_since"] = params["now"]
                else:
                    params["monitor_since"] = None
                    # Stop tracking the alert without claiming a successful recovery.
                    db.execute(text("""
                        UPDATE incidents SET state='observed',updated_at=:now
                        WHERE dedupe_key='device_reachability:'||:id AND state='open'
                    """), params)
                db.execute(text("DELETE FROM rule_state WHERE key='device_reachability:'||:id"), key)
            if changed:
                db.execute(text("""
                    UPDATE devices SET display_name=:display_name,label=:label,trust_status=:trust_status,
                        monitored=:monitored,monitor_since=:monitor_since WHERE id=:id
                """), params)
                db.execute(text("""
                    INSERT INTO device_changes(device_id,changed_at,display_name,label,trust_status,monitored)
                    VALUES (:id,:now,:display_name,:label,:trust_status,:monitored)
                """), params)
            return Device.model_validate(db.execute(
                text(DEVICES + " WHERE d.id=:id"), key
            ).mappings().one())
