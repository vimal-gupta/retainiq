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
        raise AssertionError("LLM must not be called for consent changes")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def patient(db, org, consent, channel="whatsapp"):
    return q(db, "SELECT id FROM patients WHERE organization_id=? AND communication_consent_status=? AND preferred_channel=? ORDER BY id LIMIT 1",
             org, consent, channel)[0][0]


def post(c, pid, **fields):
    body = {"patient_id": pid, "status": "granted", "source": "front_desk", "attested": True, **fields}
    return c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "consent", "fields": body})


def test_grant_updates_state_history_and_audit(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "unknown")
    r = post(c, pid, note="told us at the desk")
    assert r.status_code == 200 and "agreed to be contacted" in r.json()["summary"]
    assert q(db, "select communication_consent_status, communication_consent_source, communication_consent_at is not null "
                 "from patients where id=?", pid) == [("granted", "front_desk", 1)]
    ev = q(db, "select channel, status, source from consent_events where patient_id=? order by recorded_at desc, seq desc limit 1", pid)
    assert ev == [("any", "granted", "front_desk")]
    (action, meta), = q(db, "select action, metadata_json from audit_logs where entity_id=? and action='consent.updated'", pid)
    m = json.loads(meta)
    assert (m["from"], m["to"], m["note"]) == ("unknown", "granted", "told us at the desk") and m["actor"].startswith("web:")


def test_granting_requires_explicit_attestation_but_revoking_does_not(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "unknown")
    r = post(c, pid, attested=False)
    assert r.status_code == 422 and "attested" in r.json()["detail"]["errors"]
    assert q(db, "select communication_consent_status from patients where id=?", pid) == [("unknown",)]
    r = post(c, pid, status="revoked", attested=False, source="patient_request")
    assert r.status_code == 200
    assert q(db, "select communication_consent_status from patients where id=?", pid) == [("revoked",)]


def test_reenabling_after_opt_out_needs_a_reason(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "revoked")
    r = post(c, pid)
    assert r.status_code == 422 and "note" in r.json()["detail"]["errors"]
    assert post(c, pid, note="ok").status_code == 422  # too short to be a reason
    assert q(db, "select communication_consent_status from patients where id=?", pid) == [("revoked",)]
    assert post(c, pid, note="Patient asked to resume reminders on a call").status_code == 200
    assert q(db, "select communication_consent_status from patients where id=?", pid) == [("granted",)]


def test_noop_is_a_conflict_and_changes_nothing(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "granted")
    before = q(db, "select count(*) from consent_events where patient_id=?", pid)
    r = post(c, pid)
    assert r.status_code == 409 and "already" in r.json()["detail"]["message"]
    assert q(db, "select count(*) from consent_events where patient_id=?", pid) == before


def test_commit_is_idempotent(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "unknown")
    body = {"proposal_id": str(uuid.uuid4()), "kind": "consent",
            "fields": {"patient_id": pid, "status": "granted", "source": "intake_form", "attested": True}}
    a, b = c.post("/api/commit", headers=H, json=body).json(), c.post("/api/commit", headers=H, json=body).json()
    assert b["already_committed"] and a["entity_id"] == b["entity_id"]
    assert q(db, "select count(*) from audit_logs where entity_id=? and action='consent.updated'", pid)[0][0] == 1


def test_validation_and_tenant_isolation(env):
    c, db, orgs = env
    pid = patient(db, orgs["smilecraft"], "unknown")
    assert post(c, pid, source="trust_me").status_code == 422
    assert post(c, pid, status="maybe").status_code == 422
    assert post(c, "not-a-uuid").status_code == 422
    assert post(c, pid, note="x" * 201).status_code == 422
    other = next(s for s in orgs if s != "smilecraft")
    foreign = q(db, "select id from patients where organization_id=? and communication_consent_status='unknown' limit 1", orgs[other])[0][0]
    assert post(c, foreign).status_code == 404
    assert q(db, "select communication_consent_status from patients where id=?", foreign) == [("unknown",)]
    assert c.post("/api/commit", headers={"X-Access-Code": "bad"}, json={"proposal_id": str(uuid.uuid4()), "kind": "consent", "fields": {}}).status_code == 401


def test_consent_change_flows_into_reminders_profile_and_dashboard(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org, "unknown")
    due = (TODAY + timedelta(days=2)).isoformat()
    rid = str(uuid.uuid4())
    with pg.connect(db) as conn:
        conn.execute("INSERT INTO reminders (id, organization_id, patient_id, reminder_type, title, due_at, status) "
                     "VALUES (?,?,?,'follow_up','Follow up: Root canal',?,'pending')", (rid, org, pid, f"{due}T04:30:00Z"))
    listed = lambda: [i for i in c.get("/api/dashboard", headers=H).json()["followups"]["items"] if i["reminder_id"] == rid][0]
    assert not listed()["can_send"] and c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 409
    assert post(c, pid).status_code == 200
    assert listed()["can_send"] and c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 200
    prof = c.get(f"/api/patients/{pid}", headers=H).json()["consent"]
    assert prof["status"] == "granted" and prof["source"] == "front_desk" and prof["history"][0]["status"] == "granted"
    assert post(c, pid, status="revoked", source="patient_request").status_code == 200  # opt-out blocks sending again
    assert not listed()["can_send"] and c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 409
