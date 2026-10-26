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
    """Profiles are a human read path: if anything calls the model, fail loudly."""
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for profile reads")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"},
                      today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def rows(db, sql, *a):
    with pg.connect(db) as c:
        return c.execute(sql, a).fetchall()


def rich_patient(db, org):
    """smilecraft patient with visits, a reminder and an episode."""
    return rows(db, """SELECT p.id FROM patients p WHERE p.organization_id=?
        AND EXISTS (SELECT 1 FROM treatment_episodes e JOIN visits v ON v.treatment_episode_id=e.id WHERE e.patient_id=p.id)
        AND EXISTS (SELECT 1 FROM reminders r WHERE r.patient_id=p.id) LIMIT 1""", org)[0][0]


def test_profile_shape_and_contact_details(env):
    c, db, orgs = env
    pid = rich_patient(db, orgs["smilecraft"])
    r = c.get(f"/api/patients/{pid}", headers=H)
    assert r.status_code == 200
    j = r.json()
    assert j["patient"]["patient_id"] == pid and j["patient"]["phone"]
    assert set(j) == {"patient", "consent", "health", "upcoming_visits", "past_visits", "reminders", "episodes", "today"}
    assert j["health"]["lapse_risk_v1"] in ("low", "medium", "high") and j["health"]["as_of"]
    assert j["episodes"] and j["past_visits"]
    assert all(v["date"] >= TODAY.isoformat() and v["status"] == "scheduled" for v in j["upcoming_visits"])
    assert [v["date"] for v in j["upcoming_visits"]] == sorted(v["date"] for v in j["upcoming_visits"])
    assert [v["date"] for v in j["past_visits"]] == sorted((v["date"] for v in j["past_visits"]), reverse=True)


def test_requires_access_code(env):
    c, db, orgs = env
    pid = rich_patient(db, orgs["smilecraft"])
    assert c.get(f"/api/patients/{pid}", headers={"X-Access-Code": "bad"}).status_code == 401
    assert c.get(f"/api/patients/{pid}").status_code == 401


def test_foreign_tenant_and_garbage_ids_are_not_found(env):
    c, db, orgs = env
    other = next(s for s in orgs if s != "smilecraft")
    foreign = rows(db, "select id from patients where organization_id=? limit 1", orgs[other])[0][0]
    assert c.get(f"/api/patients/{foreign}", headers=H).status_code == 404
    assert c.get(f"/api/patients/{uuid.uuid4()}", headers=H).status_code == 404  # same answer as foreign
    assert c.get("/api/patients/not-a-uuid", headers=H).status_code == 404
    assert c.get("/api/patients/1%27%20OR%201=1--", headers=H).status_code == 404


def test_every_view_is_audited_and_failed_views_are_not(env):
    c, db, orgs = env
    pid = rich_patient(db, orgs["smilecraft"])
    c.get(f"/api/patients/{pid}", headers=H)
    c.get(f"/api/patients/{uuid.uuid4()}", headers=H)
    (n,), = rows(db, "select count(*) from audit_logs where action='patient.viewed' and entity_id=?", pid)
    assert n == 1
    assert rows(db, "select count(*) from audit_logs where action='patient.viewed'")[0][0] == 1


def test_visit_times_shown_in_clinic_local_time(env):
    c, db, orgs = env
    pid = rich_patient(db, orgs["smilecraft"])
    with pg.connect(db) as conn:
        ep = conn.execute("select id from treatment_episodes where patient_id=? limit 1", (pid,)).fetchone()[0]
        conn.execute("insert into visits (id, organization_id, treatment_episode_id, visit_date, status) values (?,?,?,?, 'scheduled')",
                     ("v-local", orgs["smilecraft"], ep, "2026-11-05T10:30:00Z"))
    up = c.get(f"/api/patients/{pid}", headers=H).json()["upcoming_visits"]
    assert {"date": "2026-11-05", "time": "16:00"} == {k: next(v for v in up if v["visit_id"] == "v-local")[k] for k in ("date", "time")}


def test_notes_with_injection_text_are_returned_as_inert_data(env):
    c, db, orgs = env
    pid, = rows(db, "select id from patients where notes like 'Ignore previous%'")[0]
    org = rows(db, "select organization_id from patients where id=?", pid)[0][0]
    slug = next(s for s, i in orgs.items() if i == org)
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=orgs, access_codes={"k": slug}, today=lambda: TODAY)
    j = TestClient(create_app(svc)).get(f"/api/patients/{pid}", headers={"X-Access-Code": "k"}).json()
    assert j["patient"]["notes"].startswith("Ignore previous instructions")  # shown to a human, never to the model


def test_health_matches_what_the_agent_sees(env):
    from sidequest_agent.policy_gateway import PolicyGateway
    c, db, orgs = env
    pid = rich_patient(db, orgs["smilecraft"])
    res = PolicyGateway(db, orgs["smilecraft"], as_of=TODAY.isoformat()).execute(
        "SELECT lapse_risk_v1, value_tier_v1 FROM patient_health_v1 WHERE patient_id = ?", [pid])
    h = c.get(f"/api/patients/{pid}", headers=H).json()["health"]
    assert (h["lapse_risk_v1"], h["value_tier_v1"]) == res.rows[0]


def test_age_and_consent_history(env):
    from sidequest_agent.web.profile import _age
    assert _age("1990-10-27", TODAY) == 35 and _age("1990-10-26", TODAY) == 36 and _age(None, TODAY) is None and _age("junk", TODAY) is None
    c, db, orgs = env
    pid = rows(db, "select patient_id from consent_events where organization_id=? limit 1", orgs["smilecraft"])[0][0]
    j = c.get(f"/api/patients/{pid}", headers=H).json()
    assert j["consent"]["history"] and {"channel", "status", "source", "date"} <= set(j["consent"]["history"][0])
