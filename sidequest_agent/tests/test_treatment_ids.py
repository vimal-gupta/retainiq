import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.drafting import Drafter
from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.transactions import CommandService
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
DENTAL = {"X-Access-Code": "dental-code"}
PHYSIO = {"X-Access-Code": "physio-code"}
ADMIN = {"X-Access-Code": "platform-admin-code-1"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called here")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, today=lambda: TODAY,
                      access_codes={"dental-code": "smilecraft", "physio-code": "motionworks"},
                      admin_codes={"platform-admin-code-1": "alice"})
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def tid(db, org, name):
    return q(db, "select id from clinic_treatments where organization_id=? and name=?", org, name)[0][0]


def commit(c, kind, headers=DENTAL, **fields):
    return c.post("/api/commit", headers=headers, json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields})


def patient(db, org, name="Arjun Menon"):
    return q(db, "select id from patients where organization_id=? and name=?", org, name)[0][0]


# -------------------------------------------------------------- the reference is what is stored
def test_a_new_treatment_stores_the_catalog_id_and_a_name_snapshot(env):
    c, db, orgs = env
    org, pid = orgs["smilecraft"], patient(db, orgs["smilecraft"])
    r = commit(c, "episode_start", patient_id=pid, treatment_id=tid(db, org, "Veneers"))
    assert r.status_code == 200
    assert q(db, "select clinic_treatment_id, treatment_type, title from treatment_episodes where id=?", r.json()["entity_id"]) == \
        [(tid(db, org, "Veneers"), "Veneers", "Veneers")]


def test_a_name_resolves_to_the_same_reference_as_its_id(env):
    c, db, orgs = env
    org, pid = orgs["smilecraft"], patient(db, orgs["smilecraft"])
    by_name = commit(c, "episode_start", patient_id=pid, treatment="  veneers ").json()["entity_id"]
    assert q(db, "select clinic_treatment_id from treatment_episodes where id=?", by_name) == [(tid(db, org, "Veneers"),)]


def test_id_and_name_must_agree(env):
    c, db, orgs = env
    org, pid = orgs["smilecraft"], patient(db, orgs["smilecraft"])
    r = commit(c, "episode_start", patient_id=pid, treatment_id=tid(db, org, "Crown"), treatment="Veneers")
    assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]
    assert commit(c, "episode_start", patient_id=pid, treatment_id=tid(db, org, "Crown"), treatment="crown").status_code == 200


@pytest.mark.parametrize("bad", [0, -3, 999999, "abc", 1.5])
def test_unknown_or_malformed_ids_are_refused(env, bad):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"])
    n = q(db, "select count(*) from treatment_episodes")[0][0]
    assert commit(c, "episode_start", patient_id=pid, treatment_id=bad).status_code == 422
    assert q(db, "select count(*) from treatment_episodes")[0][0] == n


def test_another_clinics_id_and_a_retired_id_are_refused(env):
    c, db, orgs = env
    org, pid = orgs["smilecraft"], patient(db, orgs["smilecraft"])
    foreign = tid(db, orgs["motionworks"], "Knee rehab")
    r = commit(c, "episode_start", patient_id=pid, treatment_id=foreign)
    assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]
    mine = tid(db, org, "Whitening")
    assert commit(c, "treatment_retire", name="Whitening").status_code == 200
    assert commit(c, "episode_start", patient_id=pid, treatment_id=mine).status_code == 422


def test_starting_a_treatment_requires_one(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"])
    r = commit(c, "episode_start", patient_id=pid)
    assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]


