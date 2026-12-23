import time
from datetime import datetime
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import Connection, Engine, text

from guardian.api.auth import authorize
from guardian.config import Settings
from guardian.services import Monitor, Reading


class Check(Reading):
    checked: datetime


class LinkedDevice(BaseModel):
    id: int
    display_name: str
    label: str
    category: str
    hostname: str | None
    mac: str
    ip: str | None


class Service(Monitor):
    linked_devices: list[LinkedDevice]
    id: int
    latest: list[Check]
    opened: int | None
    recovered: int | None


class Change(BaseModel):
    service_id: int
    changed: datetime
    action: str
    config: Monitor


class Saved(BaseModel):
    id: int


Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=1000000)]


def current(db: Connection, now: float) -> list[Service]:
    # Fetch only linked devices, independent of the current inventory page.
    links: dict[int, list[LinkedDevice]] = {}
    for link in db.execute(text("""
        SELECT l.service_id,d.id,d.display_name,d.label,d.category,d.hostname,d.mac,
               (SELECT ip FROM device_observations WHERE device_id=d.id
                ORDER BY observed_at DESC,id DESC LIMIT 1) AS ip
        FROM service_devices l JOIN devices d ON d.id=l.device_id
        ORDER BY d.display_name COLLATE NOCASE,d.id
    """)).mappings():
        links.setdefault(link["service_id"], []).append(LinkedDevice.model_validate(link))
    result = []
    for row in db.execute(text("SELECT * FROM services ORDER BY id LIMIT 20")):
        cfg = Monitor.model_validate_json(row.config)
        latest = []
        params = {"id": row.id, "key": f"service:{row.id}:%"}
        for source in cfg.sources():
            sample = db.execute(text("""
                SELECT * FROM service_checks WHERE service_id=:id AND source=:source
                ORDER BY checked DESC LIMIT 1
            """), {**params, "source": source}).mappings().first()
            if sample:
                item = Check.model_validate(sample)
                if now - sample["checked"] > 2*cfg.minutes*60 + 60:
                    item.status = "stale"
                latest.append(item)
        opened, recovered = db.execute(text("""
            SELECT max(id) FILTER(WHERE state='open'),max(id) FILTER(WHERE state='recovered')
            FROM incidents WHERE dedupe_key LIKE :key
        """), params).one()
        result.append(Service(**cfg.model_dump(), id=row.id, latest=latest,
                              linked_devices=links.get(row.id, []),
                              opened=opened, recovered=recovered))
    return result


def register_services(app: FastAPI, engine: Engine, settings: Settings, token: str) -> None:
    @app.get("/api/v1/services")
    def services() -> list[Service]:
        with engine.connect() as db:
            db.exec_driver_sql("BEGIN")
            return current(db, time.time())

    @app.get("/api/v1/services/changes")
    def changes(limit: Limit = 20, offset: Offset = 0) -> list[Change]:
        with engine.connect() as db:
            return [Change(service_id=r.service_id, changed=r.changed, action=r.action,
                           config=Monitor.model_validate_json(r.config))
                    for r in db.execute(text("""
                        SELECT * FROM service_changes ORDER BY id DESC LIMIT :n OFFSET :i
                    """), {"n": limit, "i": offset})]

    @app.get("/api/v1/services/{service_id}/history")
    def history(service_id: int, limit: Limit = 20, offset: Offset = 0) -> list[Check]:
        if not 0 < service_id < 2**63:
            raise HTTPException(404, "service_not_found")
        with engine.connect() as db:
            return [Check.model_validate(r) for r in db.execute(text("""
                SELECT * FROM service_checks WHERE service_id=:id ORDER BY checked DESC,id DESC
                LIMIT :n OFFSET :i
            """), {"id": service_id, "n": limit, "i": offset}).mappings()]

    def mutate(request: Request, service: int | None, config: Monitor | None) -> Saved:
        authorize(request, token)
        if config and settings.live and request.headers.get("X-Guardian-Authorize") != "monitor":
            raise HTTPException(403, "authorization_required")
        now = time.time()
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if service is None:
                assert config
                if db.execute(text("SELECT count(*) FROM services")).scalar_one() >= 20:
                    raise HTTPException(409, "service_limit")
                service = db.execute(text("""
                    INSERT INTO services(config,changed,due) VALUES(:raw,:now,:now) RETURNING id
                """), {"raw": config.model_dump_json(), "now": now}).scalar_one()
                action = "create"
            else:
                if not 0 < service < 2**63:
                    raise HTTPException(404, "service_not_found")
                params = {"id": service, "key": f"service:{service}:%", "now": now}
                raw = db.scalar(text("SELECT config FROM services WHERE id=:id"), params)
                if not raw:
                    raise HTTPException(404, "service_not_found")
                old = Monitor.model_validate_json(raw)
                action = "edit" if config else "remove"
                if not config or (old.website, old.status_host, old.provider) != (
                        config.website, config.status_host, config.provider):
                    db.execute(text("DELETE FROM rule_state WHERE key LIKE :key"), params)
                    db.execute(text("""
                        UPDATE incidents SET state='observed',updated_at=:now
                        WHERE dedupe_key LIKE :key AND state='open'
                    """), params)
                    db.execute(text("DELETE FROM service_checks WHERE service_id=:id"), params)
                if config:
                    db.execute(text("""
                        UPDATE services SET config=:raw,changed=:now,due=min(due,:deadline)
                        WHERE id=:id
                    """), {**params, "raw": config.model_dump_json(),
                           "deadline": now + config.minutes * 60})
                    db.execute(text("DELETE FROM service_devices WHERE service_id=:id"), params)
                else:
                    db.execute(text("DELETE FROM services WHERE id=:id"), params)
            if config:
                for device in config.devices:
                    if not db.scalar(text("SELECT id FROM devices WHERE id=:id"), {"id": device}):
                        raise HTTPException(422, "unknown_device")
                    db.execute(text("""
                        INSERT INTO service_devices(service_id,device_id,linked_at)
                        VALUES(:id,:device,:now)
                    """), {"id": service, "device": device, "now": now})
            db.execute(text("""
                INSERT INTO service_changes(service_id,changed,action,config)
                VALUES (:id,:now,:action,:raw)
            """), {"id": service, "now": now, "action": action,
                   "raw": config.model_dump_json() if config else raw})
            return Saved(id=service)

    @app.post("/api/v1/services", status_code=201)
    def create(request: Request, config: Monitor) -> Saved:
        return mutate(request, None, config)

    @app.patch("/api/v1/services/{service_id}")
    def edit(request: Request, service_id: int, config: Monitor) -> Saved:
        return mutate(request, service_id, config)

    @app.post("/api/v1/services/{service_id}/remove")
    def remove(request: Request, service_id: int) -> Saved:
        return mutate(request, service_id, None)
