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
        raise AssertionError("LLM must not be called here")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def patient_with_open_episode(db, org):
    """(patient_id, episode_id, treatment) of a patient with exactly one open episode and nothing scheduled that day."""
    return q(db, "SELECT e.patient_id, e.id, COALESCE(e.treatment_type, e.title) FROM treatment_episodes e "
                 "WHERE e.organization_id=? AND e.status IN ('enquiry','contacted','booked','active') AND e.treatment_type IS NOT NULL "
                 "ORDER BY e.id LIMIT 1", org)[0]


def book(c, pid, **f):
    body = {"patient_id": pid, "date": "2026-11-05", "time": "10:00", **f}
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment", "fields": body})


def episodes(db, pid):
    return q(db, "SELECT id, status, title, treatment_type FROM treatment_episodes WHERE patient_id=? ORDER BY started_at, id", pid)


def visit_episode(db, visit_id):
    return q(db, "SELECT treatment_episode_id FROM visits WHERE id=?", visit_id)[0][0]


def test_no_treatment_typed_attaches_to_the_open_treatment(env):
    c, db, orgs = env
    pid, eid, _ = patient_with_open_episode(db, orgs["smilecraft"])
    n = len(episodes(db, pid))
    r = book(c, pid)
    assert r.status_code == 200 and visit_episode(db, r.json()["entity_id"]) == eid and len(episodes(db, pid)) == n


def test_typed_treatment_matching_the_open_one_attaches_case_insensitively(env):
    c, db, orgs = env
    pid, eid, treatment = patient_with_open_episode(db, orgs["smilecraft"])
    r = book(c, pid, treatment=f"  {treatment.upper()} ")
    assert r.status_code == 200 and visit_episode(db, r.json()["entity_id"]) == eid


def test_a_different_typed_treatment_is_refused_until_the_person_chooses(env):
    c, db, orgs = env
    pid, eid, treatment = patient_with_open_episode(db, orgs["smilecraft"])
    before = (len(episodes(db, pid)), q(db, "select count(*) from visits")[0][0])
    r = book(c, pid, treatment="Crown")
    d = r.json()["detail"]
    assert r.status_code == 422 and "episode" in d["errors"] and "Crown" in d["message"]
    assert [e["episode_id"] for e in d["open_episodes"]] == [eid]
    assert (len(episodes(db, pid)), q(db, "select count(*) from visits")[0][0]) == before   # nothing was created


def test_new_treatment_keeps_what_was_typed_and_leaves_the_old_one_alone(env):
    c, db, orgs = env
    pid, eid, _ = patient_with_open_episode(db, orgs["smilecraft"])
    old = q(db, "select status from treatment_episodes where id=?", eid)
    r = book(c, pid, treatment="Crown", new_treatment=True)
    assert r.status_code == 200
    new_eid = visit_episode(db, r.json()["entity_id"])
    assert new_eid != eid
    assert q(db, "select title, treatment_type, status from treatment_episodes where id=?", new_eid) == [("Crown", "Crown", "booked")]
    assert q(db, "select status from treatment_episodes where id=?", eid) == old


def test_explicit_episode_id_attaches_and_the_treatment_comes_from_it(env):
    c, db, orgs = env
    pid, eid, treatment = patient_with_open_episode(db, orgs["smilecraft"])
    r = book(c, pid, episode_id=eid)
    assert r.status_code == 200 and visit_episode(db, r.json()["entity_id"]) == eid
    r = book(c, pid, episode_id=eid, treatment="Crown", date="2026-11-06")
    assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]
    assert book(c, pid, episode_id=eid, treatment=treatment, date="2026-11-07").status_code == 200


