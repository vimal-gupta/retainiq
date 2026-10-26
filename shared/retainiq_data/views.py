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
    "reviews_v1": {
        "description": "Patient reviews. Ratings and status only; no review text.",
        "columns": {
            "review_id": "TEXT", "patient_id": "TEXT", "episode_id": "TEXT", "rating": "INTEGER",
            "status": "TEXT", "destination": "TEXT", "received_date": "TEXT",
        },
        "sql": """
            SELECT id AS review_id, patient_id, treatment_episode_id AS episode_id, rating, status,
                   destination, left(received_at, 10) AS received_date
            FROM reviews WHERE organization_id = rq_tenant()""",
    },
}


def install_views(c) -> None:
    """(Re)create the approved views and let the read-only role select from them. Idempotent."""
    for name, spec in VIEWS.items():
        c.execute(f"DROP VIEW IF EXISTS {name}")
        c.execute(f"CREATE VIEW {name} WITH (security_invoker = true) AS {spec['sql']}")
        c.execute(f"GRANT SELECT ON {name} TO rq_reader")
