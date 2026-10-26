"""Test databases are real PostgreSQL.

One template database is generated per test session (a few seconds); each test that needs its own mutable database clones
it with CREATE DATABASE ... TEMPLATE, which is a file-level copy and takes a fraction of a second. Everything is dropped
afterwards. Point TEST_DATABASE_URL at a server where the user may create databases (the docker-compose `db` service does).
"""
import os
import uuid

import pytest

from shared.retainiq_data import db
from shared.retainiq_data.generate import generate


def _server_dsn() -> str:
    return os.environ.get("TEST_DATABASE_URL") or db.default_dsn()


@pytest.fixture(scope="session")
def template_db():
    server = _server_dsn()
    name = f"rq_tpl_{uuid.uuid4().hex[:10]}"
    tpl = db.create_database(server, name)
    try:
        generate(tpl)
        db.dispose(tpl)               # a template may have no open connections
        yield server, name
    finally:
        db.drop_database(server, name)


@pytest.fixture
def clone_db(template_db):
    """Factory: a fresh, private copy of the generated dataset (dropped at the end of the test)."""
    server, tpl = template_db
    made: list[str] = []

    def make() -> str:
        name = f"rq_t_{uuid.uuid4().hex[:10]}"
        made.append(name)
        return db.create_database(server, name, template=tpl)
    yield make
    for name in made:
        db.drop_database(server, name)


@pytest.fixture(scope="session")
def schema_template_db(template_db):
    """An empty database with only the schema (tables, functions, triggers, roles, views) applied."""
    from shared.retainiq_data import master_data
    server, _ = template_db
    name = f"rq_schema_{uuid.uuid4().hex[:10]}"
    url = db.create_database(server, name)
    try:
        c = db.connect(url)
        master_data.apply_schema(c)
        c.close()
        db.dispose(url)
        yield server, name
    finally:
        db.drop_database(server, name)


@pytest.fixture
def schema_db(schema_template_db):
    """A private, empty, schema-only database: a connection to it (closed and dropped after the test)."""
    server, tpl = schema_template_db
    name = f"rq_s_{uuid.uuid4().hex[:10]}"
    url = db.create_database(server, name, template=tpl)
    c = db.connect(url)
    try:
        yield c
    finally:
        c.close()
        db.drop_database(server, name)


@pytest.fixture
def empty_db(template_db):
    """Factory for completely empty databases (no schema), dropped after the test."""
    server, _ = template_db
    made: list[str] = []

    def make() -> str:
        name = f"rq_e_{uuid.uuid4().hex[:10]}"
        made.append(name)
        return db.create_database(server, name)
    yield make
    for name in made:
        db.drop_database(server, name)


@pytest.fixture(scope="session")
def dsn(template_db):
    """A shared database for tests that only read (or whose writes may be shared)."""
    server, tpl = template_db
    name = f"rq_shared_{uuid.uuid4().hex[:10]}"
    url = db.create_database(server, name, template=tpl)
    yield url
    db.drop_database(server, name)


@pytest.fixture(scope="session")
def org_ids(dsn) -> dict[str, str]:
    c = db.connect(dsn)
    try:
        return dict(c.execute("SELECT slug, id FROM organizations ORDER BY slug").fetchall())
    finally:
        c.close()


@pytest.fixture(scope="session")
def org(org_ids) -> str:
    """The organization that contains the injection-payload patient."""
    return org_ids["smilecraft"]
