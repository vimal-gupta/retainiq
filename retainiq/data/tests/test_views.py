"""Independent recomputation of the canonical metrics (plain Python, not the view SQL)."""
from datetime import date

import pytest

from retainiq.data import db as pg
from retainiq.data.views import AS_OF, LAPSE_HIGH_DAYS, LAPSE_MEDIUM_DAYS, VALUE_HIGH_PAISE, VALUE_MEDIUM_PAISE, VIEWS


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


def _completed(conn, oid):
    return conn.execute(
        "SELECT e.patient_id, left(v.visit_date, 10), v.id, v.visit_date, v.revenue_amount_paise FROM visits v JOIN treatment_episodes e "
        "ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
        "WHERE v.organization_id = ? AND v.status = 'completed' AND left(v.visit_date, 10) <= ?", (oid, AS_OF)).fetchall()


def _shift(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, 1)


def test_retention_matches_independent_computation(conn, oid):
    seen = {}
    for pid, d, *_ in _completed(conn, oid):
        seen.setdefault(pid, set()).add(date.fromisoformat(d))
    first_of_asof = date.fromisoformat(AS_OF).replace(day=1)
    rows = {r[0]: r for r in conn.execute("SELECT month, base_patients, retained_patients, retention_rate FROM retention_monthly_v1").fetchall()}
    assert len(rows) == 12
    for n in range(1, 13):
        end = _shift(first_of_asof, -n + 1)             # first day after the month
        ms = _shift(first_of_asof, -n)
        base = {p for p, ds in seen.items() if any(_shift(end, -24) <= d < _shift(end, -12) for d in ds)}
        kept = {p for p in base if any(_shift(end, -12) <= d < end for d in seen[p])}
        month, b, k, rate = rows[ms.strftime("%Y-%m")]
        assert (b, k) == (len(base), len(kept)), month
        assert rate == (len(kept) / len(base) if base else None), month
    assert any(r[3] is not None and 0 < r[3] < 1 for r in rows.values()), "the seeded data should give a real, non-trivial rate"


def test_retention_ignores_visits_after_the_as_of_date(conn):
    before = conn.execute("SELECT month, base_patients, retained_patients FROM retention_monthly_v1 ORDER BY month").fetchall()
    conn.execute("SELECT set_config('rq.as_of', '2024-06-15', false)")
    try:
        pinned = conn.execute("SELECT month FROM retention_monthly_v1 ORDER BY month").fetchall()
    finally:
        conn.execute("SELECT set_config('rq.as_of', ?, false)", (AS_OF,))
    assert pinned[-1][0] == "2024-05" and pinned != [(r[0],) for r in before]       # months follow the as-of date, not today


def test_recovered_revenue_is_last_touch_within_14_days_and_counts_a_visit_once(conn, oid):
    got = {r[0]: r for r in conn.execute("SELECT visit_id, message_id, revenue_paise, days_to_visit FROM recovered_revenue_v1").fetchall()}
    assert got, "the seeded data should have recall-attributed revenue"
    expected = {}
    for pid, _d, vid, vdate, rev in _completed(conn, oid):
        if not rev:
            continue
        msgs = conn.execute(
            "SELECT m.id, m.sent_at FROM messages m JOIN conversations c ON c.organization_id = m.organization_id AND c.id = m.conversation_id "
            "JOIN campaigns k ON k.organization_id = m.organization_id AND k.id = m.campaign_id "
            "WHERE m.organization_id = ? AND c.patient_id = ? AND m.direction = 'outbound' AND m.delivery_status IN ('sent', 'delivered', 'read') "
            "AND k.goal IN ('win_back', 'follow_up', 'reactivation') AND m.sent_at < ? "
            "AND m.sent_at::timestamptz >= ?::timestamptz - interval '14 days' ORDER BY m.sent_at DESC", (oid, pid, vdate, vdate)).fetchall()
        if msgs:
            expected[vid] = (msgs[0][0], rev)
    assert {v: (r[1], r[2]) for v, r in got.items()} == expected
    assert all(0 <= r[3] <= 14 for r in got.values())


def test_announcements_and_failed_sends_are_not_recovered_revenue(conn):
    n = conn.execute(
        "SELECT COUNT(*) FROM recovered_revenue_v1 r JOIN messages m ON m.id = r.message_id JOIN campaigns k ON k.id = m.campaign_id "
        "WHERE k.goal IN ('announcement', 'review_request') OR m.delivery_status NOT IN ('sent', 'delivered', 'read')").fetchone()[0]
    assert n == 0


def test_feedback_nps_matches_independent_computation(conn, oid):
    raw = conn.execute("SELECT id, nps_score, rating FROM reviews WHERE organization_id = ? AND status IN ('received', 'published') "
                       "AND received_at IS NOT NULL AND left(received_at, 10) <= ?", (oid, AS_OF)).fetchall()
    assert raw and any(n is not None for _, n, _ in raw)
    scored = [n for _, n, _ in raw if n is not None]
    want = round(100 * (sum(n >= 9 for n in scored) - sum(n <= 6 for n in scored)) / len(scored), 4)
    got = conn.execute("""
        SELECT 100.0 * (COUNT(*) FILTER (WHERE nps_category = 'promoter') - COUNT(*) FILTER (WHERE nps_category = 'detractor'))
               / COUNT(*) FROM (SELECT DISTINCT ON (review_id) review_id, nps_category FROM feedback_v1) x
        WHERE nps_category IS NOT NULL""").fetchone()[0]
    assert round(float(got), 4) == want
    assert conn.execute("SELECT COUNT(DISTINCT review_id) FROM feedback_v1").fetchone()[0] == len(raw)


def test_feedback_has_one_row_per_tag_and_never_pending_reviews(conn, oid):
    rows = conn.execute("SELECT review_id, tag FROM feedback_v1 WHERE tag IS NOT NULL").fetchall()
    tags = conn.execute("SELECT t.review_id, t.tag FROM review_tags t JOIN reviews r ON r.id = t.review_id AND r.organization_id = t.organization_id "
                        "WHERE t.organization_id = ? AND r.status IN ('received', 'published') AND r.received_at IS NOT NULL", (oid,)).fetchall()
    assert sorted(rows) == sorted(tags) and rows
    assert conn.execute("SELECT COUNT(*) FROM feedback_v1 f JOIN reviews r ON r.id = f.review_id WHERE r.status IN ('requested', 'skipped', 'pending')").fetchone()[0] == 0
