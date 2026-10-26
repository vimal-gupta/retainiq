import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for episode changes")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def open_episode(db, org, *, scheduled=False):
    """An open episode of this clinic; with or without a scheduled visit under it."""
    cond = "EXISTS" if scheduled else "NOT EXISTS"
    return q(db, f"SELECT e.id, e.patient_id FROM treatment_episodes e WHERE e.organization_id=? "
                 f"AND e.status IN ('enquiry','contacted','booked','active') "
                 f"AND {cond} (SELECT 1 FROM visits v WHERE v.treatment_episode_id=e.id AND v.status='scheduled') ORDER BY e.id LIMIT 1", org)[0]


def close(c, eid, outcome="completed", **f):
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "episode_close",
                                                   "fields": {"episode_id": eid, "outcome": outcome, **f}})


def test_close_completed_sets_closed_at_clears_follow_up_and_audits(env):
    c, db, orgs = env
    eid, pid = open_episode(db, orgs["smilecraft"])
    with pg.connect(db) as conn:
        conn.execute("UPDATE treatment_episodes SET next_follow_up_at='2026-11-01T04:30:00Z', notes='first note' WHERE id=?", (eid,))
    r = close(c, eid, reason="treatment finished")
    assert r.status_code == 200 and "closed as completed" in r.json()["summary"]
    status, closed_at, nxt, notes = q(db, "select status, closed_at, next_follow_up_at, notes from treatment_episodes where id=?", eid)[0]
    assert status == "completed" and closed_at and nxt is None and notes == "first note; Closed as completed: treatment finished"
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=? and action like 'episode.%'", eid)
    m = json.loads(meta)
    assert action == "episode.completed" and m["to"] == "completed" and m["from"] in ("enquiry", "contacted", "booked", "active")
    assert m["reason"] == "treatment finished" and m["actor"].startswith("web:")


