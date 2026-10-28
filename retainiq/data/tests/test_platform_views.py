"""The platform panel's aggregate views: numbers recomputed by hand, and the database-level promise that the role behind them
can see counts and money but never a patient, a visit or a message."""
import pytest

from retainiq.data import db as pg
from retainiq.data.platform_views import PLATFORM_VIEWS

TODAY = "2026-10-15"      # a Thursday; "this month" = 2026-10, "last month" = 2026-09


@pytest.fixture
def db(schema_db):
    c = schema_db
    c.execute("""
        INSERT INTO organizations (id, name, slug) VALUES ('oA', 'Alpha Dental', 'alpha'), ('oB', 'Beta Physio', 'beta'), ('oC', 'Gamma Care', 'gamma'), ('oD', 'Delta Clinic', 'delta');
        INSERT INTO users (id, email, full_name, last_login_at) VALUES ('uA', 'a@x.test', 'A', '2026-10-14T08:00:00Z'), ('uB', 'b@x.test', 'B', '2026-08-01T08:00:00Z');
        INSERT INTO organization_members (organization_id, user_id) VALUES ('oA', 'uA'), ('oB', 'uB');
        INSERT INTO patients (id, organization_id, phone, name) VALUES ('pA1', 'oA', '1', 'Secret Person One'), ('pA2', 'oA', '2', 'Secret Person Two'), ('pB1', 'oB', '3', 'Secret Person Three');
        INSERT INTO treatment_episodes (id, organization_id, patient_id, title) VALUES ('eA1', 'oA', 'pA1', 't'), ('eA2', 'oA', 'pA2', 't'), ('eB1', 'oB', 'pB1', 't');
        INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status) VALUES
            ('vA1', 'oA', 'eA1', '2026-10-10T05:00:00Z', 'completed'),      -- in the last 30 days, pA1 active
            ('vA2', 'oA', 'eA2', '2026-03-01T05:00:00Z', 'completed'),      -- within 365 days, not 30: pA2 active, no 30-day visit
            ('vA3', 'oA', 'eA1', '2025-01-01T05:00:00Z', 'completed'),      -- older than a year
            ('vB1', 'oB', 'eB1', '2026-05-01T05:00:00Z', 'completed');
        INSERT INTO conversations (id, organization_id, patient_id, channel) VALUES ('cA', 'oA', 'pA1', 'whatsapp'), ('cAs', 'oA', 'pA1', 'sms'), ('cB', 'oB', 'pB1', 'sms');
        INSERT INTO plans (id, name, tier, monthly_price_paise, message_limit) VALUES ('t1', 'Tiny', 'basic', 1, 1) ON CONFLICT DO NOTHING;
        INSERT INTO subscriptions (organization_id, plan_id, status, started_at) VALUES ('oA', 'pro', 'active', '2026-01-01T00:00:00Z'),
            ('oB', 'basic', 'past_due', '2026-02-01T00:00:00Z'), ('oC', 'enterprise', 'trial', '2026-10-01T00:00:00Z');
    """)
    msgs = [  # id, org, conv, channel, status, sent_at
        ("m1", "oA", "cA", "whatsapp", "delivered", "2026-10-02T05:00:00Z"), ("m2", "oA", "cA", "whatsapp", "read", "2026-10-03T05:00:00Z"),
        ("m3", "oA", "cA", "whatsapp", "failed", "2026-10-04T05:00:00Z"), ("m4", "oA", "cA", "whatsapp", "queued", "2026-10-04T06:00:00Z"),
        ("m5", "oA", "cAs", "sms", "sent", "2026-10-05T05:00:00Z"), ("m6", "oB", "cB", "sms", "delivered", "2026-09-20T05:00:00Z"),
        ("m7", "oB", "cB", "sms", "delivered", "2026-10-06T05:00:00Z"),
    ]
    for mid, org, conv, ch, st, sent in msgs:
        c.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction, delivery_status, sent_at) VALUES (?, ?, ?, ?, 'outbound', ?, ?)",
                  (mid, org, conv, ch, st, sent))
    c.execute("SELECT set_config('rq.as_of', ?, false)", (TODAY,))
    return c


