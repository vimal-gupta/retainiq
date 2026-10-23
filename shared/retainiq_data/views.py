"""Canonical, versioned metric views for RetainIQ.

Definitions live here once. Consumers (agents, dashboards) read the views and
must not re-derive churn risk or value tier themselves.

Tenant scoping: each view template contains {t}, replaced by a trusted integer
tenant id when the scoped views are created on a connection.
"""

AS_OF = "2026-10-01"

# name -> (description, columns, SQL template)
VIEWS: dict[str, dict] = {
    "customers_v1": {
        "description": "One row per customer. No contact details.",
        "columns": {
            "customer_id": "INTEGER", "name": "TEXT", "plan": "TEXT",
            "mrr": "REAL", "signup_date": "TEXT", "status": "TEXT",
        },
        "sql": """
            SELECT customer_id, name, plan, mrr, signup_date, status
            FROM raw_customers WHERE tenant_id = {t}""",
    },
    "customer_health_v1": {
        "description": (
            "Canonical churn_risk_v1 (high: >60d since last event, medium: 31-60d, low: <=30d) "
            "and value_tier_v1 (high: mrr>=200, medium: mrr>=50, low: otherwise). "
            f"Snapshot date is {AS_OF}."
        ),
        "columns": {
            "customer_id": "INTEGER", "name": "TEXT", "plan": "TEXT", "mrr": "REAL",
            "status": "TEXT", "last_event_date": "TEXT", "events_90d": "INTEGER",
            "days_since_last_event": "INTEGER", "churn_risk_v1": "TEXT", "value_tier_v1": "TEXT",
        },
        "sql": f"""
            SELECT customer_id, name, plan, mrr, status, last_event_date, events_90d,
                   days_since_last_event,
                   CASE WHEN days_since_last_event > 60 THEN 'high'
                        WHEN days_since_last_event > 30 THEN 'medium' ELSE 'low' END AS churn_risk_v1,
                   CASE WHEN mrr >= 200 THEN 'high'
                        WHEN mrr >= 50 THEN 'medium' ELSE 'low' END AS value_tier_v1
            FROM (
                SELECT c.customer_id, c.name, c.plan, c.mrr, c.status,
                       MAX(e.event_date) AS last_event_date,
                       COUNT(CASE WHEN e.event_date >= date('{AS_OF}', '-90 days') THEN 1 END) AS events_90d,
                       CAST(julianday('{AS_OF}') - julianday(COALESCE(MAX(e.event_date), c.signup_date)) AS INTEGER)
                           AS days_since_last_event
                FROM raw_customers c
                LEFT JOIN raw_events e ON e.tenant_id = c.tenant_id AND e.customer_id = c.customer_id
                WHERE c.tenant_id = {{t}}
                GROUP BY c.customer_id
            )""",
    },
    "campaigns_v1": {
        "description": "Outreach campaigns.",
        "columns": {
            "campaign_id": "INTEGER", "name": "TEXT", "channel": "TEXT",
            "goal": "TEXT", "sent_date": "TEXT",
        },
        "sql": """
            SELECT campaign_id, name, channel, goal, sent_date
            FROM raw_campaigns WHERE tenant_id = {t}""",
    },
    "customer_messages_v1": {
        "description": "One row per message sent to a customer, with outcomes.",
        "columns": {
            "campaign_id": "INTEGER", "customer_id": "INTEGER",
            "opened": "INTEGER", "clicked": "INTEGER", "reengaged_14d": "INTEGER",
        },
        "sql": """
            SELECT campaign_id, customer_id, opened, clicked, reengaged_14d
            FROM raw_messages WHERE tenant_id = {t}""",
    },
}
