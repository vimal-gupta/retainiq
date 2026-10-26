"""Clinic dashboard read model. Human-facing, no LLM.

Retention numbers (lapse risk, value tier, no-show rate, monthly visits/revenue) come from the SAME approved
views the agent queries, through the tenant-scoped PolicyGateway, so the dashboard and the agent cannot disagree.
Operational lists that need tables the views do not expose (reminders, scheduled visits) use read-only,
tenant-filtered SQL, like the patient profile.

Retention metrics are measured as of `as_of`, which is the clinic's `today` unless the deployment pins a snapshot date (demo data);
operational lists (upcoming, overdue) always use `today`. Both are labelled in the payload.
"""
from datetime import date, datetime, timedelta, timezone

from shared.retainiq_data import db as pg
from shared.retainiq_data.views import LAPSE_HIGH_DAYS, LAPSE_MEDIUM_DAYS
from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.transactions.reminders import FOLLOWUP_WINDOW_DAYS, blocked_reason
from sidequest_agent.web.profile import _local

MONTHS = 12
LIST_LIMIT = 8
FOLLOWUP_LIST_LIMIT = 12
AWAITING_LIST_LIMIT = 12
RISKS = ("low", "medium", "high")
TIERS = ("high", "medium", "low")


def _month_start(d: date) -> date:
    return d.replace(day=1)


def _months_back(first_of_month: date, n: int) -> date:
    y, m = first_of_month.year, first_of_month.month - n
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1)


def _q(gw: PolicyGateway, sql: str, params: list | None = None) -> list[tuple]:
    res = gw.execute(sql, params or [])
    if not res.ok:  # fail loudly: a dashboard that silently shows zeros is worse than an error
        raise RuntimeError(f"dashboard query refused: {res.refusal}")
    return res.rows


