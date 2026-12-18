from alembic import context

from guardian.config import load
from guardian.storage import database

engine = context.config.attributes.get("engine") or database(load().database)
with engine.connect() as connection:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()
