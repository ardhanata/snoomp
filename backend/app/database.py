import os
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is required. Example: "
        "postgresql://snoomp_admin:<password>@db:5432/snoomp_db"
    )
if DATABASE_URL.startswith("sqlite"):
    raise RuntimeError(
        "SQLite is no longer supported. Snoomp requires PostgreSQL."
    )

# pool_pre_ping recycles connections dropped by the database or an idle-timeout
# proxy — without it the first request after a DB restart fails.
engine = create_engine(DATABASE_URL, pool_pre_ping=True, pool_recycle=1800)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def init_db() -> None:
    """Makes the tables of a new database and changes those of an older one (see app.migrate)."""
    from app import migrate

    migrate.upgrade(engine)