def load_dashboard(dsn: str, tenant_id: str, today: date, as_of: str | None = None) -> dict:
    as_of_s = as_of or today.isoformat()
    gw = PolicyGateway(dsn, tenant_id, row_cap=200, as_of=as_of_s)
    as_of = date.fromisoformat(as_of_s)

    # ---- retention KPIs (snapshot) -----------------------------------------
    total, in_treatment, high_lapse_open, hv_at_risk = _q(
        gw, "SELECT COUNT(*), COALESCE(SUM(has_open_episode), 0), "
            "COALESCE(SUM(CASE WHEN lapse_risk_v1 = 'high' AND has_open_episode = 1 THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN lapse_risk_v1 = 'high' AND value_tier_v1 = 'high' AND has_open_episode = 1 THEN 1 ELSE 0 END), 0) "
            "FROM patient_health_v1")[0]

    completed_90, no_show_90 = _q(
        gw, "SELECT COALESCE(SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN status = 'no_show' THEN 1 ELSE 0 END), 0) FROM visits_v1 "
            "WHERE visit_date > ? AND visit_date <= ?", [(as_of - timedelta(days=90)).isoformat(), as_of_s])[0]

    # ---- charts -------------------------------------------------------------
    lapse = {t: dict.fromkeys(RISKS, 0) for t in TIERS}
    for tier, risk, n in _q(gw, "SELECT value_tier_v1, lapse_risk_v1, COUNT(*) FROM patient_health_v1 "
                                "GROUP BY value_tier_v1, lapse_risk_v1"):
        lapse[tier][risk] = n

    end = _month_start(as_of)                  # last FULL month ends before the as-of month
    start = _months_back(end, MONTHS)
    by_month = {m: (c, rev, ns) for m, c, rev, ns in _q(
        gw, "SELECT LEFT(visit_date, 7), SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END), "
            "COALESCE(SUM(CASE WHEN status = 'completed' THEN revenue_paise ELSE 0 END), 0), "
            "SUM(CASE WHEN status = 'no_show' THEN 1 ELSE 0 END) FROM visits_v1 "
            "WHERE visit_date >= ? AND visit_date < ? GROUP BY LEFT(visit_date, 7)",
        [start.isoformat(), end.isoformat()])}
    monthly = []
    for i in range(MONTHS):
        m = _months_back(end, MONTHS - i).strftime("%Y-%m")
        c, rev, ns = by_month.get(m, (0, 0, 0))
        monthly.append({"month": m, "completed": c, "revenue_paise": rev, "no_show": ns})

    attention = [{"patient_id": r[0], "name": r[1], "days_since_last_visit": r[2], "lifetime_revenue_paise": r[3],
                  "last_visit_date": r[4]} for r in _q(
        gw, "SELECT patient_id, name, days_since_last_visit, lifetime_revenue_paise, last_visit_date FROM patient_health_v1 "
            "WHERE lapse_risk_v1 = 'high' AND value_tier_v1 = 'high' AND has_open_episode = 1 "
            "ORDER BY lifetime_revenue_paise DESC LIMIT ?", [LIST_LIMIT])]

    # ---- operational lists (real today) -------------------------------------
    with pg.read(dsn) as conn:      # one consistent, read-only snapshot
        horizon = today + timedelta(days=7)
        upcoming, upcoming_7d = [], 0
        for vid, vdate, pid, pname, treat, title in conn.execute(
                "SELECT v.id, v.visit_date, p.id, p.name, COALESCE(t.name, e.treatment_type), COALESCE(t.name, e.title) FROM visits v "
                "JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                "LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
                "WHERE v.organization_id = ? AND v.status = 'scheduled' AND left(v.visit_date, 10) >= rq_date_add(?, -1) "
                "ORDER BY v.visit_date LIMIT 300", (tenant_id, today.isoformat())):
            d, t = _local(vdate)
            if d < today.isoformat():
                continue
            if d > horizon.isoformat():
                break  # ordered by date: nothing later is in the window
            upcoming_7d += 1
            if len(upcoming) < LIST_LIMIT:
                upcoming.append({"visit_id": vid, "patient_id": pid, "name": pname, "date": d, "time": t,
                                 "treatment": treat or title})

        # Appointments whose date has passed but that nobody has closed out (completed / no-show / cancelled).
        awaiting = []
        for vid, vdate, pid, pname, treat, title in conn.execute(
                "SELECT v.id, v.visit_date, p.id, p.name, COALESCE(t.name, e.treatment_type), COALESCE(t.name, e.title) FROM visits v "
                "JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                "LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
                "WHERE v.organization_id = ? AND v.status = 'scheduled' AND left(v.visit_date, 10) <= rq_date_add(?, 1) "
                "ORDER BY v.visit_date DESC LIMIT 1000", (tenant_id, today.isoformat())):
            d, t = _local(vdate)
            if d < today.isoformat():
                awaiting.append({"visit_id": vid, "patient_id": pid, "name": pname, "date": d, "time": t,
                                 "treatment": treat or title, "days_ago": (today - date.fromisoformat(d)).days})

        overdue_rows = [(rid, pid, name, title, _local(due)[0]) for rid, pid, name, title, due in conn.execute(
            "SELECT r.id, p.id, p.name, r.title, r.due_at FROM reminders r "
            "JOIN patients p ON p.organization_id = r.organization_id AND p.id = r.patient_id "
            "WHERE r.organization_id = ? AND r.status = 'pending' AND left(r.due_at, 10) < rq_date_add(?, 1) "
            "ORDER BY r.due_at", (tenant_id, today.isoformat()))]
        overdue_rows = [r for r in overdue_rows if r[4] < today.isoformat()]

        # Follow-ups due in the next N days (today included), with whether a reminder can go out and when one last did.
        last_sent = dict(conn.execute("SELECT reminder_id, MAX(created_at) FROM agent_reminder_sends WHERE organization_id = ? "
                                      "GROUP BY reminder_id", (tenant_id,)).fetchall())
        window_end = (today + timedelta(days=FOLLOWUP_WINDOW_DAYS)).isoformat()
        followups = []
        for rid, pid, name, title, body, due, consent, channel, phone, email in conn.execute(
                "SELECT r.id, p.id, p.name, r.title, r.body, r.due_at, p.communication_consent_status, p.preferred_channel, "
                "p.phone, p.email FROM reminders r "
                "JOIN patients p ON p.organization_id = r.organization_id AND p.id = r.patient_id "
                "WHERE r.organization_id = ? AND r.status = 'pending' AND r.reminder_type = 'follow_up' "
                "AND left(r.due_at, 10) BETWEEN rq_date_add(?, -1) AND rq_date_add(?, 1) ORDER BY r.due_at",
                (tenant_id, today.isoformat(), window_end)):
            d = _local(due)[0]
            if not (today.isoformat() <= d <= window_end):
                continue
            why = blocked_reason(consent, channel, phone, email)  # contact details are not put in the payload
            followups.append({"reminder_id": rid, "patient_id": pid, "name": name, "title": title, "reason": body, "due_date": d,
                              "days_until": (date.fromisoformat(d) - today).days, "channel": channel, "consent_status": consent,
                              "can_send": why is None, "blocked_reason": why,
                              "last_sent": _local(datetime.fromtimestamp(last_sent[rid], timezone.utc).isoformat())[0] if rid in last_sent else None})

    decided = completed_90 + no_show_90
    return {
        "as_of": as_of_s, "today": today.isoformat(),
        "definitions": {"lapse_high_days": LAPSE_HIGH_DAYS, "lapse_medium_days": LAPSE_MEDIUM_DAYS},
        "kpis": {
            "patients": total, "in_treatment": in_treatment, "high_lapse_open": high_lapse_open,
            "high_value_at_risk": hv_at_risk, "upcoming_7d": upcoming_7d, "overdue_followups": len(overdue_rows),
            "no_show_rate_90d": round(no_show_90 / decided, 4) if decided else None, "visits_90d": decided,
        },
        "lapse_by_value": [{"tier": t, **lapse[t]} for t in TIERS],
        "monthly": monthly,
        "awaiting_outcome": {"total": len(awaiting), "items": awaiting[:AWAITING_LIST_LIMIT]},
        "followups": {"window_days": FOLLOWUP_WINDOW_DAYS, "total": len(followups), "items": followups[:FOLLOWUP_LIST_LIMIT]},
        "attention": attention,
        "upcoming": upcoming,
        "overdue": [{"reminder_id": r[0], "patient_id": r[1], "name": r[2], "title": r[3], "due_date": r[4]}
                    for r in overdue_rows[:LIST_LIMIT]],
    }
