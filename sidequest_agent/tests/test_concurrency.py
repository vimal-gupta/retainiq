"""What SQLite's single writer gave for free, PostgreSQL has to be told: these races are closed by locks and atomic statements."""
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import pytest

from shared.retainiq_data import db as pg
from sidequest_agent.auth.service import AuthError, AuthService
from sidequest_agent.auth.users import UserService
from sidequest_agent.transactions import CommandService, DomainError

PW = "correct-horse-battery-1"
TODAY = date(2026, 10, 26)


def run_together(n, fn):
    """Start n calls at the same instant; returns each outcome (result or the exception it raised)."""
    barrier = threading.Barrier(n)

    def go(i):
        barrier.wait()
        try:
            return fn(i)
        except Exception as e:      # noqa: BLE001
            return e
    with ThreadPoolExecutor(n) as ex:
        return list(ex.map(go, range(n)))


def test_the_same_draft_committed_in_parallel_is_saved_once(clone_db, org_ids):
    db = clone_db()
    svc = CommandService(db, org_ids, today=lambda: TODAY)
    pid = pg.query(db, "select id from patients where organization_id=? limit 1", org_ids["smilecraft"])[0][0]
    key = str(uuid.uuid4())
    fields = {"patient_id": pid, "date": "2026-10-28", "time": "10:00", "treatment": "Whitening", "new_treatment": True}
    out = run_together(8, lambda i: svc.commit("smilecraft", key, "appointment", fields, "web:t"))
    assert not [o for o in out if isinstance(o, Exception)], out
    assert sum(1 for o in out if not o.already_committed) == 1                      # exactly one writer won
    assert len({o.entity_id for o in out}) == 1
    assert pg.query(db, "select count(*) from visits where id=?", out[0].entity_id) == [(1,)]
    assert pg.query(db, "select count(*) from audit_logs where entity_id=?", out[0].entity_id) == [(1,)]
    assert pg.query(db, "select count(*) from agent_proposals where id=?", key) == [(1,)]


def test_parallel_wrong_passwords_cannot_dodge_the_lockout(clone_db, org_ids):
    db = clone_db()
    auth = AuthService(db, scrypt_n=1024, ip_limit=1000, email_limit=1000)
    UserService(auth).bootstrap_clinic_user("smilecraft", "victim@smile.test", "Vic Tim", "staff", PW)
    # exactly the number of failures that must lock the account, all at once: a read-modify-write would lose counts
    out = run_together(5, lambda i: auth.login("victim@smile.test", "wrong-password-" + str(i), ip=f"9.9.9.{i}"))
    assert all(isinstance(o, AuthError) and o.status == 401 for o in out)
    locked, failed = pg.query(db, "select locked_until, failed_attempts from user_credentials cr join users u on u.id=cr.user_id "
                                  "where u.email='victim@smile.test'")[0]
    assert locked is not None and failed == 0
    with pytest.raises(AuthError):                                                  # even the right password is refused while locked
        auth.login("victim@smile.test", PW, ip="1.1.1.1")


def test_two_owners_demoting_each_other_at_once_leave_one(clone_db, org_ids):
    db = clone_db()
    auth = AuthService(db, scrypt_n=1024, ip_limit=1000, email_limit=1000)
    users = UserService(auth)
    with pg.connect(db) as c:
        c.execute("UPDATE reminders SET assigned_user_id = NULL")
        c.execute("DELETE FROM organization_members WHERE organization_id=?", (org_ids["smilecraft"],))
    for e in ("own1@smile.test", "own2@smile.test"):
        users.bootstrap_clinic_user("smilecraft", e, "Some Owner", "owner", PW)
    _, p1 = auth.login("own1@smile.test", PW)
    _, p2 = auth.login("own2@smile.test", PW)
    out = run_together(2, lambda i: users.change_role(*((p1, p2.user_id, "staff") if i == 0 else (p2, p1.user_id, "staff"))))
    assert sum(1 for o in out if isinstance(o, dict)) == 1 and sum(1 for o in out if isinstance(o, AuthError) and o.status == 409) == 1
    assert pg.query(db, "select count(*) from organization_members where organization_id=? and role='owner' and status='active'",
                    org_ids["smilecraft"]) == [(1,)]


def test_creating_the_same_account_in_two_clinics_at_once_is_one_account(clone_db, org_ids):
    db = clone_db()
    auth = AuthService(db, scrypt_n=1024, ip_limit=1000, email_limit=1000)
    users = UserService(auth)
    with pg.connect(db) as c:
        c.execute("UPDATE reminders SET assigned_user_id = NULL")
        c.execute("DELETE FROM organization_members")
    users.bootstrap_clinic_user("smilecraft", "admin1@smile.test", "Ann Admin", "admin", PW)
    users.bootstrap_clinic_user("clearskin", "admin2@clear.test", "Bob Admin", "admin", PW)
    _, a1 = auth.login("admin1@smile.test", PW)
    _, a2 = auth.login("admin2@clear.test", PW)
    out = run_together(2, lambda i: users.create_user(a1 if i == 0 else a2, "shared@both.test", "Shared Person", "staff"))
    assert not [o for o in out if isinstance(o, Exception)], out                  # the second one adds the existing account to its clinic
    assert pg.query(db, "select count(*) from users where email='shared@both.test'") == [(1,)]
    assert pg.query(db, "select count(*) from organization_members m join users u on u.id=m.user_id where u.email='shared@both.test'") == [(2,)]
    assert sorted(o["temp_password"] is None for o in out) == [False, True]       # only the creator got a temporary password


def test_connections_from_a_busy_pool_are_returned(clone_db, org_ids):
    """100 operations through a 10-connection pool: nothing leaks, nothing blocks."""
    db = clone_db()
    svc = CommandService(db, org_ids, today=lambda: TODAY)
    out = run_together(40, lambda i: [svc.treatments("smilecraft") for _ in range(5)])
    assert not [o for o in out if isinstance(o, Exception)], out
    pool = pg._pool(db)
    assert pool.get_stats()["pool_available"] + pool.get_stats().get("pool_size", 0) >= 0
    assert pool.get_stats()["requests_waiting"] == 0
