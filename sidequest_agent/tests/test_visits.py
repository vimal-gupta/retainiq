import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for visit recording")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def scheduled(db, org, *, past: bool, nth=0):
    """A scheduled visit of this clinic that is before / after TODAY (clinic-local)."""
    op = "<" if past else ">="
    return q(db, f"SELECT v.id, e.patient_id, e.id FROM visits v JOIN treatment_episodes e ON e.id=v.treatment_episode_id "
                 f"WHERE v.organization_id=? AND v.status='scheduled' AND to_char((v.visit_date::timestamptz + interval '5 hours') AT TIME ZONE 'UTC', 'YYYY-MM-DD') {op} '2026-10-26' ORDER BY v.id LIMIT 1 OFFSET ?",
             org, nth)[0]


def outcome(c, visit_id, **f):
    body = {"visit_id": visit_id, "outcome": "completed", **f}
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit_outcome", "fields": body})


def test_complete_a_past_appointment_with_revenue(env):
    c, db, orgs = env
    vid, pid, eid = scheduled(db, orgs["smilecraft"], past=True)
    r = outcome(c, vid, revenue="1500.50", notes="crown prep done")
    assert r.status_code == 200 and "completed" in r.json()["summary"]
    assert q(db, "select status, revenue_amount_paise from visits where id=?", vid) == [("completed", 150050)]
    assert "crown prep done" in q(db, "select notes from visits where id=?", vid)[0][0]
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=? and action like 'visit.%'", vid)
    m = json.loads(meta)
    assert action == "visit.completed" and (m["from"], m["to"], m["revenue_paise"]) == ("scheduled", "completed", 150050)


def test_completing_a_visit_starts_treatment(env):
    c, db, orgs = env
    vid, pid, eid = scheduled(db, orgs["smilecraft"], past=True)
    with pg.connect(db) as conn:
        conn.execute("UPDATE treatment_episodes SET status='booked' WHERE id=?", (eid,))
    outcome(c, vid)
    assert q(db, "select status from treatment_episodes where id=?", eid) == [("active",)]


