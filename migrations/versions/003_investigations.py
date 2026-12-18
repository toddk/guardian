"""Durable investigation jobs, attempts and bounded tool audit."""

from alembic import op

revision = "003"
down_revision = "002"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
            provider TEXT NOT NULL, trigger TEXT NOT NULL, created_at REAL NOT NULL,
            status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL, lease_until REAL,
            idempotency_key TEXT NOT NULL UNIQUE
        )""")
    op.execute("CREATE INDEX due_jobs ON jobs(provider,status,next_attempt_at)")
    op.execute("CREATE INDEX incident_jobs ON jobs(incident_id,id DESC)")
    op.execute("""CREATE UNIQUE INDEX active_investigation ON jobs(incident_id)
                  WHERE status IN ('queued','running','deferred')""")
    op.execute("CREATE UNIQUE INDEX single_agent ON jobs(status) WHERE status='running'")
    op.execute("""
        CREATE TABLE agent_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            model TEXT NOT NULL, status TEXT NOT NULL, started_at REAL NOT NULL, ended_at REAL,
            input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
            context TEXT NOT NULL DEFAULT '[]', outcome TEXT, error_code TEXT
        )""")
    op.execute("CREATE INDEX job_runs ON agent_runs(job_id,id DESC)")
    op.execute("CREATE INDEX run_time ON agent_runs(started_at)")
    op.execute("""
        CREATE TABLE tool_executions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
            tool TEXT NOT NULL, arguments TEXT NOT NULL, decision TEXT NOT NULL,
            started_at REAL NOT NULL, duration_ms INTEGER,
            result TEXT NOT NULL DEFAULT '[]', error_code TEXT
        )""")
    op.execute("CREATE INDEX run_tools ON tool_executions(run_id,id)")


def downgrade() -> None:
    for table in ("tool_executions", "agent_runs", "jobs"):
        op.drop_table(table)
