"""Decides who is in which sequence and which step has come due. Deterministic SQL and dates: no LLM, nothing sent.

`refresh` runs inside the clinic's lock (so two staff opening the queue together cannot enrol anyone twice) and is idempotent:
unique indexes make a second run a no-op. It enrols, stops (opted out, booked), completes, and creates the due-step rows the queue shows.
"""
import json
from datetime import date, timedelta

FREQ_CAP_DAYS = 7           # at most one sequence message to a patient per week, whichever sequence it comes from
ENROL_BATCH = 200
MAX_CATCHUP_DAYS = 14       # how far back an after-visit sequence reaches after a gap: a later 'how are you healing?' does more harm than none
SENDING_TIMEOUT = timedelta(minutes=10)
LOW_RATING = 3              # a rating at or below this within RATING_LOOKBACK_DAYS keeps a patient out of review requests
RATING_LOOKBACK_DAYS = 60
INTERRUPTED = 'Interrupted: check the thread, then retry or skip.'


def months_ago(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    first = date(y, m + 1, 1)
    return first.replace(day=min(d.day, 28))      # a safe day: only the month matters for "no visit for N months"


_VISIT = ("EXISTS (SELECT 1 FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
          "WHERE e.organization_id = p.organization_id AND e.patient_id = p.id AND {cond})")


def _enrol_lapsed(c, org: str, seq_id: str, cfg: dict, today: date) -> int:
    cut = months_ago(today, int(cfg.get("months", 6))).isoformat()
    cool = (today - timedelta(days=int(cfg.get("cooldown_days", 90)))).isoformat()
    rows = c.execute(
        "SELECT p.id FROM patients p WHERE p.organization_id = ? AND p.communication_consent_status = 'granted' AND p.preferred_channel = 'whatsapp' "
        "AND " + _VISIT.format(cond="v.status = 'completed'") + " "
        "AND NOT " + _VISIT.format(cond="v.status = 'completed' AND left(v.visit_date, 10) > ?") + " "
        "AND NOT " + _VISIT.format(cond="v.status = 'scheduled' AND left(v.visit_date, 10) >= ?") + " "
        "AND NOT EXISTS (SELECT 1 FROM sequence_enrolments x WHERE x.organization_id = p.organization_id AND x.sequence_id = ? AND x.patient_id = p.id "
        "AND (x.status = 'active' OR x.enrolled_on > ?)) ORDER BY p.id LIMIT ?", (org, cut, today.isoformat(), seq_id, cool, ENROL_BATCH)).fetchall()
    for (pid,) in rows:
        c.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, enrolled_on) VALUES (gen_random_uuid()::text, ?, ?, ?, ?)",
                  (org, seq_id, pid, today.isoformat()))
    return len(rows)


def _visits_since(cfg: dict, today: date, last: str | None) -> str:
    """Enrolment only happens when someone opens the queue, so the window reaches back from the last run, not from today."""
    lookback = int(cfg.get("lookback_days", 3))
    start = min(today, date.fromisoformat(last)) if last else today
    return max(start - timedelta(days=lookback), today - timedelta(days=max(MAX_CATCHUP_DAYS, lookback))).isoformat()


def _after_visit_candidates(c, org: str, seq_id: str, kind: str, cfg: dict, today: date, since: str, until: str) -> list[tuple[str, str]]:
    """(visit, patient) for every visit between `since` and `until` that this sequence would take."""
    treat = [int(t) for t in cfg.get("treatment_ids") or []]
    sql = ("SELECT DISTINCT ON (e.patient_id) v.id, e.patient_id FROM visits v "
           "JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
           "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
           "WHERE v.organization_id = ? AND v.status = 'completed' AND left(v.visit_date, 10) BETWEEN ? AND ? "
           "AND p.communication_consent_status = 'granted' AND p.preferred_channel = 'whatsapp' ")
    args: list = [org, since, until]
    if treat:
        sql += "AND e.clinic_treatment_id IN (" + ", ".join("?" * len(treat)) + ") "
        args += treat
    sql += ("AND NOT EXISTS (SELECT 1 FROM sequence_enrolments x WHERE x.organization_id = v.organization_id AND x.sequence_id = ? AND x.patient_id = e.patient_id "
            "AND (x.status = 'active' OR x.source_visit_id = v.id)) ")
    args.append(seq_id)
    if kind == "review_request" or cfg.get("skip_if_low_rating"):
        sql += ("AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.organization_id = e.organization_id AND r.patient_id = e.patient_id AND r.rating <= ? "
                "AND left(COALESCE(r.received_at, r.created_at), 10) > ?) ")
        args += [LOW_RATING, (today - timedelta(days=RATING_LOOKBACK_DAYS)).isoformat()]
    sql += "ORDER BY e.patient_id, v.visit_date DESC LIMIT ?"
    args.append(ENROL_BATCH)
    return c.execute(sql, args).fetchall()


def _enrol_after_visit(c, org: str, seq_id: str, kind: str, cfg: dict, today: date, last: str | None) -> int:
    rows = _after_visit_candidates(c, org, seq_id, kind, cfg, today, _visits_since(cfg, today, last), today.isoformat())
    for vid, pid in rows:
        c.execute("INSERT INTO sequence_enrolments (id, organization_id, sequence_id, patient_id, source_visit_id, enrolled_on) VALUES (gen_random_uuid()::text, ?, ?, ?, ?, ?) "
                  "ON CONFLICT DO NOTHING", (org, seq_id, pid, vid, today.isoformat()))
    return len(rows)


