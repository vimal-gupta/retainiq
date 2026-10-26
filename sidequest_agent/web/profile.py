"""Patient profile read model: for HUMANS only, never for the LLM.

It shows contact details (which the agent's approved views deliberately omit), so it is a separate,
tenant-scoped, read-only path with no model in the loop. Canonical risk/value numbers come from the
same `patient_health_v1` view the agent uses, so the page and the agent can never disagree.
"""
from datetime import date

from shared.retainiq_data import db as pg
from sidequest_agent.drafting.normalize import to_local
from sidequest_agent.policy_gateway import PolicyGateway

MAX_VISITS, MAX_EPISODES, MAX_REMINDERS, MAX_CONSENT = 50, 20, 20, 10


_local = to_local


def _q(conn, sql: str, params=()):
    """Run a query and get rows as dicts (columns by name)."""
    cur = conn.cursor(row_factory=pg.dict_row)
    cur.execute(sql, params)
    return cur


def _age(dob: str | None, today: date) -> int | None:
    try:
        d = date.fromisoformat(dob) if dob else None
    except ValueError:
        return None
    return None if d is None else today.year - d.year - ((today.month, today.day) < (d.month, d.day))


def load_profile(dsn: str, tenant_id: str, patient_id: str, today: date, as_of: str | None = None) -> dict | None:
    with pg.read(dsn) as conn:      # one consistent, read-only snapshot
        # Every query is filtered by organization_id: a foreign patient_id is simply "not found".
        p = _q(conn, 
            "SELECT id, name, phone, email, date_of_birth, preferred_channel, communication_consent_status AS consent_status, "
            "communication_consent_at AS consent_at, communication_consent_source AS consent_source, notes, created_at "
            "FROM patients WHERE organization_id = ? AND id = ?", (tenant_id, patient_id)).fetchone()
        if p is None:
            return None

        visits_up, visits_past = [], []
        for v in _q(conn, 
                "SELECT v.id, v.visit_date, v.status, v.revenue_amount_paise AS revenue_paise, COALESCE(t.name, e.title) AS title, "
                "COALESCE(t.name, e.treatment_type) AS treatment_type "
                "FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                "LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                "WHERE v.organization_id = ? AND e.patient_id = ? ORDER BY v.visit_date DESC LIMIT ?",
                (tenant_id, patient_id, MAX_VISITS)):
            d, t = _local(v["visit_date"])
            row = {"visit_id": v["id"], "date": d, "time": t, "status": v["status"], "revenue_paise": v["revenue_paise"],
                   "title": v["title"], "treatment": v["treatment_type"]}
            if v["status"] == "scheduled" and d >= today.isoformat():
                visits_up.append(row)
            else:
                row["stale"] = v["status"] == "scheduled"  # scheduled in the past, never marked completed/no-show
                visits_past.append(row)
        visits_up.reverse()  # soonest first

        reminders = []
        for r in _q(conn, 
                "SELECT id, reminder_type, title, body, due_at, status FROM reminders WHERE organization_id = ? AND patient_id = ? "
                "ORDER BY (status = 'pending') DESC, due_at ASC LIMIT ?", (tenant_id, patient_id, MAX_REMINDERS)):
            d, t = _local(r["due_at"])
            reminders.append({"reminder_id": r["id"], "type": r["reminder_type"], "title": r["title"], "body": r["body"],
                              "due_date": d, "status": r["status"],
                              "overdue": r["status"] == "pending" and d < today.isoformat()})

        episodes = [{"episode_id": e["id"], "title": e["title"], "treatment": e["treatment_type"], "treatment_id": e["treatment_id"],
                     "status": e["status"],
                     "source": e["source"], "started": (e["started_at"] or "")[:10], "closed": (e["closed_at"] or "")[:10] or None,
                     "next_follow_up": _local(e["next_follow_up_at"])[0]}
                    for e in _q(conn, 
                        "SELECT e.id, COALESCE(t.name, e.title) AS title, COALESCE(t.name, e.treatment_type) AS treatment_type, "
                        "e.clinic_treatment_id AS treatment_id, e.status, e.source, e.started_at, e.closed_at, e.next_follow_up_at "
                        "FROM treatment_episodes e LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                        "WHERE e.organization_id = ? AND e.patient_id = ? ORDER BY e.started_at DESC LIMIT ?",
                        (tenant_id, patient_id, MAX_EPISODES))]

        consent_history = [{"channel": c["channel"], "status": c["status"], "source": c["source"], "date": _local(c["recorded_at"])[0]}
                           for c in _q(conn, 
                               "SELECT channel, status, source, recorded_at FROM consent_events WHERE organization_id = ? "
                               "AND patient_id = ? ORDER BY recorded_at DESC, seq DESC LIMIT ?", (tenant_id, patient_id, MAX_CONSENT))]

    health = None
    res = PolicyGateway(dsn, tenant_id, as_of=as_of or today.isoformat()).execute(
        "SELECT last_visit_date, completed_visits_90d, lifetime_revenue_paise, days_since_last_visit, has_open_episode, "
        "lapse_risk_v1, value_tier_v1 FROM patient_health_v1 WHERE patient_id = ?", [patient_id])
    if res.ok and res.rows:
        health = dict(zip(res.columns, res.rows[0]))
        health["as_of"] = as_of or today.isoformat()

    return {
        "patient": {"patient_id": p["id"], "name": p["name"], "phone": p["phone"], "email": p["email"],
                    "date_of_birth": p["date_of_birth"], "age": _age(p["date_of_birth"], today),
                    "preferred_channel": p["preferred_channel"], "registered": (p["created_at"] or "")[:10],
                    "notes": p["notes"]},
        "consent": {"status": p["consent_status"], "date": _local(p["consent_at"])[0], "source": p["consent_source"],
                    "history": consent_history},
        "today": today.isoformat(), "health": health, "upcoming_visits": visits_up, "past_visits": visits_past,
        "reminders": reminders, "episodes": episodes,
    }


def load_open_episodes(dsn: str, tenant_id: str, patient_id: str) -> list[dict] | None:
    """Open treatments of one patient, for the booking form's treatment choice. None = no such patient in this clinic.
    Deliberately small: no contact details, so it needs no audit trail."""
    with pg.read(dsn) as conn:
        if conn.execute("SELECT 1 FROM patients WHERE organization_id = ? AND id = ?", (tenant_id, patient_id)).fetchone() is None:
            return None
        return [{"episode_id": i, "status": st, "treatment": tt, "title": ti, "treatment_id": tid, "started": (sa or "")[:10]}
                for i, st, tt, ti, tid, sa in conn.execute(
                    "SELECT e.id, e.status, COALESCE(t.name, e.treatment_type), COALESCE(t.name, e.title), e.clinic_treatment_id, e.started_at "
                    "FROM treatment_episodes e LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                    "WHERE e.organization_id = ? AND e.patient_id = ? AND e.status IN ('enquiry', 'contacted', 'booked', 'active') "
                    "ORDER BY e.started_at DESC", (tenant_id, patient_id))]
