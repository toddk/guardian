import json
import os
import secrets
import time
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import Engine, text

from guardian.agent.queue import enqueue
from guardian.agent.schema import Findings
from guardian.config import Settings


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


def register_investigations(app: FastAPI, store: Engine, config: Settings) -> None:
    token = os.getenv("GUARDIAN_ADMIN_TOKEN", "")
    enabled = config.agent_provider != "disabled" and len(token) >= 32 and token.isascii()

    @app.post("/api/v1/incidents/{incident_id}/investigate", status_code=202)
    def investigate(incident_id: int, request: Request,
                    idempotency_key: Annotated[UUID, Header()]) -> Queued:
        if not enabled:
            raise HTTPException(403, "manual_investigations_disabled")
        supplied = request.headers.get("authorization", "").encode()
        if not secrets.compare_digest(supplied, f"Bearer {token}".encode()):
            raise HTTPException(401, "unauthorized")
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers['host']}":
            raise HTTPException(403, "invalid_origin")
        if not 0 < incident_id < 2**63:
            raise HTTPException(404, "incident_not_found")
        now = time.time()
        with store.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            params = {"id": incident_id, "key": f"{incident_id}:{idempotency_key}", "now": now}
            if not db.scalar(text("SELECT id FROM incidents WHERE id=:id"), params):
                raise HTTPException(404, "incident_not_found")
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
    def history(incident_id: int, limit: Annotated[int, Query(ge=1, le=20)] = 5,
                offset: Annotated[int, Query(ge=0, le=1000000)] = 0) -> Investigations:
        with store.connect() as db:
            if not 0 < incident_id < 2**63 or not db.scalar(
                text("SELECT id FROM incidents WHERE id=:id"), {"id": incident_id}
            ):
                raise HTTPException(404, "incident_not_found")
            rows = db.execute(text("""
                SELECT * FROM jobs WHERE incident_id=:id ORDER BY id DESC LIMIT :n OFFSET :i
            """), {"id": incident_id, "n": limit, "i": offset}).mappings()
            jobs = []
            for job in rows:
                runs = db.execute(text("""
                    SELECT * FROM agent_runs WHERE job_id=:id ORDER BY id DESC LIMIT 3
                """), {"id": job["id"]}).mappings()
                jobs.append(Job.model_validate({**job, "attempts": list(runs)}))
            return Investigations(provider=config.agent_provider, manual_enabled=enabled, jobs=jobs)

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
