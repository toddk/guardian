import json
import time
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import Connection, Engine, text

from guardian.agent.queue import enqueue
from guardian.agent.schema import Findings
from guardian.api.auth import admin_token, authorize, signed_in
from guardian.config import Settings
from guardian.diagnostics import EvidenceUnavailable, Report, diagnose
from guardian.engine import Rule, record
from guardian.preferences import effective


class Queued(BaseModel):
    job_id: int


class Attempt(BaseModel):
    id: int
    status: str
    model: str
    started_at: datetime
    ended_at: datetime | None
    error_code: str | None
    input_tokens: int
    output_tokens: int


class Job(BaseModel):
    id: int
    incident_id: int
    compared_at: datetime | None
    provider: str
    trigger: str
    created_at: datetime
    status: str
    next_attempt_at: datetime
    attempts: list[Attempt]


class Investigations(BaseModel):
    provider: str
    manual_enabled: bool
    jobs: list[Job]


class ToolExecution(BaseModel):
    tool: str
    decision: str
    arguments: dict[str, str | int]
    started_at: datetime
    duration_ms: int | None
    error_code: str | None
    result: list[dict[str, str | int | float | bool]]


class Audit(Attempt):
    incident_id: int
    job_id: int
    context: list[dict[str, str | int | float | bool]]
    outcome: Findings | None
    tools: list[ToolExecution]


CheckID = Annotated[int, Query(ge=1, lt=2**63)]
Limit = Annotated[int, Query(ge=1, le=20)]
Offset = Annotated[int, Query(ge=0, le=1000000)]


def report_for(db: Connection, config: Settings, device_id: int, check_id: int | None) -> Report:
    try:
        return diagnose(db, config, device_id, time.time(), check_id)
    except EvidenceUnavailable as error:
        raise HTTPException(404, str(error)) from error


def job_history(db: Connection, limit: int, offset: int, *, incident_id: int | None = None,
                device_id: int | None = None) -> list[Job]:
    rows = db.execute(text("""
        SELECT j.*, CASE WHEN e.type='device_review'
            THEN json_extract(e.evidence_refs,'$[0].timestamp') END AS compared_at
        FROM jobs j JOIN incidents i ON i.id=j.incident_id JOIN network_events e ON e.id=i.event_id
        WHERE i.id=:incident OR i.dedupe_key=:key
        ORDER BY j.id DESC LIMIT :n OFFSET :i
    """), {"incident": incident_id, "key": f"device_review:{device_id}" if device_id else None,
           "n": limit, "i": offset}).mappings()
    jobs = []
    for job in rows:
        runs = db.execute(text("""
            SELECT * FROM agent_runs WHERE job_id=:id ORDER BY id DESC LIMIT 3
        """), {"id": job["id"]}).mappings()
        jobs.append(Job.model_validate({**job, "attempts": list(runs)}))
    return jobs


