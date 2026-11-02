"""Canonical, versioned metric views for RetainIQ (clinic domain).

Definitions live here once. Consumers (agents, dashboards) read the views and
must not re-derive lapse risk, value tier or outcomes themselves.

Tenant scoping: every view filters on organization_id = rq_tenant(), and the read-only role that executes them is also
confined by row-level security and column grants (see the schema), so the boundary is enforced by Postgres itself.

Exposure: views only. No contact details (phone, email, date of birth) and no free
text (patient notes, message bodies, review text) are exposed. `name` is exposed
on purpose: it is untrusted text that agents must treat as data.
"""

AS_OF = "2026-10-01"   # the date the synthetic demo data was generated for; the gateway default and the generator's anchor

# The views are created ONCE in the database (install_views) as security_invoker views over the tables. Which clinic and which
# "as of" date a query is measured for come from two transaction-local settings the policy gateway sets (rq.tenant, rq.as_of),
# read by rq_tenant() / rq_as_of(). The as-of date is the clinic's current date in the app, so imported or newly recorded
# history counts. Unset settings match nothing / give NULL: fail closed.

# Thresholds, in one place so docs, SQL and tests cannot drift.
LAPSE_HIGH_DAYS = 60    # lapse_risk_v1 = high   when days since last completed visit > 60
LAPSE_MEDIUM_DAYS = 30  # lapse_risk_v1 = medium when > 30 and <= 60, else low
VALUE_HIGH_PAISE = 1_000_000    # value_tier_v1 = high   when lifetime completed revenue >= Rs 10,000
VALUE_MEDIUM_PAISE = 300_000    # value_tier_v1 = medium when >= Rs 3,000, else low
OUTCOME_WINDOW_DAYS = 14
RETENTION_WINDOW_MONTHS = 12   # retention_monthly_v1: seen in the 12 months before a month-end, seen again in the next 12... see the view
RETENTION_MONTHS_SHOWN = 12    # full months before the as-of month
ATTRIBUTION_WINDOW_DAYS = OUTCOME_WINDOW_DAYS
DEFAULT_SLOT_MINUTES = 30        # a visit with no duration occupies this long in the schedule
RECALL_GOALS = ("win_back", "follow_up", "reactivation")   # announcements and review requests are not recall flows

_OPEN = "('enquiry', 'contacted', 'booked', 'active')"

