"""SQLite is the source of truth for ownership, deduplication and retries."""
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text

from guardian.config import Settings

MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class Claim:
    job: int
    incident: int
    run: int
    attempt: int


def enqueue(db: Connection, incident: int, provider: str, now: float,
            request_id: str | None = None) -> int:
    if provider == "disabled":
        raise ValueError("investigations disabled")
    args = {"incident": incident, "now": now, "provider": provider,
            "source": "manual" if request_id else "automatic",
            "key": f"{incident}:{request_id or 'opening'}"}
    db.execute(text("""
        INSERT INTO jobs(incident_id,provider,trigger,created_at,status,next_attempt_at,idempotency_key)
        VALUES (:incident,:provider,:source,:now,'queued',:now,:key)
        ON CONFLICT DO NOTHING
    """), args)
    return db.execute(text("""
        SELECT id FROM jobs WHERE idempotency_key=:key OR
          (incident_id=:incident AND status IN ('queued','running','deferred'))
        ORDER BY (idempotency_key=:key) DESC LIMIT 1
    """), args).scalar_one()


def claim(engine: Engine, config: Settings, model: str, now: float) -> Claim | None:
    if config.agent_provider == "disabled":
        return None
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        expired = db.execute(text("""
            SELECT id,attempts FROM jobs WHERE status='running' AND lease_until<=:now
        """), {"now": now}).first()
        if expired:
            db.execute(text("""
                UPDATE tool_executions SET error_code='lease_expired'
                WHERE duration_ms IS NULL AND run_id IN (
                    SELECT id FROM agent_runs WHERE job_id=:job AND status='running'
                )
            """), {"job": expired.id})
            db.execute(text("""
                UPDATE agent_runs SET status='interrupted', ended_at=:now, error_code='lease_expired'
                WHERE job_id=:job AND status='running'
            """), {"job": expired.id, "now": now})
            db.execute(text("""
                UPDATE jobs SET status=:status, lease_until=NULL, next_attempt_at=:now WHERE id=:job
            """), {"now": now, "job": expired.id,
                   "status": "failed" if expired.attempts >= MAX_ATTEMPTS else "queued"})
        # Never reinterpret an old local job as consent for a cloud call.
        db.execute(text("""
            UPDATE jobs SET status='cancelled' WHERE provider!=:provider
              AND status IN ('queued','deferred')
        """), {"provider": config.agent_provider})
        row = db.execute(text("""
            UPDATE jobs SET status='running', attempts=attempts+1, lease_until=:lease
            WHERE id=(
                SELECT id FROM jobs WHERE status IN ('queued','deferred')
                  AND next_attempt_at<=:now AND provider=:provider
                  AND NOT EXISTS (SELECT 1 FROM jobs WHERE status='running')
                ORDER BY next_attempt_at,id LIMIT 1
            ) RETURNING id,incident_id,attempts
        """), {"lease": now + config.agent_seconds + 15, "now": now,
               "provider": config.agent_provider}).first()
        if not row:
            return None
        run = db.execute(text("""
            INSERT INTO agent_runs(job_id,model,status,started_at)
            VALUES (:job,:model,'running',:now) RETURNING id
        """), {"job": row.id, "model": model, "now": now}).scalar_one()
        return Claim(row.id, row.incident_id, run, row.attempts)


def finish(engine: Engine, claim: Claim, now: float, error: str | None,
           outcome: dict[str, Any] | None, retry: bool = False) -> None:
    status = "failed" if error else "completed"
    if retry and claim.attempt < MAX_ATTEMPTS:
        status = "deferred"
    args = {"run": claim.run, "job": claim.job, "now": now, "status": status,
            "error": error, "outcome": json.dumps(outcome) if outcome else None,
            "next": now + (30 if claim.attempt == 1 else 120)}
    with engine.begin() as db:
        owner = db.scalar(text("""
            UPDATE agent_runs SET status=:status,ended_at=:now,error_code=:error,outcome=:outcome
            WHERE id=:run AND status='running' AND EXISTS (
                SELECT 1 FROM jobs WHERE id=:job AND status='running' AND lease_until>:now
            ) RETURNING id
        """), args)
        if owner:
            db.execute(text("""
                UPDATE jobs SET status=:status,lease_until=NULL,next_attempt_at=:next WHERE id=:job
            """), args)