def test_closing_removes_the_patient_from_in_treatment_everywhere(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    eid, pid = open_episode(db, org)
    gw = PolicyGateway(db, org)
    flag = lambda: gw.execute("SELECT has_open_episode FROM patient_health_v1 WHERE patient_id = ?", [pid]).rows[0][0]
    tile = lambda: c.get("/api/dashboard", headers=H).json()["kpis"]["in_treatment"]
    assert flag() == 1
    before = tile()
    assert close(c, eid, "lost", reason="moved to another city").status_code == 200
    assert flag() == 0 and tile() == before - 1       # same definition the agent and the dashboard use
    prof = c.get(f"/api/patients/{pid}", headers=H).json()
    assert prof["health"]["has_open_episode"] == 0 and any(e["episode_id"] == eid and e["status"] == "lost" and e["closed"] for e in prof["episodes"])


def test_lost_needs_a_reason_completed_does_not(env):
    c, db, orgs = env
    eid, _ = open_episode(db, orgs["smilecraft"])
    for reason in ({}, {"reason": "  "}, {"reason": "x"}):
        r = close(c, eid, "lost", **reason)
        assert r.status_code == 422 and "reason" in r.json()["detail"]["errors"]
    assert q(db, "select closed_at from treatment_episodes where id=?", eid) == [(None,)]
    assert close(c, eid, "completed").status_code == 200


def test_cannot_close_while_appointments_are_still_scheduled(env):
    c, db, orgs = env
    eid, _ = open_episode(db, orgs["smilecraft"], scheduled=True)
    n = q(db, "select count(*) from visits where treatment_episode_id=? and status='scheduled'", eid)[0][0]
    r = close(c, eid)
    assert r.status_code == 409 and r.json()["detail"]["scheduled"] == n and "still scheduled" in r.json()["detail"]["message"]
    assert q(db, "select status, closed_at from treatment_episodes where id=?", eid)[0][1] is None
    with pg.connect(db) as conn:
        conn.execute("UPDATE visits SET status='cancelled' WHERE treatment_episode_id=? AND status='scheduled'", (eid,))
    assert close(c, eid).status_code == 200


def test_pending_follow_ups_are_left_alone_but_counted_in_the_audit(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    eid, pid = open_episode(db, org)
    with pg.connect(db) as conn:
        conn.execute("DELETE FROM reminders WHERE treatment_episode_id=?", (eid,))
        conn.execute("INSERT INTO reminders (id, organization_id, patient_id, treatment_episode_id, reminder_type, title, due_at, status) "
                     "VALUES (?,?,?,?, 'follow_up', 'Follow up: x', '2026-11-01T04:30:00Z', 'pending')", (str(uuid.uuid4()), org, pid, eid))
    close(c, eid)
    assert q(db, "select status from reminders where treatment_episode_id=?", eid) == [("pending",)]
    meta = json.loads(q(db, "select metadata_json from audit_logs where entity_id=? and action='episode.completed'", eid)[0][0])
    assert meta["pending_followups_left_open"] == 1


def test_idempotent_already_closed_and_foreign_tenant(env):
    c, db, orgs = env
    eid, _ = open_episode(db, orgs["smilecraft"])
    body = {"proposal_id": str(uuid.uuid4()), "kind": "episode_close", "fields": {"episode_id": eid, "outcome": "completed"}}
    a, b = c.post("/api/commit", headers=H, json=body).json(), c.post("/api/commit", headers=H, json=body).json()
    assert b["already_committed"] and a["entity_id"] == b["entity_id"]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='episode.completed'", eid)[0][0] == 1
    r = close(c, eid, "lost", reason="changed mind")
    assert r.status_code == 409 and "already closed as completed" in r.json()["detail"]["message"]
    other = next(s for s in orgs if s != "smilecraft")
    foreign, _ = open_episode(db, orgs[other])
    assert close(c, foreign).status_code == 404 and close(c, str(uuid.uuid4())).status_code == 404
    assert q(db, "select closed_at from treatment_episodes where id=?", foreign) == [(None,)]


@pytest.mark.parametrize("bad", [{"outcome": "abandoned"}, {"episode_id": "nope"}, {"reason": "x" * 201}])
def test_validation(env, bad):
    c, db, orgs = env
    eid, _ = open_episode(db, orgs["smilecraft"])
    body = {"episode_id": eid, "outcome": "completed", **bad}
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "episode_close", "fields": body})
    assert r.status_code == 422 and q(db, "select closed_at from treatment_episodes where id=?", eid) == [(None,)]


def test_a_new_booking_after_closing_starts_a_new_treatment(env):
    c, db, orgs = env
    eid, pid = open_episode(db, orgs["smilecraft"])
    close(c, eid)
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment",
                                                "fields": {"patient_id": pid, "date": "2026-11-05", "time": "10:00", "treatment": "whitening"}})
    assert r.status_code == 200
    eps = q(db, "select id, status, title from treatment_episodes where patient_id=? order by started_at", pid)
    assert (eid, "completed") == eps[0][:2] and any(s == "booked" and t == "Whitening" for _, s, t in eps)   # stored in the catalog's spelling


# ------------------------------------------------ "this was the final visit" completes the treatment atomically
def scheduled_visits(db, eid):
    return q(db, "select id from visits where treatment_episode_id=? and status='scheduled' order by visit_date", eid)


def outcome(c, vid, **f):
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit_outcome",
                                                   "fields": {"visit_id": vid, "outcome": "completed", **f}})


def episode_with_one_past_scheduled_visit(db, org):
    rows = q(db, "SELECT e.id, e.patient_id, v.id FROM treatment_episodes e JOIN visits v ON v.treatment_episode_id=e.id "
                 "WHERE e.organization_id=? AND e.status IN ('enquiry','contacted','booked','active') AND v.status='scheduled' "
                 "AND to_char((v.visit_date::timestamptz + interval '5 hours') AT TIME ZONE 'UTC', 'YYYY-MM-DD') < '2026-10-26' "
                 "AND (SELECT COUNT(*) FROM visits x WHERE x.treatment_episode_id=e.id AND x.status='scheduled')=1 ORDER BY e.id LIMIT 1", org)
    if not rows:
        pytest.skip("no episode with exactly one past scheduled visit")
    return rows[0]