def rows(db, view, where=""):
    cols = list(PLATFORM_VIEWS[view]["columns"])
    return [dict(zip(cols, r)) for r in db.execute(f"SELECT {', '.join(cols)} FROM {view} {where}").fetchall()]


def tenant(db, slug):
    return next(r for r in rows(db, "platform_tenants_v1") if r["slug"] == slug)


def test_view_columns_match_the_catalog(db):
    for name, spec in PLATFORM_VIEWS.items():
        assert [d.name for d in db.execute(f"SELECT * FROM {name} LIMIT 0").description] == list(spec["columns"]), name


# ---- the promise: aggregates only, enforced by the database -----------------------------------------------------------------------------
def test_the_platform_role_reads_the_views_but_no_table(db):
    db.execute("BEGIN")
    db.execute("SET LOCAL ROLE rq_platform")
    assert db.execute("SELECT COUNT(*) FROM platform_tenants_v1").fetchone()[0] == 4
    db.execute("ROLLBACK")
    for table in ("patients", "visits", "messages", "conversations", "reviews", "users", "organizations", "subscriptions", "payments", "audit_logs", "channel_accounts"):
        db.execute("BEGIN")
        db.execute("SET LOCAL ROLE rq_platform")
        with pytest.raises(pg.Error, match="permission denied"):
            db.execute(f"SELECT * FROM {table}")
        db.execute("ROLLBACK")


def test_no_platform_view_column_can_carry_a_patient_or_message_detail(db):
    forbidden = {"phone", "email", "name_of_patient", "patient_id", "patient_name", "body_text", "notes", "feedback_text", "date_of_birth"}
    for name, spec in PLATFORM_VIEWS.items():
        assert not forbidden & set(spec["columns"]), name
    text = str([r for v in PLATFORM_VIEWS for r in rows(db, v)])
    assert "Secret Person" not in text


def test_the_agents_role_cannot_read_the_platform_views(db):
    for name in PLATFORM_VIEWS:
        db.execute("BEGIN")
        db.execute("SET LOCAL ROLE rq_reader")
        db.execute("SELECT set_config('rq.tenant', 'oA', true)")
        with pytest.raises(pg.Error, match="permission denied"):
            db.execute(f"SELECT * FROM {name}")
        db.execute("ROLLBACK")


def test_platform_views_are_not_in_the_agents_catalog():
    from retainiq.data.views import VIEWS
    assert not set(VIEWS) & set(PLATFORM_VIEWS)


# ---- numbers ---------------------------------------------------------------------------------------------------------------------------
def test_tenant_volumes_and_activity(db):
    a = tenant(db, "alpha")
    assert (a["patients_total"], a["active_patients"], a["visits_30d"], a["messages_month"], a["messages_30d"]) == (2, 2, 1, 5, 5)
    assert a["last_login_date"] == "2026-10-14" and a["tier"] == "pro" and a["message_limit"] == 10000
    b = tenant(db, "beta")
    assert (b["patients_total"], b["active_patients"], b["visits_30d"], b["messages_month"]) == (1, 1, 0, 1)     # m6 is last month
    assert tenant(db, "delta")["plan_id"] is None and tenant(db, "delta")["display_status"] == "no_plan"


def test_health_score_and_status(db):
    a, b, c = tenant(db, "alpha"), tenant(db, "beta"), tenant(db, "gamma")
    assert (a["health_score"], a["health_label"], a["display_status"]) == (100, "healthy", "active")      # 40 + 20 + 25 + 15
    assert (b["health_score"], b["health_label"]) == (35, "at_risk")                                      # messages in 30 days (20) + no overdue (15)
    assert b["display_status"] == "at_risk"                                                               # past_due
    assert c["display_status"] == "trial"
    db.execute("INSERT INTO invoices (id, organization_id, period, amount_paise, due_on) VALUES ('i1', 'oA', '2026-09', 100, '2026-10-01')")
    assert tenant(db, "alpha")["health_score"] == 85 and tenant(db, "alpha")["overdue_invoices"] == 1           # lost the 15 for paying


