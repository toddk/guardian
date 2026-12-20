"""Owner-defined inventory categories and lookup indexes."""
from alembic import op

revision = "007"
down_revision = "006"


def upgrade() -> None:
    op.execute("ALTER TABLE devices ADD COLUMN category TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE device_changes ADD COLUMN category TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE service_devices ADD COLUMN linked_at REAL NOT NULL DEFAULT 0")
    op.execute("CREATE INDEX device_address ON device_observations(ip,device_id)")
    op.execute("CREATE INDEX device_services ON service_devices(device_id,service_id)")


def downgrade() -> None:
    op.execute("DROP INDEX device_services")
    op.execute("DROP INDEX device_address")
    op.execute("ALTER TABLE service_devices DROP COLUMN linked_at")
    op.execute("ALTER TABLE device_changes DROP COLUMN category")
    op.execute("ALTER TABLE devices DROP COLUMN category")
