import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}
OPEN = "('enquiry','contacted','booked','active')"


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called here")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def commit(c, kind, **fields):
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields})


def day(n):
    return (TODAY + timedelta(days=n)).isoformat()


def patient_with_one_open(db, org):
    pid, eid = q(db, f"SELECT e.patient_id, e.id FROM treatment_episodes e WHERE e.organization_id=? AND e.status IN {OPEN} "
                     "AND (SELECT COUNT(*) FROM treatment_episodes x WHERE x.patient_id=e.patient_id AND x.status IN "
                     f"{OPEN})=1 ORDER BY e.id LIMIT 1", org)[0]
    with pg.connect(db) as conn:   # start from a known state: no stale follow-ups or planned date
        conn.execute("UPDATE treatment_episodes SET next_follow_up_at=NULL WHERE id=?", (eid,))
        conn.execute("DELETE FROM reminders WHERE treatment_episode_id=?", (eid,))
    return pid, eid


def nxt(db, eid):
    return q(db, "select next_follow_up_at from treatment_episodes where id=?", eid)[0][0]


# ---------------------------------------------------------------- #3 next_follow_up_at stays in sync
def test_followup_sets_the_episode_next_follow_up_to_the_earliest_pending(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    fu = lambda n, why="x": commit(c, "followup", patient_id=pid, due_date=day(n), reason=why)
    r_late = fu(10)
    assert r_late.status_code == 200 and nxt(db, eid) == f"{day(10)}T04:30:00Z"
    r_early = fu(3)
    assert nxt(db, eid) == f"{day(3)}T04:30:00Z"            # earlier one wins
    fu(20)
    assert nxt(db, eid) == f"{day(3)}T04:30:00Z"            # later ones do not move it
    assert q(db, "select treatment_episode_id from reminders where id=?", r_early.json()["entity_id"]) == [(eid,)]


def test_closing_a_followup_recomputes_the_date(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    early = commit(c, "followup", patient_id=pid, due_date=day(3), reason="a").json()["entity_id"]
    commit(c, "followup", patient_id=pid, due_date=day(9), reason="b")
    assert commit(c, "followup_done", reminder_id=early, outcome="completed").status_code == 200
    assert nxt(db, eid) == f"{day(9)}T04:30:00Z"            # falls to the next pending one
    late = q(db, "select id from reminders where treatment_episode_id=? and status='pending'", eid)[0][0]
    assert commit(c, "followup_done", reminder_id=late, outcome="dismissed").status_code == 200
    assert nxt(db, eid) is None                              # nothing pending: no planned date


def test_analytics_view_sees_the_synced_date(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    commit(c, "followup", patient_id=pid, due_date=day(4), reason="x")
    gw = PolicyGateway(db, orgs["smilecraft"])
    assert gw.execute("SELECT next_follow_up_date FROM episodes_v1 WHERE episode_id = ?", [eid]).rows == [(day(4),)]


def test_followup_for_a_patient_without_open_treatment_touches_no_episode(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = q(db, f"SELECT p.id FROM patients p WHERE p.organization_id=? AND NOT EXISTS (SELECT 1 FROM treatment_episodes e WHERE e.patient_id=p.id AND e.status IN {OPEN}) LIMIT 1", org)
    if not pid:
        pytest.skip("every patient has an open treatment in this dataset")
    r = commit(c, "followup", patient_id=pid[0][0], due_date=day(3), reason="x")
    assert r.status_code == 200 and q(db, "select treatment_episode_id from reminders where id=?", r.json()["entity_id"]) == [(None,)]


def test_closed_treatments_are_never_given_a_planned_date(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    rid = commit(c, "followup", patient_id=pid, due_date=day(3), reason="x").json()["entity_id"]
    assert commit(c, "episode_close", episode_id=eid, outcome="completed").status_code == 200
    assert nxt(db, eid) is None
    commit(c, "followup_done", reminder_id=rid, outcome="completed")
    assert nxt(db, eid) is None and q(db, "select status from treatment_episodes where id=?", eid) == [("completed",)]


def test_followup_can_target_one_of_several_open_treatments(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    second = commit(c, "episode_start", patient_id=pid, treatment="Extraction", stage="contacted").json()["entity_id"]
    r = commit(c, "followup", patient_id=pid, due_date=day(5), reason="x", episode_id=second)
    assert r.status_code == 200
    assert nxt(db, second) == f"{day(5)}T04:30:00Z" and nxt(db, eid) is None   # only the chosen treatment moved
    assert commit(c, "followup", patient_id=pid, due_date=day(6), reason="y", episode_id=str(uuid.uuid4())).status_code == 422
    other = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "select id from treatment_episodes where organization_id=? and status='active' limit 1", orgs[other])[0][0]
    assert commit(c, "followup", patient_id=pid, due_date=day(6), reason="y", episode_id=foreign).status_code == 422


# ---------------------------------------------------------------- #2 start a treatment explicitly
@pytest.mark.parametrize("stage", ["enquiry", "contacted", "booked", "active"])
def test_start_a_treatment_at_each_stage(env, stage):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", org)[0][0]
    r = commit(c, "episode_start", patient_id=pid, treatment="  Veneers ", stage=stage, source="instagram", notes="asked about price")
    assert r.status_code == 200 and f"({stage})" in r.json()["summary"]
    assert q(db, "select title, treatment_type, status, source, notes, closed_at from treatment_episodes where id=?", r.json()["entity_id"]) == \
        [("Veneers", "Veneers", stage, "instagram", "asked about price", None)]
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=? and action like 'episode.%'", r.json()["entity_id"])
    assert action == "episode.started" and json.loads(meta)["stage"] == stage


def test_a_second_concurrent_treatment_is_allowed_but_a_duplicate_is_not(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    existing = q(db, "select coalesce(treatment_type, title) from treatment_episodes where id=?", eid)[0][0]
    assert commit(c, "episode_start", patient_id=pid, treatment="Crown").status_code == 200
    r = commit(c, "episode_start", patient_id=pid, treatment=existing.upper())
    assert r.status_code == 409 and r.json()["detail"]["episode_id"] == eid and "treatment" in r.json()["detail"]["errors"]
    assert commit(c, "episode_close", episode_id=eid, outcome="completed").status_code == 200
    assert commit(c, "episode_start", patient_id=pid, treatment=existing).status_code == 200   # fine once the old one is closed


def test_start_for_a_new_patient_is_atomic(env):
    c, db, orgs = env
    n_p, n_e = q(db, "select count(*) from patients")[0][0], q(db, "select count(*) from treatment_episodes")[0][0]
    bad = commit(c, "episode_start", new_patient={"name": "Kavya Rao", "phone": "123"}, treatment="Veneers")
    assert bad.status_code == 422 and q(db, "select count(*) from patients")[0][0] == n_p
    ok = commit(c, "episode_start", new_patient={"name": "Kavya Rao", "phone": "9812345670"}, treatment="Veneers", stage="contacted")
    assert ok.status_code == 200 and "new patient" in ok.json()["summary"]
    assert (q(db, "select count(*) from patients")[0][0], q(db, "select count(*) from treatment_episodes")[0][0]) == (n_p + 1, n_e + 1)


@pytest.mark.parametrize("bad", [{"treatment": "x"}, {"treatment": " "}, {"stage": "completed"}, {"stage": "lost"}, {"source": "tv"}, {"notes": "n" * 501}])
def test_start_validation(env, bad):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? limit 1", orgs["smilecraft"])[0][0]
    n = q(db, "select count(*) from treatment_episodes")[0][0]
    assert commit(c, "episode_start", **{"patient_id": pid, "treatment": "Veneers", **bad}).status_code == 422
    assert q(db, "select count(*) from treatment_episodes")[0][0] == n


def test_start_is_tenant_scoped_and_idempotent(env):
    c, db, orgs = env
    other = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "select id from patients where organization_id=? limit 1", orgs[other])[0][0]
    assert commit(c, "episode_start", patient_id=foreign, treatment="Veneers").status_code == 404
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    body = {"proposal_id": str(uuid.uuid4()), "kind": "episode_start", "fields": {"patient_id": pid, "treatment": "Veneers"}}
    a, b = c.post("/api/commit", headers=H, json=body).json(), c.post("/api/commit", headers=H, json=body).json()
    assert b["already_committed"] and a["entity_id"] == b["entity_id"]
    assert q(db, "select count(*) from treatment_episodes where patient_id=? and title='Veneers'", pid)[0][0] == 1


def stage(c, eid, to):
    return commit(c, "episode_stage", episode_id=eid, stage=to)


def test_stage_moves_forward_only(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    eid = commit(c, "episode_start", patient_id=pid, treatment="Veneers").json()["entity_id"]      # enquiry
    assert stage(c, eid, "contacted").status_code == 200
    assert q(db, "select status from treatment_episodes where id=?", eid) == [("contacted",)]
    for same_or_back in ("contacted", ):
        r = stage(c, eid, same_or_back)
        assert r.status_code == 409 and "only move forward" in r.json()["detail"]["message"]
    assert stage(c, eid, "active").status_code == 200       # may skip ahead
    assert stage(c, eid, "booked").status_code == 409        # but never back
    meta = [json.loads(m[0]) for m in q(db, "select metadata_json from audit_logs where entity_id=? and action='episode.stage_changed'", eid)]
    assert [(m["from"], m["to"]) for m in meta] == [("enquiry", "contacted"), ("contacted", "active")]


def test_stage_cannot_touch_closed_or_foreign_treatments(env):
    c, db, orgs = env
    pid, eid = patient_with_one_open(db, orgs["smilecraft"])
    commit(c, "episode_close", episode_id=eid, outcome="lost", reason="moved away")
    r = stage(c, eid, "active")
    assert r.status_code == 409 and "closed as lost" in r.json()["detail"]["message"]
    other = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "select id from treatment_episodes where organization_id=? and status='enquiry' limit 1", orgs[other])[0][0]
    assert stage(c, foreign, "active").status_code == 404 and stage(c, str(uuid.uuid4()), "active").status_code == 404
    assert q(db, "select status from treatment_episodes where id=?", foreign) == [("enquiry",)]


def test_an_enquiry_flows_through_booking_and_the_first_completed_visit(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    eid = commit(c, "episode_start", patient_id=pid, treatment="Veneers", stage="enquiry").json()["entity_id"]
    r = commit(c, "appointment", patient_id=pid, date="2026-11-05", time="10:00", episode_id=eid)
    assert r.status_code == 200 and q(db, "select status from treatment_episodes where id=?", eid) == [("booked",)]
    assert commit(c, "visit_outcome", visit_id=r.json()["entity_id"], outcome="cancelled").status_code == 200
    v = commit(c, "visit", patient_id=pid, date="2026-10-26", time="11:00", episode_id=eid)
    assert v.status_code == 200 and q(db, "select status from treatment_episodes where id=?", eid) == [("active",)]