def test_no_show_and_cancelled_never_carry_revenue_or_touch_the_episode(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    v1, _, e1 = scheduled(db, org, past=True)
    v2, _, e2 = scheduled(db, org, past=True, nth=1)
    before = q(db, "select status from treatment_episodes where id in (?,?) order by id", e1, e2)
    assert outcome(c, v1, outcome="no_show", revenue="100").status_code == 422
    assert outcome(c, v1, outcome="no_show").status_code == 200
    assert outcome(c, v2, outcome="cancelled").status_code == 200
    assert q(db, "select status, revenue_amount_paise from visits where id in (?,?) order by id", v1, v2) in (
        [("no_show", None), ("cancelled", None)], [("cancelled", None), ("no_show", None)])
    assert q(db, "select status from treatment_episodes where id in (?,?) order by id", e1, e2) == before


def test_future_visit_cannot_be_completed_but_can_be_cancelled(env):
    c, db, orgs = env
    vid, _, _ = scheduled(db, orgs["smilecraft"], past=False)
    r = outcome(c, vid)
    assert r.status_code == 422 and "outcome" in r.json()["detail"]["errors"]
    assert outcome(c, vid, outcome="no_show").status_code == 422
    assert q(db, "select status from visits where id=?", vid) == [("scheduled",)]
    assert outcome(c, vid, outcome="cancelled").status_code == 200


def test_already_closed_visit_conflicts_and_commit_is_idempotent(env):
    c, db, orgs = env
    vid, _, _ = scheduled(db, orgs["smilecraft"], past=True)
    key = str(uuid.uuid4())
    body = {"proposal_id": key, "kind": "visit_outcome", "fields": {"visit_id": vid, "outcome": "completed", "revenue": "500"}}
    a, b = c.post("/api/commit", headers=H, json=body).json(), c.post("/api/commit", headers=H, json=body).json()
    assert b["already_committed"] and a["entity_id"] == b["entity_id"]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='visit.completed'", vid)[0][0] == 1
    r = outcome(c, vid, outcome="no_show")  # a different request on an already-closed visit
    assert r.status_code == 409 and "already marked completed" in r.json()["detail"]["message"]


@pytest.mark.parametrize("bad", [{"revenue": "-1"}, {"revenue": "abc"}, {"revenue": "1.234"}, {"revenue": "99999999"},
                                  {"outcome": "teleported"}, {"visit_id": "nope"}, {"notes": "x" * 501}])
def test_validation(env, bad):
    c, db, orgs = env
    vid, _, _ = scheduled(db, orgs["smilecraft"], past=True)
    r = outcome(c, **{"visit_id": vid, **bad}) if "visit_id" not in bad else outcome(c, bad["visit_id"])
    assert r.status_code == 422
    assert q(db, "select status from visits where id=?", vid) == [("scheduled",)]


def test_foreign_tenant_visit_is_not_found(env):
    c, db, orgs = env
    other = next(s for s in orgs if s != "smilecraft")
    foreign, _, _ = scheduled(db, orgs[other], past=True)
    assert outcome(c, foreign).status_code == 404
    assert q(db, "select status from visits where id=?", foreign) == [("scheduled",)]


def record(c, **f):
    body = {"date": "2026-10-26", "time": "11:00", **f}
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit", "fields": body})


def test_record_a_walk_in_visit(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    r = record(c, patient_id=pid, treatment="Scaling & polishing", new_treatment=True, revenue="800", notes="walk-in")
    assert r.status_code == 200 and "Visit recorded" in r.json()["summary"]
    assert q(db, "select status, revenue_amount_paise, visit_date from visits where id=?", r.json()["entity_id"]) == [("completed", 80000, "2026-10-26T05:30:00Z")]
    assert q(db, "select action from audit_logs where entity_id=? and action like 'visit.%'", r.json()["entity_id"]) == [("visit.recorded",)]


def test_walk_in_for_a_new_patient_is_atomic_and_future_dates_are_refused(env):
    c, db, orgs = env
    new = {"name": "Kavya Rao", "phone": "9812345670"}
    n = q(db, "select count(*) from patients")[0][0]
    assert record(c, new_patient=new, date="2026-10-27").status_code == 422          # future: nothing created
    assert q(db, "select count(*) from patients")[0][0] == n
    r = record(c, new_patient=new)
    assert r.status_code == 200 and "new patient" in r.json()["summary"]
    assert q(db, "select count(*) from patients")[0][0] == n + 1


def test_same_patient_same_time_conflicts(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    assert record(c, patient_id=pid).status_code == 200
    assert record(c, patient_id=pid).status_code == 409


def test_dashboard_lists_appointments_awaiting_an_outcome_and_it_shrinks(env):
    c, db, orgs = env
    d = c.get("/api/dashboard", headers=H).json()["awaiting_outcome"]
    assert d["total"] > 0 and len(d["items"]) <= 12
    assert all(i["date"] < TODAY.isoformat() and i["days_ago"] > 0 for i in d["items"])
    assert [i["date"] for i in d["items"]] == sorted((i["date"] for i in d["items"]), reverse=True)  # most recent first
    outcome(c, d["items"][0]["visit_id"])
    after = c.get("/api/dashboard", headers=H).json()["awaiting_outcome"]
    assert after["total"] == d["total"] - 1 and d["items"][0]["visit_id"] not in [i["visit_id"] for i in after["items"]]


def test_profile_shows_the_recorded_outcome(env):
    c, db, orgs = env
    vid, pid, _ = scheduled(db, orgs["smilecraft"], past=True)
    outcome(c, vid, revenue="1200")
    past = c.get(f"/api/patients/{pid}", headers=H).json()["past_visits"]
    v = next(v for v in past if v["visit_id"] == vid)
    assert v["status"] == "completed" and v["revenue_paise"] == 120000 and not v.get("stale")