def test_mrr_counts_active_and_past_due_but_not_trials(db):
    s = rows(db, "platform_summary_v1")[0]
    assert s["mrr_paise"] == 799900 + 299900 and s["arr_paise"] == 12 * s["mrr_paise"]
    assert (s["active_tenants"], s["tenants_pro"], s["tenants_basic"], s["tenants_enterprise"], s["trial_tenants"], s["at_risk_tenants"], s["no_plan_tenants"]) == (4, 1, 1, 1, 1, 1, 1)


def test_mrr_movement_comes_from_this_months_events(db):
    ev = [("started", None, "pro", 799900, "2026-10-02"), ("upgraded", "basic", "pro", 500000, "2026-10-05"), ("downgraded", "pro", "basic", -500000 + 100, "2026-10-06"),
          ("cancelled", "basic", None, -299900, "2026-10-07"), ("started", None, "basic", 299900, "2026-09-30")]       # the last one is last month
    for i, (k, f, t, d, day) in enumerate(ev):
        db.execute("INSERT INTO subscription_events (id, organization_id, kind, from_plan_id, to_plan_id, mrr_delta_paise, occurred_at, recorded_by) "
                   "VALUES (?, 'oA', ?, ?, ?, ?, ?, 'test')", (f"e{i}", k, f, t, d, day + "T00:00:00Z"))
    s = rows(db, "platform_summary_v1")[0]
    assert (s["new_mrr_paise"], s["expansion_mrr_paise"], s["contraction_mrr_paise"], s["churned_mrr_paise"]) == (799900, 500000, 499900, 299900)
    assert s["net_new_mrr_paise"] == 799900 + 500000 - 499900 - 299900


def test_message_totals_this_and_last_month(db):
    s = rows(db, "platform_summary_v1")[0]
    assert (s["messages_month"], s["messages_prev_month"]) == (6, 1)


def test_delivery_rate_per_channel_counts_only_attempted_messages(db):
    got = {r["channel"]: r for r in rows(db, "platform_delivery_v1")}
    assert (got["whatsapp"]["attempted"], got["whatsapp"]["delivered"], got["whatsapp"]["failed"], got["whatsapp"]["delivery_rate"]) == (3, 2, 1, 2 / 3)       # queued is not attempted
    assert (got["sms"]["attempted"], got["sms"]["delivered"], got["sms"]["delivery_rate"]) == (2, 1, 0.5)                                                   # m6 is last month
    assert got["email"] == {"channel": "email", "attempted": 0, "delivered": 0, "failed": 0, "delivery_rate": None}


def test_latency_percentiles_use_successful_probes_in_the_window(db):
    for i, (ms, ok, at) in enumerate([(100, 1, "2026-10-15T01:00:00Z"), (200, 1, "2026-10-15T02:00:00Z"), (300, 1, "2026-10-15T03:00:00Z"), (400, 1, "2026-10-15T04:00:00Z"),
                                      (9000, 0, "2026-10-15T05:00:00Z"), (50, 1, "2026-10-10T05:00:00Z")]):          # failed probe and an old one
        db.execute("INSERT INTO gateway_probes (id, provider, probed_at, latency_ms, ok) VALUES (?, 'whatsapp', ?, ?, ?)", (f"g{i}", at, ms, ok))
    wa = next(r for r in rows(db, "platform_latency_v1") if r["provider"] == "whatsapp")
    assert (wa["probes"], wa["ok_rate"], wa["p50_ms"], wa["last_ok"], wa["last_probe_at"]) == (5, 4 / 5, 250.0, 0, "2026-10-15T05:00:00Z")
    assert abs(wa["p95_ms"] - 385.0) < 1e-6
    sms = next(r for r in rows(db, "platform_latency_v1") if r["provider"] == "sms")
    assert sms["probes"] == 0 and sms["p50_ms"] is None and sms["last_probe_at"] is None


