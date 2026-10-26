import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.agent.loop import LLMReply
from sidequest_agent.transactions import CommandService, DomainError
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)


@pytest.fixture
def db(clone_db):
    """Per-test writable copy: the session DB must stay pristine for other tests."""
    dst = clone_db()
    return dst


@pytest.fixture
def svc(db, org_ids):
    return CommandService(db, org_ids, today=lambda: TODAY)


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def patient(db, org_ids, slug="smilecraft", name="Arjun Menon"):
    return q(db, "select id from patients where organization_id=? and name=?", org_ids[slug], name)[0][0]


def appt(pid, d="2026-10-28", t="10:00", **kw):
    return {"patient_id": pid, "date": d, "time": t, **kw}


def test_appointment_creates_visit_in_utc_and_audits(svc, db, org_ids):
    pid = patient(db, org_ids)
    r = svc.commit("smilecraft", str(uuid.uuid4()), "appointment", appt(pid, treatment="filling", new_treatment=True), "web:abc")
    (visit_date, status), = q(db, "select visit_date, status from visits where id=?", r.entity_id)
    assert status == "scheduled" and visit_date == "2026-10-28T04:30:00Z"  # 10:00 IST
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=?", r.entity_id)
    assert action == "appointment.created" and json.loads(meta)["actor"] == "web:abc"


def test_commit_is_idempotent(svc, db, org_ids):
    pid, key = patient(db, org_ids), str(uuid.uuid4())
    first = svc.commit("smilecraft", key, "appointment", appt(pid), "a")
    again = svc.commit("smilecraft", key, "appointment", appt(pid, t="15:00"), "a")
    assert again.already_committed and again.entity_id == first.entity_id
    assert q(db, "select count(*) from visits where id=?", first.entity_id)[0][0] == 1
    assert q(db, "select count(*) from audit_logs where entity_id=?", first.entity_id)[0][0] == 1


def test_cross_tenant_patient_is_not_found(svc, db, org_ids):
    foreign = patient(db, org_ids, "smilecraft")
    other = next(s for s in org_ids if s != "smilecraft")
    with pytest.raises(DomainError) as e:
        svc.commit(other, str(uuid.uuid4()), "appointment", appt(foreign), "a")
    assert e.value.status == 404


def test_proposal_of_another_tenant_looks_missing(svc, db, org_ids):
    pid, key = patient(db, org_ids), str(uuid.uuid4())
    svc.commit("smilecraft", key, "appointment", appt(pid), "a")
    other = next(s for s in org_ids if s != "smilecraft")
    other_pid = q(db, "select id from patients where organization_id=? limit 1", org_ids[other])[0][0]
    with pytest.raises(DomainError) as e:
        svc.commit(other, key, "appointment", appt(other_pid), "a")
    assert e.value.status == 404


def test_duplicate_same_day_conflicts_and_rolls_back(svc, db, org_ids):
    pid = patient(db, org_ids)
    svc.commit("smilecraft", str(uuid.uuid4()), "appointment", appt(pid), "a")
    key = str(uuid.uuid4())
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", key, "appointment", appt(pid, t="16:00"), "a")
    assert e.value.status == 409
    assert q(db, "select count(*) from agent_proposals where id=?", key)[0][0] == 0  # failed commit leaves nothing


def test_past_date_and_bad_fields_rejected(svc, db, org_ids):
    pid = patient(db, org_ids)
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", str(uuid.uuid4()), "appointment", appt(pid, d="2026-10-01"), "a")
    assert e.value.status == 422
    for bad in (appt(pid, t="25:00"), appt("not-a-uuid"), {**appt(pid), "organization_id": "x"}):
        with pytest.raises(DomainError) as e:
            svc.commit("smilecraft", str(uuid.uuid4()), "appointment", bad, "a")
        assert e.value.status == 422 and e.value.extra["errors"]


def test_followup_creates_reminder(svc, db, org_ids):
    pid = patient(db, org_ids)
    r = svc.commit("smilecraft", str(uuid.uuid4()), "followup",
                   {"patient_id": pid, "due_date": "2026-10-30", "reason": "check healing"}, "a")
    (rtype, due, status), = q(db, "select reminder_type, due_at, status from reminders where id=?", r.entity_id)
    assert (rtype, status, due) == ("follow_up", "pending", "2026-10-30T04:30:00Z")


