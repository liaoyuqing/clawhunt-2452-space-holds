"""Shared fixtures: one PostgreSQL 16 schema, migrated with Alembic once per session."""
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

DEFAULT_SCHEMA = "spacehold_2452"


def test_schema() -> str:
    """DB_SCHEMA at call time, so an export in the shell wins over the default."""
    return os.environ.get("DB_SCHEMA") or DEFAULT_SCHEMA
TABLES = ("space_hold_parts", "space_holds", "space_leases", "notifications", "inbox_events",
          "idempotency_keys", "quotes", "quote_stub", "lead_stub", "workstation_stub", "space_unit_stub",
          "space_units")


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: needs PostgreSQL 16")


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set; these tests need PostgreSQL 16")
    assert "sqlite" not in url.lower(), "the suite must run on PostgreSQL, not SQLite"
    os.environ.setdefault("DB_SCHEMA", DEFAULT_SCHEMA)
    return url


@pytest.fixture(scope="session", autouse=True)
def migrated(database_url):
    from alembic import command
    from alembic.config import Config

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(root, "alembic.ini"))
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    yield


@pytest.fixture()
def engine(database_url):
    from sqlalchemy import create_engine

    eng = create_engine(database_url, future=True, pool_pre_ping=True)
    yield eng
    eng.dispose()


@pytest.fixture()
def clean_db(engine):
    # Drop the API engine first so no pooled session keeps a row lock on the tables.
    from app import db as app_db

    app_db.dispose()
    with engine.begin() as conn:
        conn.execute(text("truncate " + ", ".join(f'"{test_schema()}".{t}' for t in TABLES)))
    yield


@pytest.fixture()
def settings(database_url):
    from app.config import Settings

    return Settings(database_url=database_url, schema=test_schema())


@pytest.fixture()
def client(settings, clean_db):
    from fastapi.testclient import TestClient

    from app.db import configure
    from app.main import create_app

    configure(settings)
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


class Fixture:
    """Ids reused by the cases: two advisors, a supervisor, one lead each, one unit of each kind."""

    def __init__(self):
        self.advisor = uuid.uuid4()
        self.colleague = uuid.uuid4()
        self.supervisor = uuid.uuid4()
        self.lead = uuid.uuid4()
        self.colleague_lead = uuid.uuid4()
        self.unit = uuid.uuid4()
        self.office = uuid.uuid4()
        self.workstations = [uuid.uuid4() for _ in range(8)]
        self.office_workstations = [uuid.uuid4() for _ in range(3)]
        self.quote_id = uuid.uuid4()


@pytest.fixture()
def fx(engine, clean_db):
    f = Fixture()
    from tests.seed import seed

    seed(engine, f, test_schema())
    return f


@pytest.fixture()
def headers(fx):
    def make(user=None, role="advisor"):
        return {"X-User-Id": str(user or fx.advisor), "X-User-Role": role}

    return make