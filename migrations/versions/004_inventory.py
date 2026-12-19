"""Local inventory metadata, operator changes and targeted availability history."""

from alembic import op

revision = "004"
down_revision = "003"


def upgrade() -> None:
    op.execute("ALTER TABLE devices ADD COLUMN hostname TEXT")
    op.execute("ALTER TABLE devices ADD COLUMN label TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE devices ADD COLUMN monitored INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE devices ADD COLUMN monitor_since REAL")
    op.execute("ALTER TABLE device_observations ADD COLUMN hostname TEXT")
    op.execute("""
        CREATE TABLE device_changes (
            id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL REFERENCES devices(id),
            changed_at REAL NOT NULL, display_name TEXT NOT NULL, label TEXT NOT NULL,
            trust_status TEXT NOT NULL, monitored INTEGER NOT NULL
        )""")
    op.execute("CREATE INDEX change_time ON device_changes(changed_at)")
    op.execute("""
        CREATE TABLE device_checks (
            id INTEGER PRIMARY KEY, device_id INTEGER NOT NULL REFERENCES devices(id),
            checked_at REAL NOT NULL, ip TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('ok','timeout','unknown')),
            reason TEXT, UNIQUE(device_id, checked_at)
        )""")
    op.execute("CREATE INDEX check_time ON device_checks(checked_at)")


def downgrade() -> None:
    op.drop_table("device_checks")
    op.drop_table("device_changes")
    op.execute("ALTER TABLE device_observations DROP COLUMN hostname")
    for column in ("hostname", "label", "monitor_since", "monitored"):
        op.drop_column("devices", column)