def test_final_visit_completes_the_treatment_in_one_step(env):
    c, db, orgs = env
    eid, pid, vid = episode_with_one_past_scheduled_visit(db, orgs["smilecraft"])
    r = outcome(c, vid, revenue="900", complete_treatment=True)
    assert r.status_code == 200 and "completed" in r.json()["summary"] and "Treatment" in r.json()["summary"]
    assert q(db, "select status from visits where id=?", vid) == [("completed",)]
    status, closed_at, nxt = q(db, "select status, closed_at, next_follow_up_at from treatment_episodes where id=?", eid)[0]
    assert status == "completed" and closed_at and nxt is None
    meta = json.loads(q(db, "select metadata_json from audit_logs where entity_id=? and action='visit.completed'", vid)[0][0])
    assert meta["treatment_completed"] == eid and meta["revenue_paise"] == 90000
    others_open = q(db, "select count(*) from treatment_episodes where patient_id=? and status in ('enquiry','contacted','booked','active')", pid)[0][0]
    gw = PolicyGateway(db, orgs["smilecraft"])
    assert gw.execute("SELECT has_open_episode FROM patient_health_v1 WHERE patient_id = ?", [pid]).rows[0][0] == (1 if others_open else 0)


def test_other_scheduled_appointments_block_it_and_nothing_is_changed(env):
    c, db, orgs = env
    eid, pid, vid = episode_with_one_past_scheduled_visit(db, orgs["smilecraft"])
    with pg.connect(db) as conn:   # a second appointment still ahead under the same treatment
        conn.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status) VALUES (?,?,?,?, 'scheduled')",
                     (str(uuid.uuid4()), orgs["smilecraft"], eid, "2026-11-20T04:30:00Z"))
    r = outcome(c, vid, revenue="900", complete_treatment=True)
    assert r.status_code == 409 and r.json()["detail"]["scheduled"] == 1 and "still scheduled" in r.json()["detail"]["message"]
    # the whole request rolled back: the visit is still scheduled, no revenue, treatment still open, no audit rows
    assert q(db, "select status, revenue_amount_paise from visits where id=?", vid) == [("scheduled", None)]
    assert q(db, "select closed_at from treatment_episodes where id=?", eid) == [(None,)]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action like 'visit.%'", vid)[0][0] == 0
    assert outcome(c, vid, revenue="900").status_code == 200       # without the shortcut it is fine


def test_the_shortcut_is_only_valid_with_a_completed_visit(env):
    c, db, orgs = env
    eid, pid, vid = episode_with_one_past_scheduled_visit(db, orgs["smilecraft"])
    for oc in ("no_show", "cancelled"):
        r = outcome(c, vid, outcome=oc, complete_treatment=True)
        assert r.status_code == 422, oc
    assert q(db, "select status from visits where id=?", vid) == [("scheduled",)]


def test_walk_in_final_visit_completes_an_existing_or_a_new_treatment(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    eid, pid = open_episode(db, org)
    rec = lambda **f: c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit", "fields": {
        "patient_id": pid, "date": "2026-10-26", "time": "11:00", **f}})
    r = rec(episode_id=eid, complete_treatment=True)
    assert r.status_code == 200 and "completed" in r.json()["summary"]
    assert q(db, "select status from treatment_episodes where id=?", eid) == [("completed",)]
    r = rec(treatment="Consultation", new_treatment=True, complete_treatment=True, time="12:00")
    assert r.status_code == 200
    assert q(db, "select title, status from treatment_episodes where patient_id=? and title='Consultation'", pid) == [("Consultation", "completed")]


def test_walk_in_final_visit_with_scheduled_appointments_rolls_back_the_visit_too(env):
    c, db, orgs = env
    eid, pid = open_episode(db, orgs["smilecraft"], scheduled=True)
    n = q(db, "select count(*) from visits")[0][0]
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit", "fields": {
        "patient_id": pid, "date": "2026-10-26", "time": "11:00", "episode_id": eid, "complete_treatment": True}})
    assert r.status_code == 409 and q(db, "select count(*) from visits")[0][0] == n
    assert q(db, "select closed_at from treatment_episodes where id=?", eid) == [(None,)]
