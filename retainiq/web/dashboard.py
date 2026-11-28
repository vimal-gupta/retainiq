"""Clinic dashboard read model. Human-facing, no LLM.

Retention numbers (lapse risk, value tier, no-show rate, monthly visits/revenue) come from the SAME approved
views the agent queries, through the tenant-scoped PolicyGateway, so the dashboard and the agent cannot disagree.
Operational lists that need tables the views do not expose (reminders, scheduled visits) use read-only,
tenant-filtered SQL, like the patient profile.

Retention metrics are measured as of `as_of`, which is the clinic's `today` unless the deployment pins a snapshot date (demo data);
operational lists (upcoming, overdue) always use `today`. Both are labelled in the payload.
"""
from datetime import date, datetime, timedelta, timezone

from retainiq.data import db as pg
from retainiq.data.views import LAPSE_HIGH_DAYS, LAPSE_MEDIUM_DAYS
from retainiq.policy_gateway import PolicyGateway
from retainiq.transactions.reminders import FOLLOWUP_WINDOW_DAYS, blocked_reason
from retainiq.web.profile import _local

MONTHS = 12
LIST_LIMIT = 8
FOLLOWUP_LIST_LIMIT = 12
FEEDBACK_WINDOW_DAYS = 90
FEEDBACK_LIST_LIMIT = 5
FEEDBACK_TEXT_CHARS = 200
RECOVERED_MONTHS = 6
AWAITING_LIST_LIMIT = 12
# Money and performance: only roles with dashboard.business receive these (the service removes them for everyone else).
BUSINESS_DASHBOARD_KEYS = ("definitions", "retention", "retention_series", "recovered", "feedback", "lead_funnel", "monthly", "lapse_by_value", "attention")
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

    # Today's operations use the real today (not a pinned demo snapshot), from the same schedule views the agent can read.
    gw_today = PolicyGateway(dsn, tenant_id, row_cap=200, as_of=today.isoformat())
    t_total, t_sched, t_done, t_cancel, t_noshow = _q(gw_today, "SELECT total, scheduled, completed, cancelled, no_show FROM appointments_today_v1")[0]
    slot_rows = _q(gw_today, "SELECT provider_id, provider_name, slot_hour, slot_status FROM provider_schedule_v1 ORDER BY provider_name, slot_hour")
    util = {r[0]: r for r in _q(gw_today, "SELECT provider_id, available_minutes, booked_minutes, fill_rate FROM provider_utilization_v1")}
    providers: dict[str, dict] = {}
    for pid, pname, hour, status in slot_rows:
        pr = providers.setdefault(pid, {"provider_id": pid, "name": pname, "slots": [], "available_minutes": util[pid][1],
                                        "booked_minutes": util[pid][2], "fill_rate": util[pid][3]})
        pr["slots"].append({"hour": hour, "status": status})
    all_avail = sum(p["available_minutes"] for p in providers.values())
    schedule = {"providers": list(providers.values()), "fill_rate": round(sum(p["booked_minutes"] for p in providers.values()) / all_avail, 4) if all_avail else None,
                "first_hour": min((sl["hour"] for p in providers.values() for sl in p["slots"]), default=None),
                "last_hour": max((sl["hour"] for p in providers.values() for sl in p["slots"]), default=None)}

    # Headline trends: the last full month against the one before it, from the canonical views (never recomputed here).
    ret_series = [{"month": m, "rate": rate} for m, rate in _q(gw, "SELECT month, retention_rate FROM retention_monthly_v1 ORDER BY month")]
    ret = [{"month": m, "base_patients": b, "rate": rate} for m, b, rate in _q(
        gw, "SELECT month, base_patients, retention_rate FROM retention_monthly_v1 ORDER BY month DESC LIMIT 2")]
    last_full, prev_full = (_months_back(end, 1).strftime("%Y-%m"), _months_back(end, 2).strftime("%Y-%m"))
    rec_months = [_months_back(end, k).strftime("%Y-%m") for k in range(RECOVERED_MONTHS, 0, -1)]
    rec = {m: (paise, n) for m, paise, n in _q(
        gw, "SELECT month, COALESCE(SUM(revenue_paise), 0), COUNT(*) FROM recovered_revenue_v1 WHERE month >= ? AND month <= ? GROUP BY month",
        [rec_months[0], last_full])}

    # Patient feedback over the last 90 days. CSAT = mean star rating; NPS = %promoters - %detractors. Both come from feedback_v1, once per review.
    since = (as_of - timedelta(days=FEEDBACK_WINDOW_DAYS)).isoformat()
    responses, avg_rating, nps_n, promoters, detractors = _q(
        gw, "SELECT COUNT(*), AVG(rating), COUNT(nps_category), "
            "COALESCE(SUM(CASE WHEN nps_category = 'promoter' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN nps_category = 'detractor' THEN 1 ELSE 0 END), 0) "
            "FROM (SELECT DISTINCT review_id, rating, nps_category FROM feedback_v1 WHERE received_date > ?) f", [since])[0]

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

        recent_feedback = [{"patient_id": pid, "name": name, "rating": rating, "nps_score": nps, "date": rdate, "source": src,
                            "text": (text or "")[:FEEDBACK_TEXT_CHARS], "tags": sorted(tags or [])}
                           for pid, name, rating, nps, rdate, src, text, tags in conn.execute(
            "SELECT p.id, p.name, r.rating, r.nps_score, left(r.received_at, 10), r.source, r.feedback_text, "
            "(SELECT array_agg(t.tag) FROM review_tags t WHERE t.organization_id = r.organization_id AND t.review_id = r.id) "
            "FROM reviews r JOIN patients p ON p.organization_id = r.organization_id AND p.id = r.patient_id "
            "WHERE r.organization_id = ? AND r.status IN ('received', 'published') AND r.received_at IS NOT NULL "
            "AND left(r.received_at, 10) <= ? ORDER BY r.received_at DESC LIMIT ?", (tenant_id, as_of_s, FEEDBACK_LIST_LIMIT))]

    decided = completed_90 + no_show_90

    # Enquiries to patients, by where they came from (lead_funnel_v1): converted = became a patient, seen = came at least once, returned = came again.
    by_source = [{"source": src, "leads": n, "converted": conv, "seen": seen, "returned": back} for src, n, conv, seen, back in _q(
        gw, "SELECT source, COUNT(*), COALESCE(SUM(CASE WHEN status = 'converted' THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(CASE WHEN completed_visits >= 1 THEN 1 ELSE 0 END), 0), COALESCE(SUM(CASE WHEN completed_visits >= 2 THEN 1 ELSE 0 END), 0) "
            "FROM lead_funnel_v1 GROUP BY source ORDER BY COUNT(*) DESC, source")]
    lead_funnel = {"leads": sum(r["leads"] for r in by_source), "converted": sum(r["converted"] for r in by_source),
                   "seen": sum(r["seen"] for r in by_source), "returned": sum(r["returned"] for r in by_source), "by_source": by_source}
    return {
        "as_of": as_of_s, "today": today.isoformat(),
        "definitions": {"lapse_high_days": LAPSE_HIGH_DAYS, "lapse_medium_days": LAPSE_MEDIUM_DAYS},
        "kpis": {
            "patients": total, "in_treatment": in_treatment, "high_lapse_open": high_lapse_open,
            "high_value_at_risk": hv_at_risk, "upcoming_7d": upcoming_7d, "overdue_followups": len(overdue_rows),
            "no_show_rate_90d": round(no_show_90 / decided, 4) if decided else None, "visits_90d": decided,
        },
        "retention": {"month": ret[0]["month"] if ret else None, "rate": ret[0]["rate"] if ret else None,
                      "previous_rate": ret[1]["rate"] if len(ret) > 1 else None, "base_patients": ret[0]["base_patients"] if ret else 0},
        "retention_series": ret_series,
        "lead_funnel": lead_funnel,
        "recovered": {"month": last_full, "paise": rec.get(last_full, (0, 0))[0], "visits": rec.get(last_full, (0, 0))[1],
                      "previous_paise": rec.get(prev_full, (0, 0))[0], "series": [{"month": m, "paise": rec.get(m, (0, 0))[0]} for m in rec_months]},
        "feedback": {"window_days": FEEDBACK_WINDOW_DAYS, "responses": responses,
                     "average_rating": round(float(avg_rating), 2) if avg_rating is not None else None,
                     "nps": round(100 * (promoters - detractors) / nps_n) if nps_n else None, "nps_responses": nps_n,
                     "recent": recent_feedback},
        "today_appointments": {"total": t_total, "scheduled": t_sched, "completed": t_done, "cancelled": t_cancel, "no_show": t_noshow},
        "schedule": schedule,
        "lapse_by_value": [{"tier": t, **lapse[t]} for t in TIERS],
        "monthly": monthly,
        "awaiting_outcome": {"total": len(awaiting), "items": awaiting[:AWAITING_LIST_LIMIT]},
        "followups": {"window_days": FOLLOWUP_WINDOW_DAYS, "total": len(followups), "items": followups[:FOLLOWUP_LIST_LIMIT]},
        "attention": attention,
        "upcoming": upcoming,
        "overdue": [{"reminder_id": r[0], "patient_id": r[1], "name": r[2], "title": r[3], "due_date": r[4]}
                    for r in overdue_rows[:LIST_LIMIT]],
    }