def test_episode_id_must_be_an_open_treatment_of_this_patient(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid, eid, _ = patient_with_open_episode(db, org)
    other_pid, other_eid, _ = q(db, "SELECT e.patient_id, e.id, 1 FROM treatment_episodes e WHERE e.organization_id=? AND e.patient_id != ? "
                                    "AND e.status IN ('active','booked') LIMIT 1", org, pid)[0]
    closed = q(db, "SELECT id FROM treatment_episodes WHERE organization_id=? AND patient_id=? AND status IN ('completed','lost') LIMIT 1", org, pid)
    foreign_org = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "SELECT id FROM treatment_episodes WHERE organization_id=? AND status='active' LIMIT 1", orgs[foreign_org])[0][0]
    count = lambda: q(db, "select count(*) from visits")[0][0]
    before = count()
    for bad in [other_eid, foreign, str(uuid.uuid4())] + ([closed[0][0]] if closed else []):
        r = book(c, pid, episode_id=bad)
        assert r.status_code == 422 and "episode_id" in r.json()["detail"]["errors"], bad
    assert count() == before   # none of the attempts created a visit anywhere


def test_validation_of_the_choice_itself(env):
    c, db, orgs = env
    pid, eid, _ = patient_with_open_episode(db, orgs["smilecraft"])
    assert book(c, pid, new_treatment=True).status_code == 422                                   # must name it
    assert book(c, pid, new_treatment=True, treatment="x").status_code == 422
    assert book(c, pid, new_treatment=True, treatment="Braces", episode_id=eid).status_code == 422   # not both
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment", "fields": {
        "new_patient": {"name": "Kavya Rao", "phone": "9812345670"}, "episode_id": eid, "date": "2026-11-05", "time": "10:00"}})
    assert r.status_code == 422


def test_patient_without_an_open_treatment_gets_one_named_after_the_typed_treatment(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = q(db, "SELECT p.id FROM patients p WHERE p.organization_id=? AND NOT EXISTS (SELECT 1 FROM treatment_episodes e WHERE e.patient_id=p.id "
                "AND e.status IN ('enquiry','contacted','booked','active')) LIMIT 1", org)
    if not pid:
        pytest.skip("every patient has an open treatment in this dataset")
    r = book(c, pid[0][0], treatment="Whitening")
    assert r.status_code == 200
    assert q(db, "select title, status from treatment_episodes where id=?", visit_episode(db, r.json()["entity_id"])) == [("Whitening", "booked")]


def test_new_patient_always_starts_a_new_treatment_with_the_typed_name(env):
    c, db, orgs = env
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment", "fields": {
        "new_patient": {"name": "Kavya Rao", "phone": "9812345670"}, "treatment": "Veneers", "date": "2026-11-05", "time": "10:00"}})
    assert r.status_code == 200
    assert q(db, "select title, treatment_type from treatment_episodes where id=?", visit_episode(db, r.json()["entity_id"])) == [("Veneers", "Veneers")]


def test_walk_in_visit_follows_the_same_rules_and_creates_active_treatments(env):
    c, db, orgs = env
    pid, eid, _ = patient_with_open_episode(db, orgs["smilecraft"])
    rec = lambda **f: c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "visit", "fields": {
        "patient_id": pid, "date": "2026-10-26", "time": "11:00", **f}})
    r = rec(treatment="Crown")
    assert r.status_code == 422 and "episode" in r.json()["detail"]["errors"]
    r = rec(treatment="Crown", new_treatment=True)
    assert r.status_code == 200
    new_eid = visit_episode(db, r.json()["entity_id"])
    assert q(db, "select title, status from treatment_episodes where id=?", new_eid) == [("Crown", "active")]
    assert rec(episode_id=eid, time="12:00").status_code == 200


def test_open_treatments_endpoint_is_tenant_scoped_and_has_no_contact_details(env):
    c, db, orgs = env
    pid, eid, _ = patient_with_open_episode(db, orgs["smilecraft"])
    r = c.get(f"/api/patients/{pid}/episodes", headers=H)
    assert r.status_code == 200 and [e["episode_id"] for e in r.json()] == [eid]
    assert set(r.json()[0]) == {"episode_id", "status", "treatment", "title", "treatment_id", "started"}
    other = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "select id from patients where organization_id=? limit 1", orgs[other])[0][0]
    assert c.get(f"/api/patients/{foreign}/episodes", headers=H).status_code == 404
    assert c.get(f"/api/patients/{uuid.uuid4()}/episodes", headers=H).status_code == 404
    assert c.get(f"/api/patients/{pid}/episodes", headers={"X-Access-Code": "bad"}).status_code == 401