def test_lead_created_and_duplicate_phone_conflicts(svc, db, org_ids):
    f = {"name": "Meera Kapoor", "phone": "98765 43210", "source": "instagram", "interest": "whitening"}
    r = svc.commit("smilecraft", str(uuid.uuid4()), "lead", f, "a")
    (phone, source, notes), = q(db, "select phone, source, notes from leads where id=?", r.entity_id)
    assert phone == "+919876543210" and source == "instagram" and "whitening" in notes
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", str(uuid.uuid4()), "lead", f, "a")
    assert e.value.status == 409


NEW = {"name": "Kavya Rao", "phone": "91234 56789", "consent_granted": True}


def test_register_patient_with_consent_and_audit(svc, db, org_ids):
    r = svc.commit("smilecraft", str(uuid.uuid4()), "patient",
                   {**NEW, "email": "k@example.com", "date_of_birth": "1990-05-04"}, "web:x")
    row = q(db, "select phone, communication_consent_status, communication_consent_source, preferred_channel, "
                "date_of_birth from patients where id=?", r.entity_id)[0]
    assert row == ("+919123456789", "granted", "front_desk", "whatsapp", "1990-05-04")
    assert q(db, "select channel, status, source from consent_events where patient_id=?", r.entity_id) == [("any", "granted", "front_desk")]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='patient.created'", r.entity_id)[0][0] == 1


def test_consent_is_never_assumed(svc, db, org_ids):
    r = svc.commit("smilecraft", str(uuid.uuid4()), "patient", {"name": "No Consent", "phone": "9123456780"}, "a")
    assert q(db, "select communication_consent_status, communication_consent_at from patients where id=?", r.entity_id) == [("unknown", None)]
    assert q(db, "select count(*) from consent_events where patient_id=?", r.entity_id)[0][0] == 0


def test_register_same_person_twice_conflicts_but_shared_phone_allowed(svc, db, org_ids):
    svc.commit("smilecraft", str(uuid.uuid4()), "patient", NEW, "a")
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", str(uuid.uuid4()), "patient", {**NEW, "phone": "+91 91234-56789"}, "a")
    assert e.value.status == 409 and e.value.extra["patient_id"]
    svc.commit("smilecraft", str(uuid.uuid4()), "patient", {**NEW, "name": "Meena Rao"}, "a")  # family number


def test_registering_converts_matching_lead(svc, db, org_ids):
    lead = svc.commit("smilecraft", str(uuid.uuid4()), "lead", {"name": "Kavya", "phone": "9123456789"}, "a")
    p = svc.commit("smilecraft", str(uuid.uuid4()), "patient", NEW, "a")
    assert q(db, "select status, converted_patient_id from leads where id=?", lead.entity_id) == [("converted", p.entity_id)]


def test_book_new_patient_in_one_transaction(svc, db, org_ids):
    r = svc.commit("smilecraft", str(uuid.uuid4()), "appointment",
                   {"new_patient": NEW, "date": "2026-10-28", "time": "11:00", "treatment": "filling"}, "a")
    assert "new patient" in r.summary
    (pid,), = q(db, "select e.patient_id from visits v join treatment_episodes e on e.id=v.treatment_episode_id where v.id=?", r.entity_id)
    assert q(db, "select name from patients where id=?", pid) == [("Kavya Rao",)]
    assert q(db, "select status from treatment_episodes where patient_id=?", pid) == [("booked",)]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='patient.created'", pid)[0][0] == 1


def test_failed_booking_leaves_no_orphan_patient(svc, db, org_ids):
    before = q(db, "select count(*) from patients")[0][0]
    with pytest.raises(DomainError):
        svc.commit("smilecraft", str(uuid.uuid4()), "appointment",
                   {"new_patient": NEW, "date": "2026-10-01", "time": "11:00"}, "a")  # past date
    assert q(db, "select count(*) from patients")[0][0] == before


def test_followup_for_new_patient(svc, db, org_ids):
    r = svc.commit("smilecraft", str(uuid.uuid4()), "followup",
                   {"new_patient": NEW, "due_date": "2026-10-30", "reason": "intro call"}, "a")
    assert "new patient" in r.summary and q(db, "select patient_id from reminders where id=?", r.entity_id)[0][0]


