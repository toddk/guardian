"""Persist deterministic incidents, pending evidence and hourly metrics."""

from alembic import op

revision = "002"
down_revision = "001"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE network_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL, severity TEXT NOT NULL, timestamp REAL NOT NULL,
            dedupe_key TEXT NOT NULL, evidence_refs TEXT NOT NULL
        )""")
    op.execute("CREATE INDEX event_time ON network_events(timestamp)")
    op.execute("""
        CREATE TABLE incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id INTEGER NOT NULL UNIQUE REFERENCES network_events(id) ON DELETE CASCADE,
            dedupe_key TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('open','recovered','observed')),
            opened_at REAL NOT NULL, updated_at REAL NOT NULL, summary TEXT NOT NULL,
            confidence TEXT NOT NULL, recommended_action TEXT NOT NULL,
            evidence_refs TEXT NOT NULL DEFAULT '[]'
        )""")
    op.execute("CREATE UNIQUE INDEX one_open ON incidents(dedupe_key) WHERE state='open'")
    op.execute("CREATE INDEX incident_feed ON incidents(state, updated_at DESC)")
    op.execute("CREATE INDEX incident_time ON incidents(updated_at DESC)")
    op.execute("""
        CREATE TABLE rule_state (
            key TEXT PRIMARY KEY, job TEXT NOT NULL, updated_at REAL NOT NULL,
            batches TEXT NOT NULL
        )""")
    op.execute("""
        CREATE TABLE baselines (
            key TEXT PRIMARY KEY, metric TEXT NOT NULL, target TEXT NOT NULL,
            vantage TEXT NOT NULL, resolver TEXT, sample_count INTEGER NOT NULL,
            median REAL, p95 REAL, updated_at REAL NOT NULL
        )""")
    op.execute("""
        CREATE TABLE hourly_metrics (
            hour INTEGER NOT NULL, probe_type TEXT NOT NULL, target TEXT NOT NULL,
            vantage TEXT NOT NULL, resolver TEXT NOT NULL,
            samples INTEGER NOT NULL, errors INTEGER NOT NULL, skipped INTEGER NOT NULL,
            latency_sum REAL NOT NULL, latency_count INTEGER NOT NULL, max_ms REAL,
            PRIMARY KEY (hour, probe_type, target, vantage, resolver)
        )""")
    # Preserve pre-upgrade history before the worker starts expiring raw data.
    op.execute("""
        INSERT INTO hourly_metrics
        SELECT CAST(timestamp/3600 AS INTEGER)*3600, probe_type, target, vantage,
               coalesce(resolver,''), count(*), sum(status='error'), sum(status='skipped'),
               coalesce(sum(latency_ms),0), count(latency_ms), max(latency_ms)
        FROM probe_results GROUP BY 1,2,3,4,5
    """)


def downgrade() -> None:
    for table in ("hourly_metrics", "baselines", "rule_state", "incidents", "network_events"):
        op.drop_table(table)
