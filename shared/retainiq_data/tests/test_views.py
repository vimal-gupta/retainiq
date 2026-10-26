"""Independent recomputation of the canonical metrics (plain Python, not the view SQL)."""
from datetime import date

import pytest

from shared.retainiq_data import db as pg
from shared.retainiq_data.views import AS_OF, LAPSE_HIGH_DAYS, LAPSE_MEDIUM_DAYS, VALUE_HIGH_PAISE, VALUE_MEDIUM_PAISE, VIEWS


@pytest.fixture(scope="module")
def conn(dsn):
    c = pg.connect(dsn)
    oid = c.execute("SELECT id FROM organizations WHERE slug = 'smilecraft'").fetchone()[0]
    c.execute("SELECT set_config('rq.tenant', ?, false), set_config('rq.as_of', ?, false)", (oid, AS_OF))
    c.oid = oid
    yield c
    c.execute("RESET rq.tenant")
    c.execute("RESET rq.as_of")
    c.close()


@pytest.fixture(scope="module")
def oid(conn):
    return conn.oid


def test_view_columns_match_catalog(conn):
    for name, spec in VIEWS.items():
        cur = conn.execute(f"SELECT * FROM {name} LIMIT 0")
        assert [d.name for d in cur.description] == list(spec["columns"]), name


def test_lapse_and_value_match_independent_computation(conn, oid):
    as_of = date.fromisoformat(AS_OF)
    checked = 0
    for pid, created, in conn.execute("SELECT id, created_at FROM patients WHERE organization_id = ?", (oid,)).fetchall():
        visits = conn.execute(
            "SELECT left(v.visit_date, 10), v.revenue_amount_paise FROM visits v JOIN treatment_episodes e "
            "ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
            "WHERE e.patient_id = ? AND v.status = 'completed' AND left(v.visit_date, 10) <= ?", (pid, AS_OF)).fetchall()
        last = max((date.fromisoformat(d) for d, _ in visits), default=date.fromisoformat(created[:10]))
        days = (as_of - last).days
        revenue = sum(r or 0 for _, r in visits)
        lapse = "high" if days > LAPSE_HIGH_DAYS else "medium" if days > LAPSE_MEDIUM_DAYS else "low"
        value = "high" if revenue >= VALUE_HIGH_PAISE else "medium" if revenue >= VALUE_MEDIUM_PAISE else "low"
        got = conn.execute("SELECT days_since_last_visit, lapse_risk_v1, value_tier_v1, lifetime_revenue_paise "
                           "FROM patient_health_v1 WHERE patient_id = ?", (pid,)).fetchone()
        assert got == (days, lapse, value, revenue), pid
        checked += 1
    assert checked > 10


def test_seeded_consent_violations_are_visible_in_outcomes(conn):
    bad = conn.execute("SELECT COUNT(*) FROM message_outcomes_v1 WHERE consented_at_send = 0").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM message_outcomes_v1").fetchone()[0]
    assert 0 < bad < 0.1 * total


def test_outcome_window_is_14_days(conn):
    rows = conn.execute("""
        SELECT o.message_id, o.reengaged_14d, m.sent_at, o.patient_id FROM message_outcomes_v1 o
        JOIN messages m ON m.id = o.message_id LIMIT 200""").fetchall()
    for mid, flag, sent, pid in rows:
        n = conn.execute(
            "SELECT COUNT(*) FROM visits v JOIN treatment_episodes e ON e.id = v.treatment_episode_id "
            "WHERE e.patient_id = ? AND v.status = 'completed' AND v.visit_date > ? "
            "AND v.visit_date::timestamptz <= ?::timestamptz + interval '14 days'", (pid, sent, sent)).fetchone()[0]
        assert flag == (1 if n else 0)