def register_investigations(app: FastAPI, store: Engine, base: Settings) -> None:
    token = admin_token()

    def access(request: Request) -> tuple[Settings, bool]:
        config = effective(store, base)
        return config, config.agent_provider != "disabled" and (bool(token) or signed_in(request))

    @app.get("/api/v1/devices/{device_id}/diagnostics", response_model_exclude_none=True)
    def diagnostics(device_id: int, check_id: Annotated[int | None, Query(ge=1, lt=2**63)] = None) -> Report:
        config = effective(store, base)
        with store.connect() as db:
            db.exec_driver_sql("BEGIN")
            return report_for(db, config, device_id, check_id)

    @app.get("/api/v1/devices/{device_id}/investigations")
    def device_history(request: Request, device_id: int, limit: Limit = 5, offset: Offset = 0) -> Investigations:
        config, enabled = access(request)
        with store.connect() as db:
            if not 0 < device_id < 2**63 or not db.scalar(
                text("SELECT id FROM devices WHERE id=:id"), {"id": device_id}
            ):
                raise HTTPException(404, "device_not_found")
            return Investigations(provider=config.agent_provider, manual_enabled=enabled,
                                  jobs=job_history(db, limit, offset, device_id=device_id))

    @app.post("/api/v1/devices/{device_id}/investigate", status_code=202)
    def review(device_id: int, check_id: CheckID, request: Request,
               idempotency_key: Annotated[UUID, Header()]) -> Queued:
        config, enabled = access(request)
        if not enabled:
            raise HTTPException(403, "manual_investigations_disabled")
        authorize(request, token)
        if not 0 < device_id < 2**63:
            raise HTTPException(404, "device_not_found")
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            now = time.time()
            key = f"device_review:{device_id}"
            # One immutable observation per review. Deduplicate across snapshots.
            existing = db.execute(text("""
                SELECT j.id, json_extract(e.evidence_refs,'$[0].record_id') AS check_id
                FROM jobs j JOIN incidents i ON j.incident_id=i.id
                JOIN network_events e ON i.event_id=e.id
                WHERE i.dedupe_key=:key AND j.idempotency_key=i.id||':'||:request
            """), {"key": key, "request": str(idempotency_key)}).first()
            if existing:
                if existing.check_id != check_id:
                    raise HTTPException(409, "idempotency_key_reused")
                return Queued(job_id=existing.id)
            last = job_history(db, 1, 0, device_id=device_id)
            if last and last[0].status in ("queued", "running", "deferred"):
                raise HTTPException(409, "investigation_active")
            if last and last[0].created_at.timestamp() > now - 60:
                raise HTTPException(429, "investigation_cooldown")
            report = report_for(db, config, device_id, check_id)
            rule = Rule("device_review", str(device_id), f"Device #{device_id} review · {report.summary}",
                        report.next_steps[0], report.confidence)
            evidence = [s.model_dump(mode="json", exclude_none=True) for s in report.evidence]
            incident = record(db, rule, now, evidence, observed=True)
            return Queued(job_id=enqueue(db, incident, config.agent_provider, now,
                                         str(idempotency_key)))

    @app.post("/api/v1/incidents/{incident_id}/investigate", status_code=202)
    def investigate(incident_id: int, request: Request,
                    idempotency_key: Annotated[UUID, Header()]) -> Queued:
        config, enabled = access(request)
        if not enabled:
            raise HTTPException(403, "manual_investigations_disabled")
        authorize(request, token)
        if not 0 < incident_id < 2**63:
            raise HTTPException(404, "incident_not_found")
        now = time.time()
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            params = {"id": incident_id, "key": f"{incident_id}:{idempotency_key}", "now": now}
            key = db.scalar(text("SELECT dedupe_key FROM incidents WHERE id=:id"), params)
            if key is None or key.startswith("history_review:"):
                raise HTTPException(404, "incident_not_found")
            if key.startswith("device_review:"):
                raise HTTPException(409, "request_review_from_device")
            existing = db.scalar(text("SELECT id FROM jobs WHERE idempotency_key=:key"), params)
            if existing:
                return Queued(job_id=existing)
            if db.scalar(text("""
                SELECT id FROM jobs WHERE incident_id=:id
                  AND status IN ('queued','running','deferred')
            """), params):
                raise HTTPException(409, "investigation_active")
            if db.scalar(text("""
                SELECT 1 FROM jobs WHERE incident_id=:id AND trigger='manual'
                    AND created_at>:now-60 LIMIT 1
            """), params):
                raise HTTPException(429, "investigation_cooldown")
            return Queued(job_id=enqueue(db, incident_id, config.agent_provider, now,
                                         str(idempotency_key)))

    @app.get("/api/v1/incidents/{incident_id}/investigations")
    def history(request: Request, incident_id: int, limit: Limit = 5, offset: Offset = 0) -> Investigations:
        config, enabled = access(request)
        with store.connect() as db:
            if not 0 < incident_id < 2**63:
                raise HTTPException(404, "incident_not_found")
            key = db.scalar(text("SELECT dedupe_key FROM incidents WHERE id=:id"),
                            {"id": incident_id})
            if key is None or key.startswith("history_review:"):
                raise HTTPException(404, "incident_not_found")
            return Investigations(provider=config.agent_provider,
                                  manual_enabled=enabled and not key.startswith("device_review:"),
                                  jobs=job_history(db, limit, offset, incident_id=incident_id))

    @app.get("/api/v1/agent-runs/{run_id}")
    def audit(run_id: int) -> Audit:
        if not 0 < run_id < 2**63:
            raise HTTPException(404, "run_not_found")
        with store.connect() as db:
            row = db.execute(text("""
                SELECT r.*,j.incident_id FROM agent_runs r JOIN jobs j ON j.id=r.job_id
                WHERE r.id=:id
            """), {"id": run_id}).mappings().first()
            if row is None:
                raise HTTPException(404, "run_not_found")
            tools = db.execute(text("""
                SELECT * FROM tool_executions WHERE run_id=:id ORDER BY id
            """), {"id": run_id}).mappings()
            return Audit.model_validate({
                **row, "context": json.loads(row["context"]),
                "outcome": json.loads(row["outcome"]) if row["outcome"] else None,
                "tools": [{**t, "arguments": json.loads(t["arguments"]),
                           "result": json.loads(t["result"])} for t in tools],
            })