def test_llm_usage_by_feature_and_month(db):
    for i, (org, feat, tok, at) in enumerate([("oA", "agent", 100, "2026-10-01T00:00:00Z"), ("oB", "agent", 50, "2026-10-02T00:00:00Z"), ("oA", "draft", 7, "2026-10-03T00:00:00Z"),
                                              ("oA", "agent", 900, "2026-09-03T00:00:00Z"), ("oA", "agent", 5, "2026-08-03T00:00:00Z")]):
        db.execute("INSERT INTO llm_usage (id, organization_id, feature, total_tokens, created_at) VALUES (?, ?, ?, ?, ?)", (f"l{i}", org, feat, tok, at))
    got = {(r["month"], r["feature"]): (r["requests"], r["total_tokens"], r["clinics"]) for r in rows(db, "platform_llm_usage_v1")}
    assert got == {("2026-10", "agent"): (2, 150, 2), ("2026-10", "draft"): (1, 7, 1), ("2026-09", "agent"): (1, 900, 1)}


def test_classifier_accuracy_counts_only_reviewed_predictions(db):
    assert rows(db, "platform_classifier_v1")[0] == {"predictions": 0, "reviewed": 0, "correct": 0, "accuracy": None}
    for i, (pred, corr) in enumerate([("book", "book"), ("book", "cancel"), ("reschedule", "reschedule"), ("other", None)]):
        db.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction) VALUES (?, 'oA', 'cA', 'whatsapp', 'inbound')", (f"in{i}",))
        db.execute("INSERT INTO intent_labels (message_id, organization_id, predicted, corrected, created_at) VALUES (?, 'oA', ?, ?, '2026-10-10T00:00:00Z')", (f"in{i}", pred, corr))
    assert rows(db, "platform_classifier_v1")[0] == {"predictions": 4, "reviewed": 3, "correct": 2, "accuracy": 2 / 3}


def test_failed_payments_list_only_open_invoices_and_the_latest_attempt(db):
    db.execute("INSERT INTO invoices (id, organization_id, period, amount_paise, due_on) VALUES ('iB', 'oB', '2026-09', 299900, '2026-10-01'), ('iA', 'oA', '2026-09', 799900, '2026-10-01')")
    db.execute("INSERT INTO payments (id, organization_id, invoice_id, amount_paise, status, note, next_followup_on, recorded_by, recorded_at) VALUES "
               "('p1', 'oB', 'iB', 299900, 'failed', 'card declined', '2026-10-20', 'root', '2026-10-05T00:00:00Z'), "
               "('p2', 'oB', 'iB', 299900, 'failed', 'insufficient funds', '2026-10-12', 'root', '2026-10-08T00:00:00Z'), "
               "('p3', 'oA', 'iA', 799900, 'failed', 'x', NULL, 'root', '2026-10-05T00:00:00Z'), ('p4', 'oA', 'iA', 799900, 'paid', NULL, NULL, 'root', '2026-10-06T00:00:00Z')")
    db.execute("UPDATE invoices SET status = 'paid' WHERE id = 'iA'")
    got = rows(db, "platform_payments_v1")
    assert [(r["slug"], r["note"], r["followup_due"]) for r in got] == [("beta", "insufficient funds", 1)]         # latest attempt only; paid invoice excluded


def test_usage_limits_flag_near_and_over(db):
    db.execute("UPDATE plans SET message_limit = 6 WHERE id = 'pro'")           # alpha sent 5 this month: 83%
    db.execute("UPDATE plans SET message_limit = 1 WHERE id = 'basic'")         # beta sent 1: 100%
    got = {r["slug"]: r["level"] for r in rows(db, "platform_usage_limits_v1")}
    assert got["alpha"] == "near" and got["beta"] == "over" and got["gamma"] == "ok" and "delta" not in got


def test_everything_follows_the_as_of_date(db):
    db.execute("SELECT set_config('rq.as_of', '2026-09-30', false)")
    assert tenant(db, "beta")["messages_month"] == 1 and tenant(db, "alpha")["messages_month"] == 0          # September: only m6
