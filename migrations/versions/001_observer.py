"""Initial observer schema. Times are UTC Unix seconds."""

from alembic import op

revision = "001"
down_revision = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE devices (
            id INTEGER PRIMARY KEY, display_name TEXT NOT NULL, vendor_hint TEXT,
            first_seen REAL NOT NULL, last_seen REAL NOT NULL,
            trust_status TEXT NOT NULL DEFAULT 'unknown'
                CHECK(trust_status IN ('unknown','approved','ignored')),
            interface TEXT NOT NULL, mac TEXT NOT NULL, UNIQUE(interface, mac)
        )""")
    op.execute("CREATE INDEX device_seen ON devices(last_seen)")
    op.execute("CREATE INDEX device_trust ON devices(trust_status)")
    op.execute("""
        CREATE TABLE device_observations (
            id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL REFERENCES devices(id),
            observed_at REAL NOT NULL, interface TEXT NOT NULL, ip TEXT NOT NULL,
            mac TEXT NOT NULL, source TEXT NOT NULL, confidence TEXT NOT NULL
        )""")
    op.execute("CREATE INDEX history ON device_observations(device_id, observed_at DESC, id DESC)")
    op.execute("CREATE INDEX observed_at ON device_observations(observed_at)")
    op.execute("""
        CREATE TABLE probe_results (
            id INTEGER PRIMARY KEY, timestamp REAL NOT NULL, probe_type TEXT NOT NULL,
            target TEXT NOT NULL, vantage TEXT NOT NULL, resolver TEXT,
            status TEXT NOT NULL, latency_ms REAL, error_code TEXT
        )""")
    op.execute("CREATE INDEX recent ON probe_results(timestamp DESC, id DESC)")
    op.execute("CREATE INDEX series ON probe_results(probe_type, target, timestamp DESC)")
    op.execute("CREATE INDEX probe_status ON probe_results(status)")
    op.execute("""
        CREATE TABLE collectors (
            job TEXT PRIMARY KEY, attempted_at REAL NOT NULL, completed_at REAL,
            status TEXT NOT NULL, retry_factor INTEGER NOT NULL DEFAULT 1
        )""")


def downgrade() -> None:
    for name in ("collectors", "probe_results", "device_observations", "devices"):
        op.drop_table(name)
