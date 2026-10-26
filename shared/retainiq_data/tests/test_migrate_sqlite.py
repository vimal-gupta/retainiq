import sqlite3

import pytest

from shared.retainiq_data import db as pg
from shared.retainiq_data.migrate_sqlite import migrate

ORG = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def sqlite_file(tmp_path):
    """A small database in the old SQLite shape (only the tables this scenario needs)."""
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript(f"""
        CREATE TABLE treatment_categories (key TEXT PRIMARY KEY, label TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE master_treatments (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
                                        active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE organizations (id TEXT PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL, timezone TEXT NOT NULL, currency_code TEXT NOT NULL,
                                    status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL, full_name TEXT NOT NULL, auth_provider TEXT NOT NULL, status TEXT NOT NULL,
                            last_login_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE patients (id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, phone TEXT NOT NULL, name TEXT, email TEXT, date_of_birth TEXT,
                               preferred_channel TEXT NOT NULL, communication_consent_status TEXT NOT NULL, communication_consent_at TEXT,
                               communication_consent_source TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE audit_logs (id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, user_id TEXT, action TEXT NOT NULL, entity_type TEXT NOT NULL,
                                 entity_id TEXT NOT NULL, metadata_json TEXT, created_at TEXT NOT NULL);
        INSERT INTO treatment_categories VALUES ('dental', 'Dental', 1, '2026-01-01T00:00:00.000Z');
        INSERT INTO master_treatments (id, category, name, created_at) VALUES (7, 'dental', 'Root canal', '2026-01-01T00:00:00.000Z'),
                                                                           (40, 'dental', 'Braces', '2026-01-01T00:00:00.000Z');
        INSERT INTO organizations VALUES ('{ORG}', 'Old Clinic', 'old-clinic', 'Asia/Kolkata', 'INR', 'active', '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z');
        INSERT INTO users VALUES ('{USER}', 'Owner@Old.Test', 'Olive Owner', 'password', 'active', NULL, '2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z');
        INSERT INTO patients VALUES ('p1', '{ORG}', '+919876543210', 'Asha', NULL, NULL, 'whatsapp', 'unknown', NULL, NULL, 'a note', '2026-02-01T10:00:00.000Z', '2026-02-01T10:00:00.000Z');
        INSERT INTO audit_logs VALUES ('z-first', '{ORG}', NULL, 'a.one', 'x', '1', '{{"n": 1}}', '2026-02-01T10:00:00.000Z');
        INSERT INTO audit_logs VALUES ('a-second', '{ORG}', NULL, 'a.two', 'x', '2', NULL, '2026-02-01T10:00:00.000Z');
        INSERT INTO audit_logs VALUES ('m-third', '{ORG}', NULL, 'a.three', 'x', '3', NULL, '2026-02-01T10:00:00.000Z');
    """)
    c.commit()
    c.close()
    return path


def test_copies_rows_ids_and_insertion_order_and_moves_sequences(sqlite_file, empty_db):
    dsn = empty_db()
    counts = migrate(sqlite_file, dsn, out=lambda *_: None)
    assert counts["patients"] == 1 and counts["audit_logs"] == 3 and counts["master_treatments"] == 2
    assert pg.query(dsn, "select id, name from master_treatments order by id") == [(7, "Root canal"), (40, "Braces")]    # explicit ids kept
    assert pg.query(dsn, "select email from users") == [("Owner@Old.Test",)]
    assert pg.query(dsn, "select count(*) from users where email = 'owner@old.test'") == [(1,)]                       # citext: case-insensitive
    # the append-only table keeps its insertion order even though the ids sort differently and the timestamps tie
    assert [r[0] for r in pg.query(dsn, "select action from audit_logs order by seq")] == ["a.one", "a.two", "a.three"]
    assert pg.query(dsn, "select metadata_json from audit_logs where id = 'z-first'") == [('{"n": 1}',)]
    # a new row gets an id after the highest copied one, not a collision with 7 or 40
    assert pg.query(dsn, "insert into master_treatments (category, name) values ('dental', 'Crown') returning id")[0][0] == 41


def test_a_dry_run_copies_verifies_and_leaves_nothing(sqlite_file, empty_db):
    dsn = empty_db()
    migrate(sqlite_file, dsn, dry_run=True, out=lambda *_: None)
    assert pg.query(dsn, "select (select count(*) from organizations) + (select count(*) from patients) + (select count(*) from users)") == [(0,)]


def test_the_source_file_is_never_modified(sqlite_file, empty_db):
    before = sqlite_file.read_bytes()
    migrate(sqlite_file, empty_db(), out=lambda *_: None)
    assert sqlite_file.read_bytes() == before


def test_a_non_empty_target_is_refused(sqlite_file, empty_db):
    dsn = empty_db()
    migrate(sqlite_file, dsn, out=lambda *_: None)
    with pytest.raises(SystemExit, match="already has clinics or users"):
        migrate(sqlite_file, dsn, out=lambda *_: None)
    assert pg.query(dsn, "select count(*) from patients") == [(1,)]                       # and the first copy is intact


def test_a_problem_halfway_rolls_everything_back_so_it_can_be_run_again(sqlite_file, empty_db):
    c = sqlite3.connect(sqlite_file)
    c.execute(f"INSERT INTO patients VALUES ('orphan', 'no-such-clinic', '1', 'X', NULL, NULL, 'whatsapp', 'unknown', NULL, NULL, NULL, 't', 't')")
    c.commit()
    c.close()
    dsn = empty_db()
    with pytest.raises(pg.Error):                                                         # the foreign key is enforced now
        migrate(sqlite_file, dsn, out=lambda *_: None)
    assert pg.query(dsn, "select (select count(*) from organizations) + (select count(*) from users) + (select count(*) from patients)") == [(0,)]
    c = sqlite3.connect(sqlite_file)
    c.execute("DELETE FROM patients WHERE id = 'orphan'")
    c.commit()
    c.close()
    assert migrate(sqlite_file, dsn, out=lambda *_: None)["patients"] == 1               # fixed: the same target works


def test_tables_it_does_not_know_are_refused(sqlite_file, empty_db):
    c = sqlite3.connect(sqlite_file)
    c.execute("CREATE TABLE surprise (x)")
    c.commit()
    c.close()
    with pytest.raises(SystemExit, match="does not know how to copy"):
        migrate(sqlite_file, empty_db(), out=lambda *_: None)


def test_an_old_catalog_shape_is_refused_with_instructions(sqlite_file, empty_db):
    c = sqlite3.connect(sqlite_file)
    c.execute("CREATE TABLE agent_treatment_catalog (x)")
    c.commit()
    c.close()
    with pytest.raises(SystemExit, match="previous version"):
        migrate(sqlite_file, empty_db(), out=lambda *_: None)
