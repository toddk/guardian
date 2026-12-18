import time
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from guardian.config import Settings, load
from guardian.engine import MIN_SAMPLES
from guardian.storage import database
from guardian.api.incidents import register_history
from guardian.api.investigations import register_investigations

Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


class Health(BaseModel):
    status: str


class Error(BaseModel):
    error: str


class Metric(BaseModel):
    id: int
    timestamp: datetime
    probe_type: str
    target: str
    resolver: str | None
    vantage: str
    status: str
    latency_ms: float | None
    error_code: str | None


class LatestMetric(Metric):
    baseline_samples: int = 0
    baseline_required: int = MIN_SAMPLES
    median_ms: float | None = None
    p95_ms: float | None = None


class Device(BaseModel):
    id: int
    display_name: str
    vendor_hint: str | None
    interface: str
    mac: str
    ip: str
    first_seen: datetime
    last_seen: datetime
    trust_status: str


class Observation(BaseModel):
    observed_at: datetime
    interface: str
    ip: str
    mac: str
    source: str
    confidence: str


class Detail(Device):
    observations: list[Observation]


class Freshness(BaseModel):
    job: str
    status: str
    completed_at: datetime | None
    stale: bool


class Overview(BaseModel):
    mode: str
    device_count: int
    open_incidents: int
    incident_count: int
    probes: list[LatestMetric]
    collectors: list[Freshness]


DEVICES = """
    SELECT d.*, (SELECT ip FROM device_observations WHERE device_id=d.id
        ORDER BY observed_at DESC, id DESC LIMIT 1) AS ip FROM devices d
"""


def error_response(code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=code, content=Error(error=message).model_dump())


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    config = settings or load()
    store = engine or database(config.database)
    app = FastAPI(title="Guardian", docs_url=None, redoc_url=None,
                  responses={code: {"model": Error} for code in (404, 422, 503)})
    register_history(app, store)
    register_investigations(app, store, config)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.exception_handler(StarletteError)
    async def http_error(_: Request, exc: StarletteError) -> JSONResponse:
        return error_response(exc.status_code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(422, "invalid_parameters")

    @app.exception_handler(SQLAlchemyError)
    async def unavailable(_: Request, exc: SQLAlchemyError) -> JSONResponse:
        return error_response(503, "database_unavailable")

    @app.get("/healthz")
    def health() -> Health:
        return Health(status="ok")

    def freshness() -> list[Freshness]:
        now = time.time()
        with store.connect() as db:
            states = {row.job: row for row in db.execute(text("SELECT * FROM collectors"))}
        result = []
        for job in config.intervals:
            if job == "inventory" and config.live and not config.live.discovery:
                continue
            row = states.get(job)
            completed = row.completed_at if row else None
            deadline = config.freshness_limit(job, row.retry_factor if row else 1)
            result.append(Freshness(job=job, status=row.status if row else "waiting",
                                    completed_at=completed,
                                    stale=completed is None or now - completed > deadline))
        return result

    @app.get("/readyz")
    def ready(response: Response) -> Health:
        with store.connect() as db:
            if db.scalar(text("SELECT version_num FROM alembic_version")) != "003":
                raise HTTPException(503, "migration_required")
            for table in ("devices", "device_observations", "probe_results", "incidents", "baselines",
                          "jobs", "agent_runs", "tool_executions"):
                db.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))
        jobs = freshness()
        if any(job.stale or job.status == "error" for job in jobs):
            response.status_code = 503
            return Health(status="collector_unavailable")
        return Health(status="degraded" if any(j.status != "ok" for j in jobs) else "ok")

    @app.get("/api/v1/overview")
    def overview() -> Overview:
        with store.connect() as db:
            count = db.execute(text("SELECT count(*) FROM devices")).scalar_one()
            rows = db.execute(text("""
                SELECT p.*, coalesce(b.sample_count,0) AS baseline_samples,
                       b.median AS median_ms, b.p95 AS p95_ms
                FROM collectors c JOIN probe_results p ON p.timestamp=c.completed_at
                LEFT JOIN baselines b ON b.metric=p.probe_type AND b.target=p.target
                    AND b.vantage=p.vantage AND b.resolver IS p.resolver
                WHERE (c.job='gateway' AND p.probe_type='gateway')
                   OR (c.job='external' AND p.probe_type IN ('dns','https'))
                ORDER BY p.id DESC LIMIT 9
            """)).mappings()
            probes = [LatestMetric.model_validate(row) for row in rows]
            total, active = db.execute(text("""
                SELECT count(*), count(*) FILTER (WHERE state='open') FROM incidents
            """)).one()
        scope = config.live
        if scope:
            probes = [
                p for p in probes if p.vantage == scope.interface and
                (p.target == str(scope.gateway) if p.probe_type == "gateway" else
                 p.target in scope.allowed_hosts and p.resolver == str(scope.resolver))
            ]
        return Overview(mode=config.mode, device_count=count, probes=probes, collectors=freshness(),
                        incident_count=total, open_incidents=active)

    @app.get("/api/v1/devices")
    def devices(limit: Limit = 50, offset: Offset = 0) -> list[Device]:
        with store.connect() as db:
            rows = db.execute(text(DEVICES + " ORDER BY last_seen DESC,id LIMIT :n OFFSET :i"),
                              {"n": limit, "i": offset}).mappings()
            return [Device.model_validate(row) for row in rows]

    @app.get("/api/v1/devices/{device_id}")
    def detail(device_id: int, limit: Limit = 50, offset: Offset = 0) -> Detail:
        if not 0 < device_id < 2**63:
            raise HTTPException(404, "device_not_found")
        with store.connect() as db:
            device = db.execute(text(DEVICES + " WHERE id=:id"), {"id": device_id}).mappings().first()
            if device is None:
                raise HTTPException(404, "device_not_found")
            rows = db.execute(text("""
                SELECT * FROM device_observations WHERE device_id=:id
                ORDER BY observed_at DESC,id DESC LIMIT :n OFFSET :i
            """), {"id": device_id, "n": limit, "i": offset}).mappings()
            return Detail.model_validate({**device, "observations": list(rows)})

    @app.get("/api/v1/metrics")
    def metrics(probe_type: Literal["gateway", "dns", "https"] | None = None,
                target: Annotated[str | None, Query(max_length=253)] = None,
                minutes: Annotated[int, Query(ge=1, le=20160)] = 60,
                limit: Limit = 200, offset: Offset = 0) -> list[Metric]:
        with store.connect() as db:
            rows = db.execute(text("""
                SELECT * FROM probe_results WHERE timestamp >= :since
                AND (:kind IS NULL OR probe_type=:kind) AND (:host IS NULL OR target=:host)
                ORDER BY timestamp DESC,id DESC LIMIT :n OFFSET :i
            """), {"since": time.time() - minutes * 60, "kind": probe_type, "host": target,
                   "n": limit, "i": offset}).mappings()
            return [Metric.model_validate(row) for row in rows]

    dist = Path("frontend/dist")
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
