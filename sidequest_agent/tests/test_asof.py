"""Time-dependent metrics are measured as of the clinic's current date, not the demo dataset's frozen date."""
import base64
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from shared.retainiq_data import db as pg
from sidequest_agent.agent.loop import Agent, LLMReply
from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.transactions.tenants import TenantRegistry
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService
from shared.retainiq_data.views import AS_OF

PW = "correct-horse-battery-1"
TODAY = date(2026, 12, 15)


class Quiet:
    def complete(self, messages, response_format):
        raise AssertionError("no LLM expected")


def b64(s):
    return base64.b64encode(s.encode()).decode()


@pytest.fixture
def clinic(dsn, clone_db):
    db = clone_db()
    tenants = TenantRegistry(db)
    svc = ChatService(llm=Quiet(), dsn=db, tenants=tenants, access_codes={}, allow_demo_codes=False, scrypt_n=1024, today=lambda: TODAY)
    svc.platform.create_clinic("test", "newclinic", "New Clinic", "dental", "owner@new.test", "Olive Owner", owner_password=PW)
    from shared.retainiq_data import db as pg
    with pg.connect(db) as c:
        c.execute("UPDATE user_credentials SET must_change_password = 0")
    last = (TODAY - timedelta(days=5)).isoformat()                       # long after the demo snapshot of 2026-10-01
    old = (TODAY - timedelta(days=200)).isoformat()
    files = {
        "patients": b64("external_id,name,phone\nP1,Recent Rita,9876500001\nP2,Old Omar,9876500002\n"),
        "treatments": b64("external_id,patient_external_id,treatment,status,start_date\nT1,P1,Root canal,active,%s\nT2,P2,Root canal,active,%s\n" % (old, old)),
        "visits": b64("external_id,treatment_external_id,date,status,amount\nV1,T1,%s,completed,12000\nV2,T2,%s,completed,500\n" % (last, old)),
    }
    svc.imports.commit("newclinic", files, {}, svc.imports.preview("newclinic", files, {})["hash"], user_id=None, actor="test")
    c = TestClient(create_app(svc))
    r = c.post("/api/auth/login", json={"email": "owner@new.test", "password": PW})
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    return svc, c, db, tenants["newclinic"]


def health(db, org, as_of=None):
    gw = PolicyGateway(db, org, as_of=as_of)
    res = gw.execute("SELECT name, days_since_last_visit, lapse_risk_v1, value_tier_v1, lifetime_revenue_paise FROM patient_health_v1 ORDER BY name")
    assert res.ok, res.detail
    return {r[0]: r[1:] for r in res.rows}


def test_gateway_defaults_to_the_demo_date_and_accepts_another(clinic):
    svc, c, db, org = clinic
    assert PolicyGateway(db, org).as_of == AS_OF
    assert PolicyGateway(db, org, as_of="2027-01-02").as_of == "2027-01-02"


@pytest.mark.parametrize("bad", ["2026-10-01'; DROP TABLE patients; --", "yesterday", "", "2026-13-40", "1' OR '1'='1", 20261001])
def test_as_of_is_validated_before_it_reaches_sql(clinic, bad):
    svc, c, db, org = clinic
    if bad == "":
        assert PolicyGateway(db, org, as_of=bad).as_of == AS_OF        # empty means 'not given'
        return
    with pytest.raises((ValueError, TypeError)):
        PolicyGateway(db, org, as_of=bad)


def test_views_follow_the_as_of_date_not_a_frozen_one(clinic):
    svc, c, db, org = clinic
    now = health(db, org, TODAY.isoformat())
    assert now["Recent Rita"][0] == 5 and now["Recent Rita"][1] == "low" and now["Recent Rita"][2] == "high"
    assert now["Old Omar"][0] == 200 and now["Old Omar"][1] == "high"
    frozen = health(db, org)                                               # the old behaviour: Rita's visit lies after 2026-10-01
    assert frozen["Recent Rita"][3] == 0 and frozen["Recent Rita"][0] != 5


def test_dashboard_counts_imported_recent_history(clinic):
    svc, c, db, org = clinic
    d = c.get("/api/dashboard").json()
    assert d["as_of"] == d["today"] == TODAY.isoformat()
    assert d["kpis"]["visits_90d"] == 1                                    # Rita's visit; Omar's is 200 days old
    assert d["kpis"]["high_lapse_open"] == 1                               # Omar only


def test_profile_reports_health_as_of_today(clinic):
    svc, c, db, org = clinic
    pid = pg.query(db, "SELECT id FROM patients WHERE organization_id = ? AND name = 'Recent Rita'", org)[0][0]
    h = c.get(f"/api/patients/{pid}").json()["health"]
    assert h["as_of"] == TODAY.isoformat() and h["days_since_last_visit"] == 5 and h["lapse_risk_v1"] == "low"


def test_the_agent_sees_the_same_numbers_and_is_told_the_date(clinic):
    svc, c, db, org = clinic
    gw = svc.gateway("newclinic")
    assert gw.as_of == TODAY.isoformat()
    sent = []

    class Spy:
        def complete(self, messages, response_format):
            sent.append(messages[0]["content"])
            return LLMReply('{"action":"final_answer","answer":"ok","sql":null,"params":null}', 1)
    Agent(Spy(), gw).run("how many patients?")
    assert TODAY.isoformat() in sent[0] and AS_OF not in sent[0] and "{as_of}" not in sent[0]


def test_a_deployment_can_pin_the_snapshot_for_demo_data(clinic):
    svc, c, db, org = clinic
    pinned = ChatService(llm=Quiet(), dsn=db, tenants=TenantRegistry(db), access_codes={}, allow_demo_codes=False,
                         today=lambda: TODAY, snapshot="2026-10-01")
    assert pinned.gateway("newclinic").as_of == "2026-10-01"
    with pytest.raises(ValueError):
        ChatService(llm=Quiet(), dsn=db, tenants=TenantRegistry(db), access_codes={}, allow_demo_codes=False, snapshot="soon")