def _has_visit_since(c, org: str, patient_id: str, since: str) -> bool:
    """A scheduled or completed visit on or after `since`: the patient has booked or come in since the recall started."""
    return c.execute("SELECT 1 FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                     "WHERE e.organization_id = ? AND e.patient_id = ? AND v.status IN ('scheduled', 'completed') AND left(v.visit_date, 10) >= ? LIMIT 1",
                     (org, patient_id, since)).fetchone() is not None


def missed_visits(c, org: str, today: date) -> dict[str, int]:
    """Per after-visit sequence, visits the next refresh can no longer reach: after the last run's window, before this one's. Ask before refreshing."""
    out = {}
    for seq_id, kind, cfg_json, last in c.execute("SELECT id, kind, config_json, last_refreshed_on FROM sequences "
                                                  "WHERE organization_id = ? AND active = 1 AND trigger = 'after_visit' AND last_refreshed_on IS NOT NULL", (org,)).fetchall():
        cfg = json.loads(cfg_json or "{}")
        first = (date.fromisoformat(last) - timedelta(days=int(cfg.get("lookback_days", 3)))).isoformat()
        since = _visits_since(cfg, today, last)
        if first < since:
            until = (date.fromisoformat(since) - timedelta(days=1)).isoformat()
            n = len(_after_visit_candidates(c, org, seq_id, kind, cfg, today, first, until))
            if n:
                out[seq_id] = n
    return out


def refresh(c, org: str, today: date) -> dict:
    out = {"enrolled": 0, "stopped": 0, "completed": 0, "due": 0, "recovered": 0}
    # steps that were being sent when something crashed come back as failed, so a person can retry them
    out["recovered"] = c.execute(
        "UPDATE sequence_step_runs SET status = 'failed', reason = ? "
        "WHERE organization_id = ? AND status = 'sending' AND decided_at < ?", (INTERRUPTED, org, (_utcnow() - SENDING_TIMEOUT).strftime("%Y-%m-%dT%H:%M:%SZ"))).rowcount

    for seq_id, kind, trigger, cfg_json, last in c.execute("SELECT id, kind, trigger, config_json, last_refreshed_on FROM sequences WHERE organization_id = ? AND active = 1", (org,)).fetchall():
        cfg = json.loads(cfg_json or "{}")
        n = _enrol_lapsed(c, org, seq_id, cfg, today) if trigger == "lapsed" else _enrol_after_visit(c, org, seq_id, kind, cfg, today, last)
        out["enrolled"] += n
        if n < ENROL_BATCH:       # a full batch may have left visits behind: keep the window where it is until they are all in
            c.execute("UPDATE sequences SET last_refreshed_on = ? WHERE organization_id = ? AND id = ?", (today.isoformat(), org, seq_id))

    # an edit can remove a step someone is waiting on. Only for running sequences, so the enrolment is completed below in the same run:
    # otherwise re-adding the step later would find its row already used and leave the enrolment stuck.
    c.execute("UPDATE sequence_step_runs SET status = 'skipped', reason = 'This step was removed from the sequence.' "
              "WHERE organization_id = ? AND status IN ('due', 'failed') AND id IN ("
              "SELECT r.id FROM sequence_step_runs r JOIN sequence_enrolments en ON en.organization_id = r.organization_id AND en.id = r.enrolment_id "
              "JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
              "WHERE r.organization_id = ? AND q.active = 1 AND NOT EXISTS (SELECT 1 FROM sequence_steps s "
              "WHERE s.organization_id = en.organization_id AND s.sequence_id = en.sequence_id AND s.position = r.step_position))", (org, org))

    steps: dict[str, list[tuple[int, int]]] = {}
    for sid, pos, delay in c.execute("SELECT sequence_id, position, delay_days FROM sequence_steps WHERE organization_id = ? ORDER BY sequence_id, position", (org,)).fetchall():
        steps.setdefault(sid, []).append((pos, delay))
    active = c.execute(
        "SELECT en.id, en.patient_id, en.sequence_id, en.steps_done, en.enrolled_on, q.trigger, p.communication_consent_status FROM sequence_enrolments en "
        "JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
        "JOIN patients p ON p.organization_id = en.organization_id AND p.id = en.patient_id "
        "WHERE en.organization_id = ? AND en.status = 'active' AND q.active = 1", (org,)).fetchall()
    for eid, pid, sid, done, enrolled_on, trigger, consent in active:
        reason = None
        if consent != "granted":
            reason = "Patient opted out"
        elif trigger == "lapsed" and _has_visit_since(c, org, pid, enrolled_on):
            reason = "Patient booked or came in"
        if reason:
            c.execute("UPDATE sequence_enrolments SET status = 'stopped', stopped_reason = ?, updated_at = rq_now() WHERE id = ?", (reason, eid))
            c.execute("UPDATE sequence_step_runs SET status = 'skipped', reason = ? WHERE enrolment_id = ? AND status IN ('due', 'failed')", (reason, eid))     # nothing waiting can go out any more
            out["stopped"] += 1
            continue
        plan = steps.get(sid, [])
        if done >= len(plan):
            c.execute("UPDATE sequence_enrolments SET status = 'completed', updated_at = rq_now() WHERE id = ?", (eid,))
            out["completed"] += 1
            continue
        pos, delay = plan[done]
        due_on = (date.fromisoformat(enrolled_on) + timedelta(days=delay)).isoformat()
        if due_on <= today.isoformat():
            out["due"] += c.execute("INSERT INTO sequence_step_runs (id, organization_id, enrolment_id, step_position, due_on) VALUES (gen_random_uuid()::text, ?, ?, ?, ?) "
                                    "ON CONFLICT (enrolment_id, step_position) DO NOTHING", (org, eid, pos, due_on)).rowcount
    return out


def _utcnow():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