def test_patient_xor_new_patient_and_nested_errors(svc, db, org_ids):
    pid = patient(db, org_ids)
    for bad in ({"date": "2026-10-28", "time": "10:00"},
                {"patient_id": pid, "new_patient": NEW, "date": "2026-10-28", "time": "10:00"}):
        with pytest.raises(DomainError) as e:
            svc.commit("smilecraft", str(uuid.uuid4()), "appointment", bad, "a")
        assert e.value.status == 422
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", str(uuid.uuid4()), "appointment",
                   {"new_patient": {"name": "X Y", "phone": "123"}, "date": "2026-10-28", "time": "10:00"}, "a")
    assert "new_patient.phone" in e.value.extra["errors"]


def test_dob_must_be_plausible(svc):
    for dob in ("2030-01-01", "1800-01-01"):
        with pytest.raises(DomainError) as e:
            svc.commit("smilecraft", str(uuid.uuid4()), "patient", {**NEW, "date_of_birth": dob}, "a")
        assert e.value.status == 422


def test_llm_draft_expires(db, org_ids):
    now = [1000.0]
    s = CommandService(db, org_ids, today=lambda: TODAY, clock=lambda: now[0])
    pid = patient(db, org_ids)
    key = s.create_proposal("smilecraft", "appointment", {}, "a")
    now[0] += 25 * 3600
    with pytest.raises(DomainError) as e:
        s.commit("smilecraft", key, "appointment", appt(pid), "a")
    assert e.value.status == 410


def test_kind_mismatch_rejected(svc, db, org_ids):
    key = svc.create_proposal("smilecraft", "lead", {}, "a")
    with pytest.raises(DomainError) as e:
        svc.commit("smilecraft", key, "appointment", appt(patient(db, org_ids)), "a")
    assert e.value.status == 409


class DraftLLM:
    def complete(self, messages, response_format):
        return LLMReply(json.dumps(dict(kind="appointment", person_name="Arjun Menon", phone=None, email=None,
                                        day=28, month=10, year=2026, relative_date=None, in_days=None, time="10:00", treatment=None, source=None,
                                        reason=None, notes=None)), 30)


@pytest.fixture
def client(db, org_ids):
    s = ChatService(llm=DraftLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"},
                    today=lambda: TODAY)
    return TestClient(create_app(s)), db


H = {"X-Access-Code": "good"}


def test_api_draft_then_commit_flow(client):
    c, db = client
    d = c.post("/api/draft", json={"question": "book Arjun Menon"}, headers=H).json()
    assert d["status"] == "ready" and d["proposal_id"]
    fields = {"patient_id": d["draft"]["patient"]["patient_id"], "date": d["draft"]["date"], "time": d["draft"]["time"]}
    body = {"proposal_id": d["proposal_id"], "kind": "appointment", "fields": fields}
    r1 = c.post("/api/commit", json=body, headers=H)
    r2 = c.post("/api/commit", json=body, headers=H)
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["entity_id"] == r2.json()["entity_id"] and r2.json()["already_committed"]


def test_api_commit_requires_code_and_surfaces_field_errors(client):
    c, _ = client
    body = {"proposal_id": str(uuid.uuid4()), "kind": "lead", "fields": {"name": "X", "phone": "123"}}
    assert c.post("/api/commit", json=body, headers={"X-Access-Code": "bad"}).status_code == 401
    r = c.post("/api/commit", json=body, headers=H)
    assert r.status_code == 422 and "phone" in r.json()["detail"]["errors"]


def test_patient_search_is_tenant_scoped_and_has_no_contact_details(client, org_ids):
    c, db = client
    rows = c.get("/api/patients", params={"q": "arjun"}, headers=H).json()
    assert rows and set(rows[0]) == {"patient_id", "name", "consent_status", "detail"}
    mine = {r[0] for r in q(db, "select id from patients where organization_id=?", org_ids["smilecraft"])}
    assert all(r["patient_id"] in mine for r in rows)
    assert c.get("/api/patients", params={"q": "a"}, headers=H).json() == []
