import os
import time
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from guardian.adapters.runtime import Status, statuses
from guardian.api.admin import register_admin
from guardian.api.assistant import register_assistant
from guardian.api.auth import admin_token, require_read, signed_in
from guardian.api.devices import register_devices
from guardian.api.incidents import register_history
from guardian.api.investigations import register_investigations
from guardian.api.services import register_services
from guardian.config import Settings, load
from guardian.engine import MIN_SAMPLES
from guardian.preferences import effective
from guardian.restrictions import DNS, KINDS, assess
from guardian.storage import database

Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=1_000_000)]


class Health(BaseModel):
    status: str


class Release(BaseModel):
    mode: str
    build: int | None
    complete: bool
    oldest: datetime | None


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


class Freshness(BaseModel):
    job: str
    status: str
    completed_at: datetime | None
    stale: bool


class Comparison(BaseModel):
    signal: bool | None
    summary: str
    checks: list[Metric]


class Overview(BaseModel):
    integrations: list[Status]
    restriction: Comparison | None
    enrolled: bool
    signed_in: bool
    appliance: str
    timezone: str
    clock_24h: bool
    device_alerts_enabled: bool
    service_alerts_enabled: bool
    version: str
    build: int | None
    mode: str
    discovery: bool
    mdns: bool
    arp_target_count: int
    monitoring: bool
    device_alerts: list[int]
    device_edits: bool
    device_count: int
    open_incidents: int
    incident_count: int
    probes: list[LatestMetric]
    collectors: list[Freshness]


def error_response(code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=code, content=Error(error=message).model_dump())


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    config = settings or load()
    store = engine or database(config.database)
    with (Path(__file__).resolve().parents[3] / "pyproject.toml").open("rb") as manifest:
        version = tomllib.load(manifest)["project"]["version"]
    build_number = os.getenv("GUARDIAN_BUILD")
    build = int(build_number) if build_number else None
    app = FastAPI(title="Guardian", version=version, docs_url=None, redoc_url=None,
                  openapi_url=None, dependencies=[Depends(require_read)],
                  responses={code: {"model": Error} for code in (404, 422, 503)})
    token = admin_token()
    register_admin(app, store, config, token)
    register_assistant(app, store, config)
    register_devices(app, store, config, token)
    register_services(app, store, config, token)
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

    def freshness(config: Settings) -> list[Freshness]:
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
            if db.scalar(text("SELECT version_num FROM alembic_version")) != "007":
                raise HTTPException(503, "migration_required")
            db.execute(text("SELECT category FROM devices LIMIT 0"))
            db.execute(text("SELECT category FROM device_changes LIMIT 0"))
            db.execute(text("SELECT linked_at FROM service_devices LIMIT 0"))
            for table in ("devices", "device_observations", "device_checks", "device_changes",
                          "probe_results", "network_events", "incidents", "baselines",
                          "hourly_metrics", "rule_state", "services", "service_devices",
                          "service_checks", "service_changes", "administrator", "admin_events",
                          "jobs", "agent_runs", "tool_executions"):
                db.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))
        jobs = [j for j in freshness(effective(store, config)) if j.job != "restriction"]
        if any(job.stale or job.status == "error" for job in jobs):
            response.status_code = 503
            return Health(status="collector_unavailable")
        return Health(status="degraded" if any(j.status != "ok" for j in jobs) else "ok")

    @app.get("/api/v1/overview")
    def overview(request: Request, response: Response) -> Overview:
        response.headers["Cache-Control"] = "no-store"
        active_config = effective(store, config)
        authenticated = signed_in(request)
        with store.connect() as db:
            enrolled = bool(db.scalar(text("SELECT verifier IS NOT NULL FROM administrator WHERE id=1")))
            alerts = list(db.scalars(text("""
                SELECT id FROM incidents WHERE state='open'
                AND dedupe_key LIKE 'device_reachability:%' ORDER BY id DESC LIMIT 8
            """)))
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
                WHERE dedupe_key NOT LIKE 'history_review:%'
            """)).one()
            integrations = statuses(db, active_config, time.time())
            scope = active_config.live
            comparison = None
            if scope and scope.restriction_control:
                expected = {(kind, scope.allowed_hosts[0], str(scope.gateway if kind.startswith("router")
                             else scope.resolver)) for kind in DNS}
                raw = db.execute(text("""
                    SELECT p.* FROM collectors c JOIN probe_results p ON p.timestamp=c.completed_at
                    WHERE c.job='restriction' AND c.status!='error' AND p.vantage=:interface
                    ORDER BY p.id
                """), {"interface": scope.interface}).mappings()
                checks = [dict(r) for r in raw if r["probe_type"] in KINDS]
                if (len(checks) != len(KINDS) or
                        {(r["probe_type"], r["target"], r["resolver"]) for r in checks}
                        != expected | {("direct_https", scope.restriction_control, None)}):
                    checks = []
                result = assess(checks)
                comparison = Comparison(signal=result.signal, summary=result.summary,
                                        checks=[Metric.model_validate(r) for r in checks])
        if scope:
            probes = [
                p for p in probes if p.vantage == scope.interface and
                (p.target == str(scope.gateway) if p.probe_type == "gateway" else
                 p.target in scope.allowed_hosts and p.resolver == str(scope.resolver))
            ]
        return Overview(integrations=integrations, restriction=comparison, version=version, build=build, mode=config.mode,
                        appliance=active_config.appliance, timezone=active_config.timezone,
                        clock_24h=active_config.clock_24h, signed_in=authenticated, enrolled=enrolled,
                        device_alerts_enabled=active_config.device_alerts_enabled,
                        service_alerts_enabled=active_config.service_alerts_enabled,
                        device_count=count, probes=probes, collectors=freshness(active_config),
                        discovery=not scope or scope.discovery, mdns=bool(scope and scope.mdns),
                        arp_target_count=len(scope.arp_targets) if scope else 0,
                        monitoring=active_config.monitoring, device_edits=bool(token) or authenticated,
                        device_alerts=alerts,
                        incident_count=total, open_incidents=active)

    @app.get("/releasez")
    def release(request: Request) -> Release:
        # The updater runs inside the API container without an owner's credentials.
        info = overview(request, Response())
        expected = {"gateway", "external"}
        if info.discovery:
            expected.add("inventory")
        required = [c for c in info.collectors if c.job != "restriction"]
        complete = ({p.probe_type for p in info.probes} == {"gateway", "dns", "https"}
                    and {c.job for c in required} == expected
                    and all(c.completed_at and not c.stale for c in required))
        oldest = min((c.completed_at for c in required if c.completed_at), default=None)
        return Release(mode=info.mode, build=build, complete=complete, oldest=oldest)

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
