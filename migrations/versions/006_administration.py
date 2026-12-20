"""Single owner, configuration overrides and administrative audit."""
from alembic import op

revision = "006"
down_revision = "005"


def upgrade() -> None:
    op.execute("""CREATE TABLE administrator (
        id INTEGER PRIMARY KEY CHECK(id=1), salt BLOB, verifier BLOB,
        proof BLOB, expires REAL, revision INTEGER NOT NULL DEFAULT 0,
        overrides TEXT NOT NULL DEFAULT '{}')""")
    op.execute("INSERT INTO administrator(id) VALUES(1)")
    op.execute("""CREATE TABLE admin_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, occurred REAL NOT NULL,
        action TEXT NOT NULL, fields TEXT NOT NULL)""")
    op.execute("CREATE INDEX admin_time ON admin_events(occurred)")


def downgrade() -> None:
    op.drop_table("admin_events")
    op.drop_table("administrator")