# -------------------------------------------------------------- bookings by id, and the Consultation default
def test_booking_with_the_id_of_the_open_treatment_attaches_to_it(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid, eid, tr = q(db, "select patient_id, id, clinic_treatment_id from treatment_episodes where organization_id=? and status='active' limit 1", org)[0]
    r = commit(c, "appointment", patient_id=pid, date="2026-11-05", time="10:00", treatment_id=tr)
    assert r.status_code == 200 and q(db, "select treatment_episode_id from visits where id=?", r.json()["entity_id"]) == [(eid,)]


def test_a_different_treatment_id_forces_a_choice_and_new_treatment_stores_it(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid, eid, tr = q(db, "select patient_id, id, clinic_treatment_id from treatment_episodes where organization_id=? and status='active' limit 1", org)[0]
    other = next(r[0] for r in q(db, "select id from clinic_treatments where organization_id=? and id != ? and active=1", org, tr))
    book = lambda **f: commit(c, "appointment", patient_id=pid, date="2026-11-05", time="10:00", **f)
    assert book(treatment_id=other).status_code == 422
    r = book(treatment_id=other, new_treatment=True)
    assert r.status_code == 200
    new_eid = q(db, "select treatment_episode_id from visits where id=?", r.json()["entity_id"])[0][0]
    assert new_eid != eid and q(db, "select clinic_treatment_id from treatment_episodes where id=?", new_eid) == [(other,)]


def test_no_treatment_chosen_for_a_new_episode_defaults_to_the_clinics_consultation(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    r = commit(c, "appointment", new_patient={"name": "Kavya Rao", "phone": "9812345670"}, date="2026-11-05", time="10:00")
    assert r.status_code == 200
    eid = q(db, "select treatment_episode_id from visits where id=?", r.json()["entity_id"])[0][0]
    assert q(db, "select clinic_treatment_id, title from treatment_episodes where id=?", eid) == [(tid(db, org, "Consultation"), "Consultation")]


def test_a_clinic_without_a_consultation_entry_must_choose(env):
    c, db, orgs = env
    org = orgs["motionworks"]
    assert q(db, "select count(*) from clinic_treatments where organization_id=? and name='Consultation'", org) == [(0,)]
    body = dict(new_patient={"name": "Kavya Rao", "phone": "9812345670"}, date="2026-11-05", time="10:00")
    r = commit(c, "appointment", PHYSIO, **body)
    assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]
    assert q(db, "select count(*) from patients where name='Kavya Rao'") == [(0,)]          # nothing half-created
    assert commit(c, "appointment", PHYSIO, treatment_id=tid(db, org, "Knee rehab"), **body).status_code == 200


# -------------------------------------------------------------- renaming
def rename(c, category, old, new, headers=ADMIN):
    return c.post("/api/admin/master-treatments/rename", headers=headers, json={"category": category, "name": old, "new_name": new})


def test_rename_is_one_update_per_clinic_and_every_view_follows(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid, eid, tr = q(db, "select e.patient_id, e.id, e.clinic_treatment_id from treatment_episodes e join clinic_treatments t on t.id=e.clinic_treatment_id "
                         "where e.organization_id=? and t.name='Root canal' and e.status='active' limit 1", org)[0]
    r = rename(c, "dental", "Root canal", "Endodontic treatment")
    assert r.status_code == 200 and r.json() == {"from": "Root canal", "to": "Endodontic treatment", "clinics_updated": 1, "clinics_skipped": 0}
    assert q(db, "select name from clinic_treatments where id=?", tr) == [("Endodontic treatment",)]
    assert q(db, "select clinic_treatment_id from treatment_episodes where id=?", eid) == [(tr,)]           # the reference did not move
    assert q(db, "select treatment_type from treatment_episodes where id=?", eid) == [("Root canal",)]      # history snapshot untouched
    assert [t["name"] for t in c.get("/api/treatments", headers=DENTAL).json()["treatments"] if t["id"] == tr] == ["Endodontic treatment"]
    names = [e["title"] for e in c.get(f"/api/patients/{pid}/episodes", headers=DENTAL).json() if e["episode_id"] == eid]
    assert names == ["Endodontic treatment"]
    prof = c.get(f"/api/patients/{pid}", headers=DENTAL).json()
    assert [e["title"] for e in prof["episodes"] if e["episode_id"] == eid] == ["Endodontic treatment"]
    gw = PolicyGateway(db, org)
    assert gw.execute("SELECT treatment, treatment_type FROM episodes_v1 WHERE episode_id = ?", [eid]).rows == [("Endodontic treatment", "Root canal")]


def test_a_renamed_name_is_what_forms_and_the_server_accept(env):
    c, db, orgs = env
    org, pid = orgs["smilecraft"], patient(db, orgs["smilecraft"])
    rename(c, "dental", "Crown", "Dental crown")
    assert commit(c, "episode_start", patient_id=pid, treatment="Crown").status_code == 422        # the old spelling is gone
    assert commit(c, "episode_start", patient_id=pid, treatment="dental CROWN").status_code == 200


def test_rename_validation_conflicts_and_audit(env):
    c, db, orgs = env
    assert rename(c, "dental", "Crown", "Filling").status_code == 409                                # already exists in the category
    assert rename(c, "dental", "Nope", "Something").status_code == 422
    assert rename(c, "dental", "Crown", "x").status_code == 422
    assert rename(c, "dental", "Crown", "Dental crown", {"X-Access-Code": "dental-code"}).status_code == 403
    assert q(db, "select name from master_treatments where category='dental' and name='Crown'") == [("Crown",)]
    rename(c, "dental", "Crown", "Dental crown")
    top = c.get("/api/admin/audit", headers=ADMIN).json()[0]
    assert (top["action"], top["target"], top["detail"]["to"]) == ("master_treatment.renamed", "dental/Crown", "Dental crown")


def test_a_clinic_that_already_has_the_new_name_is_skipped_not_overwritten(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    with pg.connect(db) as conn:      # a custom entry that already uses the target name
        conn.execute("INSERT INTO clinic_treatments (organization_id, name, source) VALUES (?, 'Dental crown', 'custom')", (org,))
    r = rename(c, "dental", "Crown", "Dental crown")
    assert r.status_code == 200 and r.json()["clinics_skipped"] == 1 and r.json()["clinics_updated"] == 0
    assert q(db, "select count(*) from clinic_treatments where organization_id=? and name='Crown'", org) == [(1,)]


# -------------------------------------------------------------- the agent's view, reports, retirement
def test_the_agents_view_exposes_the_canonical_name_and_master_category(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org)
    custom = commit(c, "treatment_add", name="Night guard")
    assert custom.status_code == 200
    e1 = commit(c, "episode_start", patient_id=pid, treatment="Night guard").json()["entity_id"]
    e2 = commit(c, "episode_start", patient_id=pid, treatment="Veneers").json()["entity_id"]
    gw = PolicyGateway(db, org)
    rows = dict((r[0], r[1:]) for r in gw.execute("SELECT episode_id, treatment, treatment_category FROM episodes_v1 WHERE episode_id IN (?, ?)", [e1, e2]).rows)
    assert rows[e1] == ("Night guard", None) and rows[e2] == ("Veneers", "dental")      # custom treatments have no master category


def test_episodes_group_by_master_treatment_across_clinics(env):
    c, db, orgs = env
    with pg.connect(db) as conn:      # a second dental clinic: same master treatments, its own list
        conn.execute("INSERT INTO organizations (id, name, slug) VALUES ('org-x', 'Bright Dental', 'brightdental')")
        conn.execute("INSERT INTO clinic_settings (organization_id, category) VALUES ('org-x', 'dental')")
    CommandService(db, {**orgs, "brightdental": "org-x"})
    rows = q(db, "select m.name, count(distinct e.organization_id) from treatment_episodes e join clinic_treatments t on t.id=e.clinic_treatment_id "
                 "join master_treatments m on m.id=t.master_treatment_id where m.category='dental' group by m.id")
    assert rows and all(n >= 1 for _, n in rows)
    ids = {r[0] for r in q(db, "select master_treatment_id from clinic_treatments where name='Braces' and master_treatment_id is not null")}
    assert len(ids) == 1                       # "Braces" is the same master treatment in both dental clinics (one grouping key)
    assert q(db, "select count(*) from clinic_treatments where name='Braces'") == [(2,)]


def test_retiring_keeps_the_reference_and_the_display(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid, eid, tr = q(db, "select e.patient_id, e.id, e.clinic_treatment_id from treatment_episodes e join clinic_treatments t on t.id=e.clinic_treatment_id "
                         "where e.organization_id=? and t.name='Braces' and e.status='active' limit 1", org)[0]
    assert commit(c, "treatment_retire", name="Braces").status_code == 200
    assert q(db, "select clinic_treatment_id from treatment_episodes where id=?", eid) == [(tr,)]
    assert [e["title"] for e in c.get(f"/api/patients/{pid}/episodes", headers=DENTAL).json() if e["episode_id"] == eid] == ["Braces"]


# -------------------------------------------------------------- database-level protections
def test_the_database_refuses_a_cross_clinic_reference(env):
    c, db, orgs = env
    foreign = tid(db, orgs["motionworks"], "Knee rehab")
    eid = q(db, "select id from treatment_episodes where organization_id=? limit 1", orgs["smilecraft"])[0][0]
    with pg.connect(db) as conn:
        with pytest.raises(pg.IntegrityError, match="another organization"):
            conn.execute("UPDATE treatment_episodes SET clinic_treatment_id = ? WHERE id = ?", (foreign, eid))


def test_backfill_links_old_episodes_without_touching_updated_at(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    with pg.connect(db) as conn:
        conn.execute("UPDATE treatment_episodes SET clinic_treatment_id = NULL, updated_at = '2020-01-02T03:04:05Z' WHERE organization_id = ?", (org,))
    assert q(db, "select count(*) from treatment_episodes where organization_id=? and clinic_treatment_id is null", org)[0][0] > 0
    CommandService(db, orgs)                                           # = application restart
    assert q(db, "select count(*) from treatment_episodes where organization_id=? and clinic_treatment_id is null", org) == [(0,)]
    assert q(db, "select count(*) from treatment_episodes where organization_id=? and updated_at != '2020-01-02T03:04:05Z'", org) == [(0,)]
    assert q(db, "select count(*) from pg_trigger where tgname='trg_treatment_episodes_touch'") == [(1,)]       # the touch trigger stays in place (backfill suppresses it per transaction)


# -------------------------------------------------------------- AI draft carries the id
def test_the_draft_carries_the_treatment_id(env):
    from sidequest_agent.agent.loop import LLMReply
    c, db, orgs = env
    org = orgs["smilecraft"]

    class LLM:
        def complete(self, messages, response_format):
            return LLMReply(json.dumps(dict(kind="appointment", person_name="Arjun Menon", phone=None, email=None, day=5, month=11, year=2026,
                                            relative_date=None, in_days=None, time="10:00", treatment="root canal", source=None, reason=None, notes=None)), 20)

    gw = PolicyGateway(db, org)
    entries = [{"id": t["id"], "name": t["name"]} for t in c.get("/api/treatments", headers=DENTAL).json()["treatments"]]
    r = Drafter(LLM(), gw, lambda: TODAY, treatments=entries).draft("x")
    assert r.draft["treatment"] == "Root canal" and r.draft["treatment_id"] == tid(db, org, "Root canal")
    # the draft's id and name are accepted by the write path as they are
    ok = commit(c, "appointment", patient_id=patient(db, org), date="2026-11-05", time="10:00",
                treatment_id=r.draft["treatment_id"], treatment=r.draft["treatment"])
    # the draft's id and name are never rejected as an invalid treatment (only "choose which treatment" can come back)
    assert ok.status_code == 200 or set(ok.json()["detail"]["errors"]) == {"episode"}
    unknown = Drafter(LLM(), gw, lambda: TODAY, treatments=[{"id": 1, "name": "Crown"}]).draft("x")
    assert unknown.draft["treatment"] is None and "treatment_id" not in unknown.draft
