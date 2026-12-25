"""Alembic runs this file for each command. app.migrate gives it an open connection."""
from alembic import context

from app.database import Base, engine
from app.models import registry  # noqa: F401 — fills Base.metadata


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


given = context.config.attributes.get("connection")
if given is not None:
    run(given)
else:
    with engine.connect() as opened:
        run(opened)
