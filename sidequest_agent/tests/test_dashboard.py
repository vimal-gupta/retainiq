from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.web.app import create_app
from sidequest_agent.web.dashboard import MONTHS, load_dashboard
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for the dashboard")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"},
                      today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def one(db, sql, *a):
    with pg.connect(db) as c:
        return c.execute(sql, a).fetchone()[0]


def test_requires_access_code_and_never_calls_llm(env):
    c, _, _ = env
    assert c.get("/api/dashboard").status_code == 401
    assert c.get("/api/dashboard", headers={"X-Access-Code": "bad"}).status_code == 401
    assert c.get("/api/dashboard", headers=H).status_code == 200


def test_kpis_agree_with_the_governed_views(env):
    c, db, orgs = env
    d = c.get("/api/dashboard", headers=H).json()
    from sidequest_agent.policy_gateway import PolicyGateway
    gw = PolicyGateway(db, orgs["smilecraft"], as_of=TODAY.isoformat())
    n, hv = gw.execute("SELECT COUNT(*), SUM(CASE WHEN lapse_risk_v1='high' AND value_tier_v1='high' AND has_open_episode=1 "
                       "THEN 1 ELSE 0 END) FROM patient_health_v1").rows[0]
    assert d["kpis"]["patients"] == n and d["kpis"]["high_value_at_risk"] == hv
    assert d["as_of"] == d["today"] == TODAY.isoformat()
    assert d["definitions"]["lapse_high_days"] > d["definitions"]["lapse_medium_days"] > 0
    # the chart and the tiles are two views of the same population
    assert sum(sum(v for k, v in row.items() if k != "tier") for row in d["lapse_by_value"]) == n
    assert len(d["attention"]) == min(8, hv) and all(a["days_since_last_visit"] for a in d["attention"])


def test_monthly_is_twelve_contiguous_full_months_before_the_snapshot(env):
    d = env[0].get("/api/dashboard", headers=H).json()["monthly"]
    assert len(d) == MONTHS == 12
    assert d[0]["month"] == "2025-10" and d[-1]["month"] == "2026-09"  # snapshot is 2026-10-01: Oct is partial, excluded
    assert [m["month"] for m in d] == sorted(m["month"] for m in d)
    assert sum(m["completed"] for m in d) > 0 and all(m["revenue_paise"] >= 0 for m in d)


def test_tenant_isolation(env):
    c, db, orgs = env
    mine = c.get("/api/dashboard", headers=H).json()
    other = next(s for s in orgs if s != "smilecraft")
    theirs = load_dashboard(db, orgs[other], TODAY)
    assert mine["kpis"]["patients"] != theirs["kpis"]["patients"] or mine["monthly"] != theirs["monthly"]
    mine_ids = {r[0] for r in pg.query(db, "select id from patients where organization_id=?", orgs["smilecraft"])}
    for key in ("attention", "upcoming", "overdue"):
        assert all(r["patient_id"] in mine_ids for r in mine[key])


def test_upcoming_uses_real_today_and_clinic_local_time(env):
    c, db, orgs = env
    d = c.get("/api/dashboard", headers=H).json()
    assert all(v["date"] >= TODAY.isoformat() for v in d["upcoming"])
    assert [(v["date"], v["time"]) for v in d["upcoming"]] == sorted((v["date"], v["time"]) for v in d["upcoming"])
    assert all(r["due_date"] < TODAY.isoformat() for r in d["overdue"])
    assert d["kpis"]["overdue_followups"] >= len(d["overdue"])


def test_a_new_booking_shows_up_and_moves_the_counter(env):
    c, db, orgs = env
    before = c.get("/api/dashboard", headers=H).json()["kpis"]["upcoming_7d"]
    pid = one(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])
    r = c.post("/api/commit", headers=H, json={"proposal_id": str(uuid.uuid4()), "kind": "appointment",
                                                "fields": {"patient_id": pid, "date": "2026-10-27", "time": "09:00"}})
    assert r.status_code == 200
    d = c.get("/api/dashboard", headers=H).json()
    assert d["kpis"]["upcoming_7d"] == before + 1
    assert any(v["patient_id"] == pid and v["date"] == "2026-10-27" and v["time"] == "09:00" for v in d["upcoming"] + [])


def test_no_show_rate_is_a_fraction(env):
    k = env[0].get("/api/dashboard", headers=H).json()["kpis"]
    assert 0 <= k["no_show_rate_90d"] <= 1 and k["visits_90d"] > 0
