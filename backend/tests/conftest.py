import base64
import os
import tempfile
import pytest

# CI provides both as service containers; locally testcontainers starts them if it is installed.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL")
# The app connects while it is imported and started, so it needs the same services.
if TEST_DATABASE_URL:
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
if TEST_REDIS_URL:
    os.environ["CELERY_BROKER_URL"] = TEST_REDIS_URL

# Its value decides the links in alerts and emails; tests that need one set it.
os.environ.pop("APP_URL", None)
# The same master key in each run: the test database can stay between runs.
_KEY_FILE = tempfile.NamedTemporaryFile(prefix="snoomp-kek-", delete=False)
_KEY_FILE.write(base64.b64encode(b"k" * 32))
_KEY_FILE.close()
os.environ["SNOOMP_KEK_FILE"] = _KEY_FILE.name
os.environ.setdefault("JWT_SECRET", "test_secret_for_e2e_tests_1234567890")
os.environ.setdefault("DATABASE_URL", "postgresql://snoomp_admin:dummy@localhost:5432/snoomp_db")

try:
    from testcontainers.postgres import PostgresContainer
    from testcontainers.redis import RedisContainer
    HAS_TESTCONTAINERS = True
except ImportError:
    HAS_TESTCONTAINERS = False
    PostgresContainer = None
    RedisContainer = None

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient
import redis

from app.database import Base, get_db
# app.main is imported inside test_client to allow setting env vars first

from app import vault


_DATA_KEY = vault.new_data_key(b"k" * 32, 1)
_VAULT = vault.Vault(b"k" * 32, {1: _DATA_KEY}, 1)


@pytest.fixture(autouse=True)
def _vault():
    """Data keys without a database: most tests have their own SQLite database."""
    vault.install(_VAULT)


@pytest.fixture(scope="session")
def database_url():
    if TEST_DATABASE_URL:
        yield TEST_DATABASE_URL
        return
    if not HAS_TESTCONTAINERS:
        pytest.skip("set TEST_DATABASE_URL or install testcontainers")
    with PostgresContainer("postgres:15-alpine") as postgres:
        yield postgres.get_connection_url()

@pytest.fixture(scope="session")
def redis_url():
    if TEST_REDIS_URL:
        yield TEST_REDIS_URL
        return
    if not HAS_TESTCONTAINERS:
        pytest.skip("set TEST_REDIS_URL or install testcontainers")
    with RedisContainer("redis:7-alpine") as server:
        yield f"redis://{server.get_container_host_ip()}:{server.get_exposed_port(6379)}/0"

@pytest.fixture(scope="session")
def db_engine(database_url):
    engine = create_engine(database_url)
    Base.metadata.create_all(bind=engine)
    # The app opens this database at its start; it must find the key that the tests write with.
    from app.models.vault_key import VaultKey
    with engine.begin() as connection:
        connection.execute(VaultKey.__table__.delete())
        connection.execute(VaultKey.__table__.insert().values(version=1, wrapped=_DATA_KEY, active=True))
    yield engine
    Base.metadata.drop_all(bind=engine)

@pytest.fixture(scope="function")
def db_session(db_engine):
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=db_engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()

@pytest.fixture(scope="session")
def redis_client(redis_url):
    yield redis.Redis.from_url(redis_url)

@pytest.fixture(scope="function")
def test_client(db_session, redis_url, monkeypatch):
    monkeypatch.setenv("REDIS_URL", redis_url)
    from app.main import app
    def override_get_db():
        try:
            yield db_session
        finally:
            pass
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
