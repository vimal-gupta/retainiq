"""Aggregate views for the platform panel (the SaaS operator, not a clinic).

These are deliberately NOT in views.VIEWS: that dict is what a clinic's analytics agent may query, and nothing here may ever be
reachable from it. They run with the view owner's rights (no security_invoker) so they can count across clinics, and only the
NOLOGIN role `rq_platform` may select from them. That role has no table privileges, so even a SQL mistake in the application
cannot read a patient, a visit or a message: the platform panel sees counts, money and operational health only.

"Today" is `rq_as_of()` (set by the caller to the server's date), like every other metric in the system.
"""

# Health score (0-100): a clinic that records visits, sends messages, signs in and pays is healthy. One place, so docs, SQL and tests agree.
HEALTH_POINTS = {"visits_30d": 40, "messages_30d": 20, "login_14d": 25, "no_overdue_invoice": 15}
HEALTH_HEALTHY = 75      # >= healthy
HEALTH_WATCH = 45        # >= watch, below is at_risk
NEAR_LIMIT_PCT = 80      # message usage at or above this share of the plan limit is a warning
LATENCY_WINDOW_DAYS = 1
CLASSIFIER_WINDOW_DAYS = 30
CHANNELS = ("whatsapp", "sms", "email")

PLATFORM_VIEWS: dict[str, dict] = {
    "platform_tenants_v1": {
        "description": (
            "One row per clinic: plan, subscription status, volumes and health. active_patients = patients with a completed visit in the last 365 days "
            "(a count, never who). messages_month = outbound messages this calendar month. health_score 0-100 = "
            f"{HEALTH_POINTS['visits_30d']} (a visit recorded in 30 days) + {HEALTH_POINTS['messages_30d']} (a message sent in 30 days) + "
            f"{HEALTH_POINTS['login_14d']} (someone signed in within 14 days) + {HEALTH_POINTS['no_overdue_invoice']} (no overdue invoice); "
            f"healthy >= {HEALTH_HEALTHY}, watch >= {HEALTH_WATCH}, else at_risk. display_status: trial, cancelled, no_plan, at_risk (past due or at risk), else active."
        ),
        "columns": {
            "organization_id": "TEXT", "slug": "TEXT", "name": "TEXT", "org_status": "TEXT", "plan_id": "TEXT", "tier": "TEXT",
            "subscription_status": "TEXT", "message_limit": "INTEGER", "patients_total": "INTEGER", "active_patients": "INTEGER",
            "messages_month": "INTEGER", "usage_pct": "DOUBLE PRECISION", "visits_30d": "INTEGER", "messages_30d": "INTEGER",
            "last_login_date": "TEXT", "overdue_invoices": "INTEGER", "health_score": "INTEGER", "health_label": "TEXT", "display_status": "TEXT",
        },
        "sql": f"""
            SELECT t.organization_id, t.slug, t.name, t.org_status, t.plan_id, t.tier, t.subscription_status, t.message_limit,
                   t.patients_total, t.active_patients, t.messages_month,
                   CASE WHEN t.message_limit > 0 THEN CAST(t.messages_month AS DOUBLE PRECISION) / t.message_limit END AS usage_pct,
                   t.visits_30d, t.messages_30d, t.last_login_date, t.overdue_invoices, t.health_score,
                   CASE WHEN t.health_score >= {HEALTH_HEALTHY} THEN 'healthy' WHEN t.health_score >= {HEALTH_WATCH} THEN 'watch' ELSE 'at_risk' END AS health_label,
                   CASE WHEN t.subscription_status IS NULL THEN 'no_plan'
                        WHEN t.subscription_status = 'cancelled' THEN 'cancelled'
                        WHEN t.subscription_status = 'trial' THEN 'trial'
                        WHEN t.subscription_status = 'past_due' OR t.health_score < {HEALTH_WATCH} THEN 'at_risk'
                        ELSE 'active' END AS display_status
            FROM (
                SELECT r.*,
                       CAST((CASE WHEN r.visits_30d > 0 THEN {HEALTH_POINTS['visits_30d']} ELSE 0 END)
                          + (CASE WHEN r.messages_30d > 0 THEN {HEALTH_POINTS['messages_30d']} ELSE 0 END)
                          + (CASE WHEN r.last_login_date >= rq_date_add(rq_as_of(), -14) THEN {HEALTH_POINTS['login_14d']} ELSE 0 END)
                          + (CASE WHEN r.overdue_invoices = 0 THEN {HEALTH_POINTS['no_overdue_invoice']} ELSE 0 END) AS INTEGER) AS health_score
                FROM (
                    SELECT o.id AS organization_id, o.slug, o.name, o.status AS org_status, s.plan_id, pl.tier, s.status AS subscription_status,
                           pl.message_limit,
                           CAST((SELECT COUNT(*) FROM patients p WHERE p.organization_id = o.id) AS INTEGER) AS patients_total,
                           CAST((SELECT COUNT(DISTINCT e.patient_id) FROM visits v
                                 JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id
                                 WHERE v.organization_id = o.id AND v.status = 'completed'
                                   AND left(v.visit_date, 10) > rq_date_add(rq_as_of(), -365) AND left(v.visit_date, 10) <= rq_as_of()) AS INTEGER) AS active_patients,
                           CAST((SELECT COUNT(*) FROM messages m WHERE m.organization_id = o.id AND m.direction = 'outbound'
                                 AND left(COALESCE(m.sent_at, m.created_at), 7) = left(rq_as_of(), 7)) AS INTEGER) AS messages_month,
                           CAST((SELECT COUNT(*) FROM visits v WHERE v.organization_id = o.id
                                 AND left(v.visit_date, 10) > rq_date_add(rq_as_of(), -30) AND left(v.visit_date, 10) <= rq_as_of()) AS INTEGER) AS visits_30d,
                           CAST((SELECT COUNT(*) FROM messages m WHERE m.organization_id = o.id AND m.direction = 'outbound'
                                 AND left(COALESCE(m.sent_at, m.created_at), 10) > rq_date_add(rq_as_of(), -30)
                                 AND left(COALESCE(m.sent_at, m.created_at), 10) <= rq_as_of()) AS INTEGER) AS messages_30d,
                           (SELECT left(MAX(u.last_login_at), 10) FROM users u JOIN organization_members om ON om.user_id = u.id
                            WHERE om.organization_id = o.id) AS last_login_date,
                           CAST((SELECT COUNT(*) FROM invoices i WHERE i.organization_id = o.id AND i.status = 'open'
                                 AND i.due_on < rq_as_of()) AS INTEGER) AS overdue_invoices
                    FROM organizations o
                    LEFT JOIN subscriptions s ON s.organization_id = o.id
                    LEFT JOIN plans pl ON pl.id = s.plan_id
                ) r
            ) t""",
    },
    "platform_summary_v1": {
        "description": (
            "One row for the platform. Tenants are clinics that are active and not cancelled. mrr_paise = monthly price of subscriptions that are "
            "active or past_due (trials do not count); arr_paise = 12 x MRR. This month's MRR movement comes from subscription_events: new "
            "(started, reactivated), expansion (upgraded), contraction (downgraded), churned (cancelled), net_new = new + expansion - contraction - churned. "
            "messages_month / messages_prev_month = outbound messages across all clinics."
        ),
        "columns": {
            "active_tenants": "INTEGER", "tenants_basic": "INTEGER", "tenants_pro": "INTEGER", "tenants_enterprise": "INTEGER", "trial_tenants": "INTEGER",
            "at_risk_tenants": "INTEGER", "no_plan_tenants": "INTEGER", "mrr_paise": "INTEGER", "arr_paise": "INTEGER", "new_mrr_paise": "INTEGER",
            "expansion_mrr_paise": "INTEGER", "contraction_mrr_paise": "INTEGER", "churned_mrr_paise": "INTEGER", "net_new_mrr_paise": "INTEGER",
            "messages_month": "INTEGER", "messages_prev_month": "INTEGER",
        },
        "sql": """
            SELECT CAST(COUNT(*) FILTER (WHERE t.org_status = 'active' AND COALESCE(t.subscription_status, '') <> 'cancelled') AS INTEGER) AS active_tenants,
                   CAST(COUNT(*) FILTER (WHERE t.org_status = 'active' AND t.tier = 'basic' AND t.subscription_status <> 'cancelled') AS INTEGER) AS tenants_basic,
                   CAST(COUNT(*) FILTER (WHERE t.org_status = 'active' AND t.tier = 'pro' AND t.subscription_status <> 'cancelled') AS INTEGER) AS tenants_pro,
                   CAST(COUNT(*) FILTER (WHERE t.org_status = 'active' AND t.tier = 'enterprise' AND t.subscription_status <> 'cancelled') AS INTEGER) AS tenants_enterprise,
                   CAST(COUNT(*) FILTER (WHERE t.display_status = 'trial') AS INTEGER) AS trial_tenants,
                   CAST(COUNT(*) FILTER (WHERE t.display_status = 'at_risk') AS INTEGER) AS at_risk_tenants,
                   CAST(COUNT(*) FILTER (WHERE t.org_status = 'active' AND t.display_status = 'no_plan') AS INTEGER) AS no_plan_tenants,
                   m.mrr AS mrr_paise, m.mrr * 12 AS arr_paise,
                   e.new_mrr AS new_mrr_paise, e.expansion AS expansion_mrr_paise, e.contraction AS contraction_mrr_paise, e.churned AS churned_mrr_paise,
                   e.new_mrr + e.expansion - e.contraction - e.churned AS net_new_mrr_paise,
                   x.this_month AS messages_month, x.prev_month AS messages_prev_month
            FROM platform_tenants_v1 t
            CROSS JOIN (SELECT CAST(COALESCE(SUM(pl.monthly_price_paise), 0) AS INTEGER) AS mrr FROM subscriptions s
                        JOIN plans pl ON pl.id = s.plan_id WHERE s.status IN ('active', 'past_due')) m
            CROSS JOIN (SELECT CAST(COALESCE(SUM(CASE WHEN kind IN ('started', 'reactivated') THEN mrr_delta_paise END), 0) AS INTEGER) AS new_mrr,
                               CAST(COALESCE(SUM(CASE WHEN kind = 'upgraded' THEN mrr_delta_paise END), 0) AS INTEGER) AS expansion,
                               CAST(COALESCE(-SUM(CASE WHEN kind = 'downgraded' THEN mrr_delta_paise END), 0) AS INTEGER) AS contraction,
                               CAST(COALESCE(-SUM(CASE WHEN kind = 'cancelled' THEN mrr_delta_paise END), 0) AS INTEGER) AS churned
                        FROM subscription_events WHERE left(occurred_at, 7) = left(rq_as_of(), 7)) e
            CROSS JOIN (SELECT CAST(COUNT(*) FILTER (WHERE left(COALESCE(sent_at, created_at), 7) = left(rq_as_of(), 7)) AS INTEGER) AS this_month,
                               CAST(COUNT(*) FILTER (WHERE left(COALESCE(sent_at, created_at), 7) = left(rq_date_add(left(rq_as_of(), 7) || '-01', -1), 7)) AS INTEGER) AS prev_month
                        FROM messages WHERE direction = 'outbound') x
            GROUP BY m.mrr, e.new_mrr, e.expansion, e.contraction, e.churned, x.this_month, x.prev_month""",
    },
    "platform_delivery_v1": {
        "description": (
            "Outbound delivery this calendar month, per channel (whatsapp, sms, email; a channel with no traffic shows zeros). attempted = messages the "
            "provider accepted or rejected (sent, delivered, read, failed); delivery_rate = delivered-or-read / attempted, NULL when nothing was attempted."
        ),
        "columns": {"channel": "TEXT", "attempted": "INTEGER", "delivered": "INTEGER", "failed": "INTEGER", "delivery_rate": "DOUBLE PRECISION"},
        "sql": f"""
            SELECT c.channel, CAST(COALESCE(x.attempted, 0) AS INTEGER) AS attempted, CAST(COALESCE(x.delivered, 0) AS INTEGER) AS delivered,
                   CAST(COALESCE(x.failed, 0) AS INTEGER) AS failed,
                   CAST(x.delivered AS DOUBLE PRECISION) / NULLIF(x.attempted, 0) AS delivery_rate
            FROM (VALUES {', '.join(f"('{ch}')" for ch in CHANNELS)}) AS c(channel)
            LEFT JOIN (
                SELECT channel, COUNT(*) AS attempted, COUNT(*) FILTER (WHERE delivery_status IN ('delivered', 'read')) AS delivered,
                       COUNT(*) FILTER (WHERE delivery_status = 'failed') AS failed
                FROM messages WHERE direction = 'outbound' AND delivery_status IN ('sent', 'delivered', 'read', 'failed')
                  AND left(COALESCE(sent_at, created_at), 7) = left(rq_as_of(), 7)
                GROUP BY channel
            ) x ON x.channel = c.channel""",
    },
    "platform_latency_v1": {
        "description": (
            f"Messaging provider health over the last {LATENCY_WINDOW_DAYS} day(s) of probes: p50 / p95 latency in ms of successful probes, share of probes that "
            "succeeded, and the most recent probe. A provider with no probes shows zero probes and NULLs."
        ),
        "columns": {
            "provider": "TEXT", "probes": "INTEGER", "ok_rate": "DOUBLE PRECISION", "p50_ms": "DOUBLE PRECISION", "p95_ms": "DOUBLE PRECISION",
            "last_probe_at": "TEXT", "last_ok": "INTEGER",
        },
        "sql": f"""
            SELECT c.provider, CAST(COALESCE(x.probes, 0) AS INTEGER) AS probes, x.ok_rate, x.p50_ms, x.p95_ms, l.probed_at AS last_probe_at, l.ok AS last_ok
            FROM (VALUES {', '.join(f"('{ch}')" for ch in CHANNELS)}) AS c(provider)
            LEFT JOIN (
                SELECT provider, COUNT(*) AS probes, CAST(SUM(ok) AS DOUBLE PRECISION) / COUNT(*) AS ok_rate,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok = 1) AS p50_ms,
                       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) FILTER (WHERE ok = 1) AS p95_ms
                FROM gateway_probes WHERE left(probed_at, 10) > rq_date_add(rq_as_of(), -{LATENCY_WINDOW_DAYS}) AND left(probed_at, 10) <= rq_as_of()
                GROUP BY provider
            ) x ON x.provider = c.provider
            LEFT JOIN LATERAL (SELECT probed_at, ok FROM gateway_probes g WHERE g.provider = c.provider ORDER BY g.probed_at DESC LIMIT 1) l ON TRUE""",
    },
    "platform_llm_usage_v1": {
        "description": "AI requests and tokens per feature for this calendar month and the previous one. Counts only.",
        "columns": {"month": "TEXT", "feature": "TEXT", "requests": "INTEGER", "total_tokens": "INTEGER", "clinics": "INTEGER"},
        "sql": """
            SELECT left(created_at, 7) AS month, feature, CAST(COUNT(*) AS INTEGER) AS requests, CAST(SUM(total_tokens) AS INTEGER) AS total_tokens,
                   CAST(COUNT(DISTINCT organization_id) AS INTEGER) AS clinics
            FROM llm_usage
            WHERE left(created_at, 7) IN (left(rq_as_of(), 7), left(rq_date_add(left(rq_as_of(), 7) || '-01', -1), 7))
            GROUP BY left(created_at, 7), feature""",
    },
    "platform_classifier_v1": {
        "description": (
            f"Intent classifier over the last {CLASSIFIER_WINDOW_DAYS} days: predictions made, predictions a person has reviewed, and accuracy = reviewed "
            "predictions whose corrected label equals the predicted one (NULL until something is reviewed)."
        ),
        "columns": {"predictions": "INTEGER", "reviewed": "INTEGER", "correct": "INTEGER", "accuracy": "DOUBLE PRECISION"},
        "sql": f"""
            SELECT CAST(COUNT(*) AS INTEGER) AS predictions, CAST(COUNT(corrected) AS INTEGER) AS reviewed,
                   CAST(COUNT(*) FILTER (WHERE corrected = predicted) AS INTEGER) AS correct,
                   CAST(COUNT(*) FILTER (WHERE corrected = predicted) AS DOUBLE PRECISION) / NULLIF(COUNT(corrected), 0) AS accuracy
            FROM intent_labels WHERE left(created_at, 10) > rq_date_add(rq_as_of(), -{CLASSIFIER_WINDOW_DAYS}) AND left(created_at, 10) <= rq_as_of()""",
    },
    "platform_payments_v1": {
        "description": (
            "Failed payment attempts whose invoice is still open: who, which period, how much, why, and when to follow up. Billing data only."
        ),
        "columns": {
            "payment_id": "TEXT", "slug": "TEXT", "name": "TEXT", "invoice_id": "TEXT", "period": "TEXT", "amount_paise": "INTEGER", "note": "TEXT",
            "recorded_date": "TEXT", "next_followup_on": "TEXT", "followup_due": "INTEGER",
        },
        "sql": """
            SELECT p.id AS payment_id, o.slug, o.name, p.invoice_id, i.period, p.amount_paise, p.note, left(p.recorded_at, 10) AS recorded_date,
                   p.next_followup_on, CAST(COALESCE(p.next_followup_on <= rq_as_of(), TRUE) AS INTEGER) AS followup_due
            FROM payments p
            JOIN invoices i ON i.organization_id = p.organization_id AND i.id = p.invoice_id
            JOIN organizations o ON o.id = p.organization_id
            WHERE p.status = 'failed' AND i.status = 'open'
              AND p.seq = (SELECT MAX(p2.seq) FROM payments p2 WHERE p2.invoice_id = p.invoice_id AND p2.organization_id = p.organization_id)""",
    },
    "platform_usage_limits_v1": {
        "description": (
            f"Clinics with a plan and their outbound messages this month against the plan limit. level: over (>= 100%), near (>= {NEAR_LIMIT_PCT}%), ok."
        ),
        "columns": {"slug": "TEXT", "name": "TEXT", "tier": "TEXT", "messages_month": "INTEGER", "message_limit": "INTEGER", "usage_pct": "DOUBLE PRECISION", "level": "TEXT"},
        "sql": f"""
            SELECT slug, name, tier, messages_month, message_limit, usage_pct,
                   CASE WHEN usage_pct >= 1 THEN 'over' WHEN usage_pct >= {NEAR_LIMIT_PCT / 100} THEN 'near' ELSE 'ok' END AS level
            FROM platform_tenants_v1 WHERE message_limit IS NOT NULL AND org_status = 'active' AND subscription_status <> 'cancelled'""",
    },
}


def install_platform_views(c) -> None:
    """(Re)create the platform views, owner-rights, readable only by rq_platform. Idempotent."""
    for name in reversed(PLATFORM_VIEWS):
        c.execute(f"DROP VIEW IF EXISTS {name}")
    for name, spec in PLATFORM_VIEWS.items():
        c.execute(f"CREATE VIEW {name} AS {spec['sql']}")
        c.execute(f"REVOKE ALL ON {name} FROM PUBLIC")
        c.execute(f"REVOKE ALL ON {name} FROM rq_reader")
        c.execute(f"GRANT SELECT ON {name} TO rq_platform")
