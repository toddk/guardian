import json
import time
from datetime import datetime
from ipaddress import IPv4Address
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, Engine, text

from guardian.api.auth import authorize
from guardian.collectors.discovery import MAX_WATCHES
from guardian.config import Settings
from guardian.preferences import effective
from guardian.services import MAX_LINKED_DEVICES, Monitor

Trust = Literal["approved", "unknown", "ignored"]
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


class Device(BaseModel):
    id: int
    display_name: str
    label: str
    category: str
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
    service_ids: list[int]

    @field_validator("service_ids", mode="before")
    @classmethod
    def decode_links(cls, value: str | list[int]) -> list[int]:
        return json.loads(value) if isinstance(value, str) else value


class ServiceOption(BaseModel):
    id: int
    name: str


class Inventory(BaseModel):
    items: list[Device]
    total: int
    address_query: str | None
    categories: list[str]
    services: list[ServiceOption]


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
    category: str
    trust_status: Trust
    monitored: bool


class Detail(Device):
    observations: list[Observation]
    checks: list[Reading]
    changes: list[Change]


ServiceIds = Annotated[list[Annotated[int, Field(strict=True, gt=0, lt=2**63)]], Field(max_length=20)]


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=40)
    category: str | None = Field(default=None, max_length=40)
    link_services: ServiceIds | None = None
    unlink_services: ServiceIds | None = None
    trust_status: Trust | None = None
    monitored: bool | None = Field(default=None, strict=True)

    @field_validator("display_name", "label", "category")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and not value.isprintable():
            raise ValueError("non-printable device text")
        return value


DEVICES = """
    SELECT d.*, (SELECT ip FROM device_observations WHERE device_id=d.id
        ORDER BY observed_at DESC, id DESC LIMIT 1) AS ip,
        (SELECT json_group_array(service_id) FROM service_devices WHERE device_id=d.id) AS service_ids,
        c.checked_at,c.status AS check_status,c.reason AS check_reason,
        EXISTS(SELECT 1 FROM incidents WHERE dedupe_key='device_reachability:'||d.id
               AND state='open') AS alert
    FROM devices d LEFT JOIN device_checks c ON c.id=(
        SELECT id FROM device_checks WHERE device_id=d.id AND checked_at>=d.monitor_since
        ORDER BY checked_at DESC LIMIT 1)
"""


FILTERS = """
    WHERE (:category IS NULL OR d.category = :category COLLATE NOCASE)
      AND (:trust IS NULL OR d.trust_status = :trust)
      AND (:monitored IS NULL OR d.monitored = :monitored)
      AND (:service IS NULL OR EXISTS (
          SELECT 1 FROM service_devices WHERE device_id=d.id AND service_id=:service))
      AND (:address IS NULL OR EXISTS (
          SELECT 1 FROM device_observations WHERE ip=:address AND device_id=d.id))
      AND (:address IS NOT NULL OR :q='' OR instr(lower(d.display_name),:q) OR instr(lower(d.label),:q)
        OR instr(lower(d.category),:q) OR instr(lower(d.hostname),:q)
        OR instr(lower(d.vendor_hint),:q) OR instr(lower(d.interface),:q)
        OR instr(lower(d.mac),:q) OR (:mac!='' AND instr(replace(lower(d.mac),':',''),:mac))
        OR instr((SELECT ip FROM device_observations WHERE device_id=d.id
                  ORDER BY observed_at DESC,id DESC LIMIT 1),:q)
        OR EXISTS (SELECT 1 FROM service_devices l JOIN services s ON s.id=l.service_id
                   WHERE l.device_id=d.id AND instr(lower(json_extract(s.config,'$.name')),:q)))
"""