# name -> (description, columns, SQL template)
VIEWS: dict[str, dict] = {
    "patients_v1": {
        "description": "One row per patient record. No contact details or notes. Duplicate records may exist for one person.",
        "columns": {
            "patient_id": "TEXT", "name": "TEXT", "preferred_channel": "TEXT",
            "consent_status": "TEXT", "signup_date": "TEXT",
        },
        "sql": """
            SELECT id AS patient_id, name, preferred_channel,
                   communication_consent_status AS consent_status, left(created_at, 10) AS signup_date
            FROM patients WHERE organization_id = rq_tenant()""",
    },
    "episodes_v1": {
        "description": ("Treatment episodes. status: enquiry, contacted, booked, active (open); completed, lost (closed). "
                        "treatment is the clinic's current treatment name; treatment_category is its master category "
                        "(NULL for a clinic's own custom treatment). treatment_type is the name recorded when the episode started."),
        "columns": {
            "episode_id": "TEXT", "patient_id": "TEXT", "treatment_type": "TEXT", "treatment": "TEXT", "treatment_category": "TEXT",
            "status": "TEXT", "source": "TEXT", "started_date": "TEXT", "closed_date": "TEXT", "next_follow_up_date": "TEXT",
        },
        "sql": """
            SELECT e.id AS episode_id, e.patient_id, e.treatment_type, COALESCE(t.name, e.treatment_type) AS treatment,
                   m.category AS treatment_category, e.status, e.source,
                   left(e.started_at, 10) AS started_date, left(e.closed_at, 10) AS closed_date,
                   left(e.next_follow_up_at, 10) AS next_follow_up_date
            FROM treatment_episodes e
            LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id AND t.organization_id = e.organization_id
            LEFT JOIN master_treatments m ON m.id = t.master_treatment_id
            WHERE e.organization_id = rq_tenant()""",
    },
    "visits_v1": {
        "description": "One row per visit. status: scheduled, completed, cancelled, no_show. revenue_paise is integer paise (100 paise = 1 rupee).",
        "columns": {
            "visit_id": "TEXT", "patient_id": "TEXT", "episode_id": "TEXT", "visit_date": "TEXT",
            "status": "TEXT", "revenue_paise": "INTEGER",
        },
        "sql": """
            SELECT v.id AS visit_id, e.patient_id, v.treatment_episode_id AS episode_id,
                   left(v.visit_date, 10) AS visit_date, v.status, v.revenue_amount_paise AS revenue_paise
            FROM visits v
            JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id
            WHERE v.organization_id = rq_tenant()""",
    },
    "patient_health_v1": {
        "description": (
            f"Canonical lapse_risk_v1 (high: >{LAPSE_HIGH_DAYS}d since last completed visit, "
            f"medium: {LAPSE_MEDIUM_DAYS + 1}-{LAPSE_HIGH_DAYS}d, low: <={LAPSE_MEDIUM_DAYS}d; patients with no completed "
            "visit are measured from signup) and value_tier_v1 (high: lifetime completed revenue >= "
            f"{VALUE_HIGH_PAISE} paise, medium: >= {VALUE_MEDIUM_PAISE}, low: otherwise). "
            "has_open_episode=1 means the patient is still in treatment, so lapse is actionable. "
            "Measured as of the current date (days_since_last_visit and the 90-day window end today; later visits are ignored)."
        ),
        "columns": {
            "patient_id": "TEXT", "name": "TEXT", "consent_status": "TEXT", "last_visit_date": "TEXT",
            "completed_visits_90d": "INTEGER", "lifetime_revenue_paise": "INTEGER",
            "days_since_last_visit": "INTEGER", "has_open_episode": "INTEGER",
            "lapse_risk_v1": "TEXT", "value_tier_v1": "TEXT",
        },
        "sql": f"""
            SELECT patient_id, name, consent_status, last_visit_date, completed_visits_90d,
                   lifetime_revenue_paise, days_since_last_visit, has_open_episode,
                   CASE WHEN days_since_last_visit > {LAPSE_HIGH_DAYS} THEN 'high'
                        WHEN days_since_last_visit > {LAPSE_MEDIUM_DAYS} THEN 'medium' ELSE 'low' END AS lapse_risk_v1,
                   CASE WHEN lifetime_revenue_paise >= {VALUE_HIGH_PAISE} THEN 'high'
                        WHEN lifetime_revenue_paise >= {VALUE_MEDIUM_PAISE} THEN 'medium' ELSE 'low' END AS value_tier_v1
            FROM (
                SELECT p.id AS patient_id, p.name, p.communication_consent_status AS consent_status,
                       MAX(CASE WHEN v.status = 'completed' AND left(v.visit_date, 10) <= rq_as_of()
                                THEN left(v.visit_date, 10) END) AS last_visit_date,
                       COUNT(CASE WHEN v.status = 'completed'
                                       AND left(v.visit_date, 10) BETWEEN rq_date_add(rq_as_of(), -90) AND rq_as_of()
                                  THEN 1 END) AS completed_visits_90d,
                       COALESCE(SUM(CASE WHEN v.status = 'completed' AND left(v.visit_date, 10) <= rq_as_of()
                                         THEN v.revenue_amount_paise END), 0) AS lifetime_revenue_paise,
                       CAST((rq_as_of()::date - COALESCE(
                           MAX(CASE WHEN v.status = 'completed' AND left(v.visit_date, 10) <= rq_as_of()
                                    THEN left(v.visit_date, 10) END), left(p.created_at, 10))::date) AS INTEGER) AS days_since_last_visit,
                       (EXISTS (SELECT 1 FROM treatment_episodes oe
                               WHERE oe.organization_id = p.organization_id AND oe.patient_id = p.id
                                 AND oe.status IN {_OPEN}))::int AS has_open_episode
                FROM patients p
                LEFT JOIN treatment_episodes e ON e.organization_id = p.organization_id AND e.patient_id = p.id
                LEFT JOIN visits v ON v.organization_id = e.organization_id AND v.treatment_episode_id = e.id
                WHERE p.organization_id = rq_tenant()
                GROUP BY p.id
            )""",
    },
    "lead_funnel_v1": {
        "description": ("One row per enquiry (lead), no contact details. source: whatsapp (organic), ad (Click-to-WhatsApp ad; source_ref is the ad id), "
                        "or what staff recorded. status: new, contacted, follow_up, converted, lost. completed_visits counts the converted patient's "
                        "completed visits up to the as-of date: 0 = not yet seen, 1 = came once, 2+ = returned."),
        "columns": {
            "lead_id": "TEXT", "source": "TEXT", "source_ref": "TEXT", "status": "TEXT", "created_date": "TEXT",
            "converted_date": "TEXT", "first_visit_date": "TEXT", "completed_visits": "INTEGER",
        },
        "sql": """
            SELECT l.id AS lead_id, l.source, l.source_ref, l.status, left(l.created_at, 10) AS created_date,
                   left(l.converted_at, 10) AS converted_date, v.first_visit_date, COALESCE(v.n, 0) AS completed_visits
            FROM leads l
            LEFT JOIN LATERAL (
                SELECT min(left(vi.visit_date, 10)) AS first_visit_date, count(*)::integer AS n
                FROM visits vi
                JOIN treatment_episodes e ON e.organization_id = vi.organization_id AND e.id = vi.treatment_episode_id
                WHERE vi.organization_id = l.organization_id AND e.patient_id = l.converted_patient_id
                  AND vi.status = 'completed' AND left(vi.visit_date, 10) <= rq_as_of()) v ON true
            WHERE l.organization_id = rq_tenant() AND left(l.created_at, 10) <= rq_as_of()""",
    },
    "campaigns_v1": {
        "description": "Outreach campaigns.",
        "columns": {
            "campaign_id": "TEXT", "name": "TEXT", "channel": "TEXT", "goal": "TEXT",
            "status": "TEXT", "sent_date": "TEXT",
        },
        "sql": """
            SELECT id AS campaign_id, name, channel, goal, status, left(sent_at, 10) AS sent_date
            FROM campaigns WHERE organization_id = rq_tenant()""",
    },
    "campaign_messages_v1": {
        "description": "One row per outbound campaign message sent to a patient. No message text.",
        "columns": {
            "message_id": "TEXT", "campaign_id": "TEXT", "patient_id": "TEXT", "channel": "TEXT",
            "delivery_status": "TEXT", "sent_date": "TEXT", "was_read": "INTEGER",
        },
        "sql": """
            SELECT m.id AS message_id, m.campaign_id, c.patient_id, m.channel, m.delivery_status,
                   left(m.sent_at, 10) AS sent_date, (m.read_at IS NOT NULL)::int AS was_read
            FROM messages m
            JOIN conversations c ON c.organization_id = m.organization_id AND c.id = m.conversation_id
            WHERE m.organization_id = rq_tenant() AND m.campaign_id IS NOT NULL AND m.direction = 'outbound'""",
    },
    "message_outcomes_v1": {
        "description": (
            "Canonical outcomes per outbound campaign message. delivered/read from delivery status; "
            f"replied_14d = inbound message in the same conversation within {OUTCOME_WINDOW_DAYS} days after sending; "
            f"reengaged_14d = a completed visit within {OUTCOME_WINDOW_DAYS} days after sending; "
            "consented_at_send = latest consent event on or before the send time was 'granted' "
            "(0 means the message was sent without recorded consent)."
        ),
        "columns": {
            "message_id": "TEXT", "campaign_id": "TEXT", "patient_id": "TEXT", "sent_date": "TEXT",
            "delivered": "INTEGER", "read": "INTEGER", "replied_14d": "INTEGER",
            "reengaged_14d": "INTEGER", "consented_at_send": "INTEGER",
        },
        "sql": f"""
            SELECT m.id AS message_id, m.campaign_id, c.patient_id, left(m.sent_at, 10) AS sent_date,
                   (m.delivery_status IN ('delivered', 'read'))::int AS delivered,
                   (m.delivery_status = 'read')::int AS read,
                   (EXISTS (SELECT 1 FROM messages r
                           WHERE r.organization_id = m.organization_id AND r.conversation_id = m.conversation_id
                             AND r.direction = 'inbound' AND r.created_at > m.sent_at
                             AND r.created_at <= rq_add_days(m.sent_at, {OUTCOME_WINDOW_DAYS})))::int AS replied_14d,
                   (EXISTS (SELECT 1 FROM treatment_episodes e
                           JOIN visits v ON v.organization_id = e.organization_id AND v.treatment_episode_id = e.id
                           WHERE e.organization_id = m.organization_id AND e.patient_id = c.patient_id
                             AND v.status = 'completed' AND v.visit_date > m.sent_at
                             AND v.visit_date <= rq_add_days(m.sent_at, {OUTCOME_WINDOW_DAYS})))::int AS reengaged_14d,
                   COALESCE((SELECT (ce.status = 'granted')::int FROM consent_events ce
                             WHERE ce.organization_id = m.organization_id AND ce.patient_id = c.patient_id
                               AND ce.recorded_at <= m.sent_at
                             ORDER BY ce.recorded_at DESC LIMIT 1), 0) AS consented_at_send
            FROM messages m
            JOIN conversations c ON c.organization_id = m.organization_id AND c.id = m.conversation_id
            WHERE m.organization_id = rq_tenant() AND m.campaign_id IS NOT NULL AND m.direction = 'outbound'""",
    },
    "retention_monthly_v1": {
        "description": (
            f"Rolling {RETENTION_WINDOW_MONTHS}-month patient retention, one row per full month before the as-of month. For month-end E: "
            f"base_patients = patients with a completed visit in the {RETENTION_WINDOW_MONTHS} months that ended {RETENTION_WINDOW_MONTHS} months before E "
            f"(so \"seen a year ago\"); retained_patients = those who also had a completed visit in the "
            f"{RETENTION_WINDOW_MONTHS} months before E. retention_rate = retained / base (NULL when there is no base). "
            "Measured as of the current date; later visits are ignored."
        ),
        "columns": {"month": "TEXT", "base_patients": "INTEGER", "retained_patients": "INTEGER", "retention_rate": "DOUBLE PRECISION"},
        "sql": f"""
            WITH months AS (
                SELECT (date_trunc('month', rq_as_of()::date) - make_interval(months => n))::date AS month_start
                FROM generate_series(1, {RETENTION_MONTHS_SHOWN}) AS n
            ), seen AS (
                SELECT DISTINCT e.patient_id, left(v.visit_date, 10)::date AS d
                FROM visits v
                JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id
                WHERE v.organization_id = rq_tenant() AND v.status = 'completed' AND left(v.visit_date, 10) <= rq_as_of()
            )
            SELECT to_char(m.month_start, 'YYYY-MM') AS month,
                   CAST(x.base AS INTEGER) AS base_patients, CAST(x.kept AS INTEGER) AS retained_patients,
                   CAST(x.kept AS DOUBLE PRECISION) / NULLIF(x.base, 0) AS retention_rate
            FROM months m
            CROSS JOIN LATERAL (
                SELECT COUNT(*) AS base,
                       COUNT(*) FILTER (WHERE EXISTS (
                           SELECT 1 FROM seen s2 WHERE s2.patient_id = b.patient_id
                             AND s2.d >= (m.month_start + interval '1 month') - make_interval(months => {RETENTION_WINDOW_MONTHS})
                             AND s2.d < (m.month_start + interval '1 month'))) AS kept
                FROM (SELECT DISTINCT patient_id FROM seen
                      WHERE d >= (m.month_start + interval '1 month') - make_interval(months => {2 * RETENTION_WINDOW_MONTHS})
                        AND d < (m.month_start + interval '1 month') - make_interval(months => {RETENTION_WINDOW_MONTHS})) b
            ) x""",
    },
    "recovered_revenue_v1": {
        "description": (
            "Revenue attributed to recall outreach: one row per completed visit with revenue that followed a delivered-or-sent outbound campaign "
            f"message (campaign goal win_back, follow_up or reactivation) within {ATTRIBUTION_WINDOW_DAYS} days before the visit. "
            "Last touch: the most recent such message before the visit gets the credit, so a visit is counted once. "
            "month is the visit month (YYYY-MM)."
        ),
        "columns": {
            "visit_id": "TEXT", "patient_id": "TEXT", "campaign_id": "TEXT", "message_id": "TEXT", "visit_date": "TEXT",
            "month": "TEXT", "revenue_paise": "INTEGER", "days_to_visit": "INTEGER",
        },
        "sql": f"""
            WITH sends AS MATERIALIZED (       -- every recall message that was sent, once, with its patient; joined to visits by patient below
                SELECT c.patient_id, m.id AS message_id, m.campaign_id, m.sent_at
                FROM messages m
                JOIN conversations c ON c.organization_id = m.organization_id AND c.id = m.conversation_id
                JOIN campaigns k ON k.organization_id = m.organization_id AND k.id = m.campaign_id AND k.goal IN {RECALL_GOALS!r}
                WHERE m.organization_id = rq_tenant() AND m.direction = 'outbound' AND m.campaign_id IS NOT NULL
                  AND m.delivery_status IN ('sent', 'delivered', 'read') AND c.patient_id IS NOT NULL
            )
            SELECT DISTINCT ON (v.id) v.id AS visit_id, e.patient_id, s.campaign_id, s.message_id,
                   left(v.visit_date, 10) AS visit_date, left(v.visit_date, 7) AS month,
                   v.revenue_amount_paise AS revenue_paise,
                   CAST(left(v.visit_date, 10)::date - left(s.sent_at, 10)::date AS INTEGER) AS days_to_visit
            FROM visits v
            JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id
            JOIN sends s ON s.patient_id = e.patient_id AND s.sent_at < v.visit_date AND s.sent_at >= rq_add_days(v.visit_date, -{ATTRIBUTION_WINDOW_DAYS})
            WHERE v.organization_id = rq_tenant() AND v.status = 'completed' AND v.revenue_amount_paise > 0
              AND left(v.visit_date, 10) <= rq_as_of()
            ORDER BY v.id, s.sent_at DESC""",
    },
    "appointments_today_v1": {
        "description": (
            "One row: the clinic's appointments on the as-of date (clinic-local day), by status. scheduled = booked and not yet closed out "
            "(upcoming, or past and awaiting an outcome). No patient identifiers."
        ),
        "columns": {"total": "INTEGER", "scheduled": "INTEGER", "completed": "INTEGER", "cancelled": "INTEGER", "no_show": "INTEGER"},
        "sql": """
            SELECT CAST(COUNT(*) AS INTEGER) AS total,
                   CAST(COUNT(*) FILTER (WHERE v.status = 'scheduled') AS INTEGER) AS scheduled,
                   CAST(COUNT(*) FILTER (WHERE v.status = 'completed') AS INTEGER) AS completed,
                   CAST(COUNT(*) FILTER (WHERE v.status = 'cancelled') AS INTEGER) AS cancelled,
                   CAST(COUNT(*) FILTER (WHERE v.status = 'no_show') AS INTEGER) AS no_show
            FROM visits v
            WHERE v.organization_id = rq_tenant()
              AND (v.visit_date::timestamptz AT TIME ZONE rq_clinic_tz())::date = rq_as_of()::date""",
    },
    "provider_schedule_v1": {
        "description": (
            "Each active provider's working hours on the as-of date (clinic-local), one row per provider per hour. available_minutes = minutes "
            f"worked in that hour; booked_minutes = minutes held by scheduled or completed visits (a visit with no duration holds {DEFAULT_SLOT_MINUTES}); "
            "cancelled_minutes = minutes of cancelled or no-show visits that left the time unused. slot_status: booked (all of the available time), "
            "partial, cancelled (nothing booked but a cancelled visit sat here), open. Providers with no hours that weekday have no rows."
        ),
        "columns": {
            "provider_id": "TEXT", "provider_name": "TEXT", "slot_hour": "INTEGER", "available_minutes": "INTEGER",
            "booked_minutes": "INTEGER", "cancelled_minutes": "INTEGER", "slot_status": "TEXT",
        },
        "sql": f"""
            SELECT s.provider_id, s.provider_name, s.slot_hour, s.available_minutes,
                   CAST(COALESCE(b.booked, 0) AS INTEGER) AS booked_minutes, CAST(COALESCE(b.cancelled, 0) AS INTEGER) AS cancelled_minutes,
                   CASE WHEN COALESCE(b.booked, 0) >= s.available_minutes THEN 'booked'
                        WHEN COALESCE(b.booked, 0) > 0 THEN 'partial'
                        WHEN COALESCE(b.cancelled, 0) > 0 THEN 'cancelled' ELSE 'open' END AS slot_status
            FROM (
                SELECT p.id AS provider_id, p.display_name AS provider_name, hh AS slot_hour,
                       CAST(SUM(LEAST((hh + 1) * 60, m.em) - GREATEST(hh * 60, m.sm)) AS INTEGER) AS available_minutes
                FROM providers p
                JOIN provider_hours ph ON ph.organization_id = p.organization_id AND ph.provider_id = p.id
                                      AND ph.weekday = CAST(extract(isodow FROM rq_as_of()::date) AS INTEGER) - 1
                CROSS JOIN LATERAL (SELECT split_part(ph.start_time, ':', 1)::int * 60 + split_part(ph.start_time, ':', 2)::int AS sm,
                                           split_part(ph.end_time, ':', 1)::int * 60 + split_part(ph.end_time, ':', 2)::int AS em) m
                CROSS JOIN LATERAL generate_series(m.sm / 60, (m.em - 1) / 60) AS hh
                WHERE p.organization_id = rq_tenant() AND p.active = 1
                GROUP BY p.id, p.display_name, hh
            ) s
            LEFT JOIN LATERAL (
                SELECT SUM(CASE WHEN x.status IN ('scheduled', 'completed') THEN x.ov END) AS booked,
                       SUM(CASE WHEN x.status IN ('cancelled', 'no_show') THEN x.ov END) AS cancelled
                FROM (
                    SELECT v.status,
                           GREATEST(0, LEAST(l.s0 + COALESCE(v.duration_minutes, {DEFAULT_SLOT_MINUTES}), (s.slot_hour + 1) * 60) - GREATEST(l.s0, s.slot_hour * 60)) AS ov
                    FROM visits v
                    CROSS JOIN LATERAL (SELECT (v.visit_date::timestamptz AT TIME ZONE rq_clinic_tz()) AS ts) t
                    CROSS JOIN LATERAL (SELECT CAST(extract(hour FROM t.ts) * 60 + extract(minute FROM t.ts) AS INTEGER) AS s0) l
                    WHERE v.organization_id = rq_tenant() AND v.provider_id = s.provider_id AND t.ts::date = rq_as_of()::date
                ) x
            ) b ON TRUE""",
    },
    "provider_utilization_v1": {
        "description": (
            "Each active provider's day on the as-of date: working minutes, booked minutes, cancelled minutes and fill_rate = booked / working "
            "(NULL when the provider does not work that day). Built on provider_schedule_v1."
        ),
        "columns": {
            "provider_id": "TEXT", "provider_name": "TEXT", "available_minutes": "INTEGER", "booked_minutes": "INTEGER",
            "cancelled_minutes": "INTEGER", "fill_rate": "DOUBLE PRECISION",
        },
        "sql": """
            SELECT provider_id, provider_name, CAST(SUM(available_minutes) AS INTEGER) AS available_minutes,
                   CAST(SUM(booked_minutes) AS INTEGER) AS booked_minutes, CAST(SUM(cancelled_minutes) AS INTEGER) AS cancelled_minutes,
                   CAST(SUM(booked_minutes) AS DOUBLE PRECISION) / NULLIF(SUM(available_minutes), 0) AS fill_rate
            FROM provider_schedule_v1 GROUP BY provider_id, provider_name""",
    },
    "reply_queue_v1": {
        "description": (
            "Open conversations with a patient, one row each. needs_reply = 1 when the latest message is from the patient (we owe a reply); "
            "days_waiting = days since that message, as of today. Conversations with someone who is not yet a patient (a new enquiry) are not listed. No message text."
        ),
        "columns": {"conversation_id": "TEXT", "patient_id": "TEXT", "channel": "TEXT", "last_message_date": "TEXT", "needs_reply": "INTEGER", "days_waiting": "INTEGER"},
        "sql": """
            SELECT c.id AS conversation_id, c.patient_id, c.channel, left(c.last_message_at, 10) AS last_message_date,
                   (lm.direction = 'inbound')::int AS needs_reply,
                   CASE WHEN lm.direction = 'inbound' THEN CAST(rq_as_of()::date - left(c.last_message_at, 10)::date AS INTEGER) END AS days_waiting
            FROM conversations c
            JOIN LATERAL (SELECT m.direction FROM messages m WHERE m.organization_id = c.organization_id AND m.conversation_id = c.id
                          ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.created_at DESC LIMIT 1) lm ON TRUE
            WHERE c.organization_id = rq_tenant() AND c.status = 'open' AND c.patient_id IS NOT NULL AND left(c.last_message_at, 10) <= rq_as_of()""",
    },
    "sequence_stats_v1": {
        "description": (
            "One row per outreach sequence (recall, post-care, review request or custom): whether it is on, how many patients are in it now, how many "
            "finished all steps (completed_enrolments) or left early (stopped_enrolments), and how many steps have been sent, skipped or are waiting for staff (due). "
            "completion_rate = completed / (completed + stopped), NULL until someone has finished or left. Counts only: no patient and no message."
        ),
        "columns": {
            "sequence_id": "TEXT", "name": "TEXT", "kind": "TEXT", "active": "INTEGER", "active_enrolments": "INTEGER", "completed_enrolments": "INTEGER",
            "stopped_enrolments": "INTEGER", "steps_sent": "INTEGER", "steps_skipped": "INTEGER", "steps_due": "INTEGER", "completion_rate": "DOUBLE PRECISION",
        },
        "sql": """
            SELECT q.id AS sequence_id, q.name, q.kind, q.active,
                   CAST(COUNT(DISTINCT e.id) FILTER (WHERE e.status = 'active') AS INTEGER) AS active_enrolments,
                   CAST(COUNT(DISTINCT e.id) FILTER (WHERE e.status = 'completed') AS INTEGER) AS completed_enrolments,
                   CAST(COUNT(DISTINCT e.id) FILTER (WHERE e.status = 'stopped') AS INTEGER) AS stopped_enrolments,
                   CAST(COUNT(r.enrolment_id) FILTER (WHERE r.status = 'sent') AS INTEGER) AS steps_sent,
                   CAST(COUNT(r.enrolment_id) FILTER (WHERE r.status = 'skipped') AS INTEGER) AS steps_skipped,
                   CAST(COUNT(r.enrolment_id) FILTER (WHERE r.status IN ('due', 'failed')) AS INTEGER) AS steps_due,
                   CAST(COUNT(DISTINCT e.id) FILTER (WHERE e.status = 'completed') AS DOUBLE PRECISION)
                       / NULLIF(COUNT(DISTINCT e.id) FILTER (WHERE e.status IN ('completed', 'stopped')), 0) AS completion_rate
            FROM sequences q
            LEFT JOIN sequence_enrolments e ON e.organization_id = q.organization_id AND e.sequence_id = q.id
            LEFT JOIN sequence_step_runs r ON r.organization_id = e.organization_id AND r.enrolment_id = e.id
            WHERE q.organization_id = rq_tenant()
            GROUP BY q.id, q.name, q.kind, q.active""",
    },
    "reviews_v1": {
        "description": "Patient reviews. Ratings (1-5), NPS answers (0-10), source and status only; no review text.",
        "columns": {
            "review_id": "TEXT", "patient_id": "TEXT", "episode_id": "TEXT", "rating": "INTEGER", "nps_score": "INTEGER", "source": "TEXT",
            "status": "TEXT", "destination": "TEXT", "received_date": "TEXT",
        },
        "sql": """
            SELECT id AS review_id, patient_id, treatment_episode_id AS episode_id, rating, nps_score, source, status,
                   destination, left(received_at, 10) AS received_date
            FROM reviews WHERE organization_id = rq_tenant()""",
    },
    "feedback_v1": {
        "description": (
            "One row per received or published review with its tags (one row per tag; a review with no tags has one row with tag NULL). "
            "nps_category: promoter (nps_score 9-10), passive (7-8), detractor (0-6), NULL when the patient gave no NPS answer. "
            "NPS = % promoters minus % detractors among rows that have an NPS answer; count each review once (DISTINCT review_id). "
            "No review text."
        ),
        "columns": {
            "review_id": "TEXT", "patient_id": "TEXT", "received_date": "TEXT", "month": "TEXT", "rating": "INTEGER",
            "nps_score": "INTEGER", "nps_category": "TEXT", "source": "TEXT", "tag": "TEXT",
        },
        "sql": """
            SELECT r.id AS review_id, r.patient_id, left(r.received_at, 10) AS received_date, left(r.received_at, 7) AS month,
                   r.rating, r.nps_score,
                   CASE WHEN r.nps_score >= 9 THEN 'promoter' WHEN r.nps_score >= 7 THEN 'passive'
                        WHEN r.nps_score IS NOT NULL THEN 'detractor' END AS nps_category,
                   r.source, t.tag
            FROM reviews r
            LEFT JOIN review_tags t ON t.organization_id = r.organization_id AND t.review_id = r.id
            WHERE r.organization_id = rq_tenant() AND r.status IN ('received', 'published') AND r.received_at IS NOT NULL
              AND left(r.received_at, 10) <= rq_as_of()""",
    },
}


def install_views(c) -> None:
    """(Re)create the approved views and let the read-only role select from them. Idempotent."""
    for name in reversed(VIEWS):      # views may build on earlier views: drop dependants first
        c.execute(f"DROP VIEW IF EXISTS {name}")
    for name, spec in VIEWS.items():
        c.execute(f"CREATE VIEW {name} WITH (security_invoker = true) AS {spec['sql']}")
        c.execute(f"GRANT SELECT ON {name} TO rq_reader")
