"""Opt-in service checks, device associations and local management audit."""
from alembic import op

revision = "005"
down_revision = "004"


def upgrade() -> None:
    op.execute("""CREATE TABLE services(
        id INTEGER PRIMARY KEY AUTOINCREMENT, config TEXT NOT NULL, changed REAL NOT NULL,
        due REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0)""")
    op.execute("""CREATE TABLE service_devices(
        service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
        device_id INTEGER NOT NULL REFERENCES devices(id), PRIMARY KEY(service_id,device_id))""")
    op.execute("""CREATE TABLE service_checks(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
        checked REAL NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL,
        latency_ms REAL, code INTEGER)""")
    op.execute("CREATE INDEX service_history ON service_checks(service_id,source,checked DESC)")
    op.execute("CREATE INDEX service_time ON service_checks(checked)")
    op.execute("""CREATE TABLE service_changes(
        id INTEGER PRIMARY KEY, service_id INTEGER NOT NULL, changed REAL NOT NULL,
        action TEXT NOT NULL, config TEXT NOT NULL)""")
    op.execute("CREATE INDEX service_change_time ON service_changes(changed)")


def downgrade() -> None:
    op.execute("DELETE FROM rule_state WHERE job='services'")
    op.execute("UPDATE incidents SET state='observed' WHERE state='open' AND dedupe_key LIKE 'service:%'")
    for table in ("service_changes", "service_checks", "service_devices", "services"):
        op.drop_table(table)
