"""
Changes the database to the form that this version needs. Snoomp does it at each start.

    python -m app.migrate status     which version the database has, and what differs from the code

A migration only adds. So after a rollback the version before still works with the changed database.
"""
import logging
import sys
from pathlib import Path
from typing import List, Optional

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

logger = logging.getLogger(__name__)
logging.getLogger("alembic").setLevel(logging.WARNING)

_FOLDER = Path(__file__).parent / "migrations"
#: Any number, but always the same: two containers that start together must not both migrate.
_LOCK = 716_200_170


def _config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(_FOLDER))
    config.attributes["connection"] = connection
    return config


def current(connection: Connection) -> Optional[str]:
    return MigrationContext.configure(connection).get_current_revision()


def upgrade(engine: Engine) -> None:
    """All of it or nothing: PostgreSQL also undoes changes of tables."""
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL lock_timeout = '60s'"))
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK})
        config = _config(connection)
        scripts = ScriptDirectory.from_config(config)
        before = current(connection)
        if before and before not in {script.revision for script in scripts.walk_revisions()}:
            logger.warning("The database is from a newer version of Snoomp (%s). It stays as it is.", before)
            return
        if before != scripts.get_current_head():
            command.upgrade(config, "head")
            logger.info("Database changed from version %s to %s", before or "none", current(connection))


def differences(connection: Connection) -> List[str]:
    """What the code expects and the database does not have, or the other way around."""
    from app.database import Base
    from app.models import registry  # noqa: F401 — fills Base.metadata

    context = MigrationContext.configure(connection)
    return [str(change) for change in compare_metadata(context, Base.metadata)]


def main() -> int:
    from app.database import engine

    if sys.argv[1:] != ["status"]:
        print(__doc__)
        return 2
    with engine.connect() as connection:
        head = ScriptDirectory.from_config(_config(connection)).get_current_head()
        print(f"Database version: {current(connection) or 'none'}. This Snoomp needs: {head}.")
        found = differences(connection)
    print("\n".join(found) or "The database agrees with the code.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
