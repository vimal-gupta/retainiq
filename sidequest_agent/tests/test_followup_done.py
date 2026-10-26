import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for follow-up changes")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def reminder(db, org, *, due=None, rtype="follow_up", consent="granted"):
    pid = q(db, "select id from patients where organization_id=? and communication_consent_status=? and preferred_channel='whatsapp' limit 1", org, consent)[0][0]
    rid = str(uuid.uuid4())
    due = due or (TODAY + timedelta(days=3)).isoformat()
    with pg.connect(db) as c:
        c.execute("INSERT INTO reminders (id, organization_id, patient_id, reminder_type, title, due_at, status) VALUES (?,?,?,?, 'Follow up: Root canal', ?, 'pending')",
                  (rid, org, pid, rtype, f"{due}T04:30:00Z"))
    return rid, pid


def done(c, rid, outcome="completed", **f):
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "followup_done",
                                                   "fields": {"reminder_id": rid, "outcome": outcome, **f}})


def test_mark_done_sets_completed_at_audits_and_leaves_the_list(env):
    c, db, orgs = env
    rid, pid = reminder(db, orgs["smilecraft"])
    ids = lambda: [i["reminder_id"] for i in c.get("/api/dashboard", headers=H).json()["followups"]["items"]]
    assert rid in ids()
    r = done(c, rid, note="called, booked a visit")
    assert r.status_code == 200 and "marked done" in r.json()["summary"]
    assert q(db, "select status, completed_at is not null from reminders where id=?", rid) == [("completed", 1)]
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=? and action like 'followup.%'", rid)
    m = json.loads(meta)
    assert action == "followup.completed" and (m["from"], m["to"], m["note"]) == ("pending", "completed", "called, booked a visit")
    assert rid not in ids()


def test_dismiss_does_not_claim_completion(env):
    c, db, orgs = env
    rid, _ = reminder(db, orgs["smilecraft"])
    r = done(c, rid, "dismissed")
    assert r.status_code == 200 and "no longer needed" in r.json()["summary"]
    assert q(db, "select status, completed_at from reminders where id=?", rid) == [("dismissed", None)]


def test_closing_an_overdue_followup_lowers_the_overdue_count(env):
    c, db, orgs = env
    rid, _ = reminder(db, orgs["smilecraft"], due=(TODAY - timedelta(days=4)).isoformat())
    k = lambda: c.get("/api/dashboard", headers=H).json()["kpis"]["overdue_followups"]
    before = k()
    assert done(c, rid).status_code == 200
    assert k() == before - 1


def test_idempotent_and_already_closed_conflict(env):
    c, db, orgs = env
    rid, _ = reminder(db, orgs["smilecraft"])
    body = {"proposal_id": str(uuid.uuid4()), "kind": "followup_done", "fields": {"reminder_id": rid, "outcome": "completed"}}
    a, b = c.post("/api/commit", headers=H, json=body).json(), c.post("/api/commit", headers=H, json=body).json()
    assert b["already_committed"] and a["entity_id"] == b["entity_id"]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='followup.completed'", rid)[0][0] == 1
    r = done(c, rid, "dismissed")
    assert r.status_code == 409 and "already completed" in r.json()["detail"]["message"]
    assert q(db, "select status from reminders where id=?", rid) == [("completed",)]


def test_only_followups_of_this_clinic(env):
    c, db, orgs = env
    birthday, _ = reminder(db, orgs["smilecraft"], rtype="birthday")
    assert done(c, birthday).status_code == 404
    other = next(s for s in orgs if s != "smilecraft")
    foreign, _ = reminder(db, orgs[other])
    assert done(c, foreign).status_code == 404
    assert q(db, "select status from reminders where id in (?,?)", birthday, foreign) == [("pending",), ("pending",)]
    assert done(c, str(uuid.uuid4())).status_code == 404


@pytest.mark.parametrize("bad", [{"outcome": "snoozed"}, {"reminder_id": "nope"}, {"note": "x" * 201}])
def test_validation(env, bad):
    c, db, orgs = env
    rid, _ = reminder(db, orgs["smilecraft"])
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "followup_done",
                                               "fields": {"reminder_id": rid, "outcome": "completed", **bad}})
    assert r.status_code == 422 and q(db, "select status from reminders where id=?", rid) == [("pending",)]


def test_a_closed_followup_can_no_longer_be_messaged(env):
    c, db, orgs = env
    rid, _ = reminder(db, orgs["smilecraft"])
    assert c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 200
    done(c, rid)
    assert c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 409


def test_upcoming_list_matches_its_tile_window(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", org)[0][0]
    for day in ("2026-11-02", "2026-11-03", "2026-11-20"):   # +7 (in), +8 (out), far (out)
        r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment",
                                                   "fields": {"patient_id": pid, "date": day, "time": "09:00"}})
        assert r.status_code == 200
    d = c.get("/api/dashboard", headers=H).json()
    horizon = (TODAY + timedelta(days=7)).isoformat()
    assert all(TODAY.isoformat() <= v["date"] <= horizon for v in d["upcoming"])
    assert len(d["upcoming"]) == min(8, d["kpis"]["upcoming_7d"])
    assert any(v["date"] == "2026-11-02" for v in d["upcoming"]) and not any(v["date"] in ("2026-11-03", "2026-11-20") for v in d["upcoming"])
