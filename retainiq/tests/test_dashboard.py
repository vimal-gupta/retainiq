from retainiq.data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from retainiq.web.app import create_app
from retainiq.web.dashboard import MONTHS, load_dashboard
from retainiq.web.service import ChatService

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
    from retainiq.policy_gateway import PolicyGateway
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


def test_retention_and_recovered_revenue_come_from_the_governed_views(env):
    c, db, orgs = env
    d = c.get("/api/dashboard", headers=H).json()
    from retainiq.policy_gateway import PolicyGateway
    gw = PolicyGateway(db, orgs["smilecraft"], as_of=TODAY.isoformat())
    (m1, r1), (_m0, r0) = gw.execute("SELECT month, retention_rate FROM retention_monthly_v1 ORDER BY month DESC LIMIT 2").rows
    assert d["retention"]["month"] == m1 and d["retention"]["rate"] == r1 and d["retention"]["previous_rate"] == r0
    assert d["recovered"]["month"] == "2026-09"          # the last full month before TODAY (2026-10-26)
    for key, month in (("paise", "2026-09"), ("previous_paise", "2026-08")):
        want = gw.execute("SELECT COALESCE(SUM(revenue_paise), 0) FROM recovered_revenue_v1 WHERE month = ?", [month]).rows[0][0]
        assert d["recovered"][key] == want


def test_recovered_revenue_never_includes_another_clinic(env):
    c, db, orgs = env
    from retainiq.policy_gateway import PolicyGateway
    mine = PolicyGateway(db, orgs["smilecraft"], as_of=TODAY.isoformat())
    ids = [r[0] for r in mine.execute("SELECT visit_id FROM recovered_revenue_v1").rows]
    assert ids
    others = [o for slug, o in orgs.items() if slug != "smilecraft"]
    assert others
    for other in others:
        theirs = {r[0] for r in PolicyGateway(db, other, as_of=TODAY.isoformat()).execute("SELECT visit_id FROM recovered_revenue_v1").rows}
        assert not theirs & set(ids)


def test_feedback_summary_and_stream(env):
    c, db, orgs = env
    d = c.get("/api/dashboard", headers=H).json()["feedback"]
    since = (date(TODAY.year, TODAY.month, TODAY.day).toordinal() - 90)
    since = date.fromordinal(since).isoformat()
    rows = pg.query(db, "SELECT id, rating, nps_score, left(received_at, 10) FROM reviews WHERE organization_id = ? AND status IN ('received', 'published') "
                        "AND received_at IS NOT NULL AND left(received_at, 10) <= ? ORDER BY received_at DESC", orgs["smilecraft"], TODAY.isoformat())
    recent = [r for r in rows if r[3] > since]
    scored = [r[2] for r in recent if r[2] is not None]
    assert d["responses"] == len(recent) and d["nps_responses"] == len(scored)
    assert d["average_rating"] == round(sum(r[1] for r in recent) / len(recent), 2)
    assert d["nps"] == round(100 * (sum(n >= 9 for n in scored) - sum(n <= 6 for n in scored)) / len(scored))
    assert len(d["recent"]) == min(5, len(rows)) and all(1 <= f["rating"] <= 5 for f in d["recent"])
    assert [f["date"] for f in d["recent"]] == sorted((f["date"] for f in d["recent"]), reverse=True)


def test_feedback_stream_only_shows_this_clinics_patients(env):
    c, db, orgs = env
    mine = {r[0] for r in pg.query(db, "SELECT id FROM patients WHERE organization_id = ?", orgs["smilecraft"])}
    assert all(f["patient_id"] in mine for f in c.get("/api/dashboard", headers=H).json()["feedback"]["recent"])


def test_todays_appointments_and_schedule_come_from_the_views(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    d = c.get("/api/dashboard", headers=H).json()
    assert d["schedule"] == {"providers": [], "fill_rate": None, "first_hour": None, "last_hour": None}      # no providers yet: nothing invented
    # a provider working today (2026-10-26 is a Monday) and one booking
    pid = str(uuid.uuid4())
    with pg.connect(db) as conn:
        conn.execute("INSERT INTO providers (id, organization_id, display_name) VALUES (?, ?, 'Dr Test')", (pid, org))
        conn.execute("INSERT INTO provider_hours VALUES (?, ?, 0, '09:00', '12:00')", (org, pid))
        ep = conn.execute("SELECT id FROM treatment_episodes WHERE organization_id = ? LIMIT 1", (org,)).fetchone()[0]
        conn.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, provider_id, duration_minutes) "
                     "VALUES (?, ?, ?, '2026-10-26T04:30:00Z', 'scheduled', ?, 60)", (str(uuid.uuid4()), org, ep, pid))      # 10:00 IST
    d = c.get("/api/dashboard", headers=H).json()
    assert d["schedule"]["providers"][0]["slots"] == [{"hour": 9, "status": "open"}, {"hour": 10, "status": "booked"}, {"hour": 11, "status": "open"}]
    assert d["schedule"]["fill_rate"] == round(60 / 180, 4) and (d["schedule"]["first_hour"], d["schedule"]["last_hour"]) == (9, 11)
    assert d["today_appointments"]["scheduled"] >= 1 and d["today_appointments"]["total"] >= d["today_appointments"]["scheduled"]


def test_other_clinics_providers_never_reach_this_dashboard(env):
    c, db, orgs = env
    other = next(o for s, o in orgs.items() if s != "smilecraft")
    with pg.connect(db) as conn:
        conn.execute("INSERT INTO providers (id, organization_id, display_name) VALUES (?, ?, 'Dr Elsewhere')", (str(uuid.uuid4()), other))
    assert c.get("/api/dashboard", headers=H).json()["schedule"]["providers"] == []


def test_dashboard_series_for_the_sparklines_come_from_the_views(env):
    c, db, orgs = env
    from retainiq.policy_gateway import PolicyGateway
    d = c.get("/api/dashboard", headers=H).json()
    gw = PolicyGateway(db, orgs["smilecraft"], as_of=TODAY.isoformat())
    want = [(m, r) for m, r in gw.execute("SELECT month, retention_rate FROM retention_monthly_v1 ORDER BY month").rows]
    assert [(r["month"], r["rate"]) for r in d["retention_series"]] == want and len(want) == 12
    assert d["retention_series"][-1]["rate"] == d["retention"]["rate"]
    series = d["recovered"]["series"]
    assert len(series) == 6 and series[-1]["month"] == d["recovered"]["month"] and series[-1]["paise"] == d["recovered"]["paise"]
    for point in series:
        want_p = gw.execute("SELECT COALESCE(SUM(revenue_paise), 0) FROM recovered_revenue_v1 WHERE month = ?", [point["month"]]).rows[0][0]
        assert point["paise"] == want_p
    assert set(d["waiting"]) == {"count", "by_channel", "oldest"} and d["waiting"]["count"] == d["waiting_replies"]