def edit_links(db: Connection, device: int, add: list[int], remove: list[int], now: float) -> None:
    """Apply only this device's link changes, preserving all other service settings."""
    if len(set(add + remove)) != len(add) + len(remove):
        raise HTTPException(422, "invalid_service_links")
    for service in add + remove:
        key = {"id": service, "device": device}
        raw = db.scalar(text("SELECT config FROM services WHERE id=:id"), key)
        if raw is None:
            raise HTTPException(409, "service_changed")
        config = Monitor.model_validate_json(raw)
        if (device in config.devices) == (service in add):
            continue
        if service in add:
            if len(config.devices) >= MAX_LINKED_DEVICES:
                raise HTTPException(409, "service_device_limit")
            config.devices.append(device)
            db.execute(text("""
                INSERT INTO service_devices(service_id,device_id,linked_at) VALUES(:id,:device,:now)
            """), {**key, "now": now})
        else:
            config.devices.remove(device)
            db.execute(text("""
                DELETE FROM service_devices WHERE service_id=:id AND device_id=:device
            """), key)
        params = {"id": service, "now": now, "raw": config.model_dump_json()}
        # Link edits leave the poll schedule, in-flight checks and other devices' timelines intact.
        db.execute(text("UPDATE services SET config=:raw WHERE id=:id"), params)
        db.execute(text("""
            INSERT INTO service_changes(service_id,changed,action,config)
            VALUES(:id,:now,'edit',:raw)
        """), params)


def register_devices(app: FastAPI, store: Engine, config: Settings, token: str) -> None:
    @app.get("/api/v1/devices")
    def devices(limit: Limit = 50, offset: Offset = 0) -> list[Device]:
        with store.connect() as db:
            rows = db.execute(text(DEVICES + " ORDER BY d.last_seen DESC,d.id LIMIT :n OFFSET :i"),
                              {"n": limit, "i": offset}).mappings()
            return [Device.model_validate(row) for row in rows]

    @app.get("/api/v1/devices/inventory")
    def inventory(q: Annotated[str, Query(max_length=100)] = "",
                  category: Annotated[str | None, Query(max_length=40)] = None,
                  trust: Trust | None = None, monitored: bool | None = None,
                  service: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
                  limit: Limit = 20, offset: Offset = 0) -> Inventory:
        query = q.strip().lower()
        try:
            address = str(IPv4Address(query))
        except ValueError:
            address = None
        mac = query.replace(":", "").replace("-", "").replace(".", "")
        if len(mac) < 4 or not all(c in "0123456789abcdef" for c in mac):
            mac = ""
        params = {"q": query, "address": address, "mac": mac, "category": category, "trust": trust,
                  "monitored": monitored, "service": service, "n": limit, "i": offset}
        with store.connect() as db:
            db.exec_driver_sql("BEGIN")
            total = db.execute(text("SELECT count(*) FROM devices d " + FILTERS), params).scalar_one()
            rows = db.execute(text(DEVICES + FILTERS +
                                   " ORDER BY d.last_seen DESC,d.id LIMIT :n OFFSET :i"), params)
            items = [Device.model_validate(row) for row in rows.mappings()]
            categories = list(db.scalars(text("""
                SELECT DISTINCT category COLLATE NOCASE FROM devices
                WHERE category!='' ORDER BY category COLLATE NOCASE
            """)))
            services = [ServiceOption(id=r.id, name=r.name) for r in db.execute(text("""
                SELECT id,json_extract(config,'$.name') AS name FROM services ORDER BY name COLLATE NOCASE
            """))]
            return Inventory(items=items, total=total, address_query=address,
                             categories=categories, services=services)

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
            add = fields.pop("link_services", [])
            remove = fields.pop("unlink_services", [])
            params = {**current, **fields, "now": time.time()}
            edit_links(db, device_id, add, remove, params["now"])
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
                    UPDATE devices SET display_name=:display_name,label=:label,category=:category,
                        trust_status=:trust_status,
                        monitored=:monitored,monitor_since=:monitor_since WHERE id=:id
                """), params)
                db.execute(text("""
                    INSERT INTO device_changes(device_id,changed_at,display_name,label,category,trust_status,monitored)
                    VALUES (:id,:now,:display_name,:label,:category,:trust_status,:monitored)
                """), params)
            return Device.model_validate(db.execute(
                text(DEVICES + " WHERE d.id=:id"), key
            ).mappings().one())
