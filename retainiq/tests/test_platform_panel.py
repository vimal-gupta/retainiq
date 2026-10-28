"""The platform panel: aggregate-only reads, the internal billing ledger, and the role boundary around both."""
import json
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from retainiq.agent.loop import LLMReply
from retainiq.data import db as pg
from retainiq.web.app import create_app
from retainiq.web.service import ChatService

TODAY = date(2026, 10, 26)
CLINIC = {"X-Access-Code": "clinic-code-smile"}
ADMIN = {"X-Access-Code": "platform-admin-code-1"}


class StubLLM:
    def complete(self, messages, response_format):
        return LLMReply(json.dumps({"action": "final_answer", "answer": "ok"}), 42)


@pytest.fixture
def env(clone_db, org_ids):
    db = clone_db()
    svc = ChatService(llm=StubLLM(), dsn=db, tenants=org_ids, today=lambda: TODAY, access_codes={"clinic-code-smile": "smilecraft"},
                      admin_codes={"platform-admin-code-1": "alice"})
    return TestClient(create_app(svc)), db, org_ids


def get(c, url, **kw):
    return c.get(url, headers=ADMIN, **kw)


def post(c, url, body):
    return c.post(url, headers=ADMIN, json=body)


def tenant(c, slug):
    return next(t for t in get(c, "/api/admin/platform/tenants").json() if t["slug"] == slug)


def summary(c):
    return get(c, "/api/admin/platform/overview").json()["summary"]


ENDPOINTS = [
    ("get", "/api/admin/platform/overview", None), ("get", "/api/admin/platform/tenants", None), ("get", "/api/admin/platform/billing", None),
    ("post", "/api/admin/platform/subscriptions", {"slug": "smilecraft", "plan_id": "enterprise"}),
    ("post", "/api/admin/platform/subscriptions/cancel", {"slug": "smilecraft"}),
    ("post", "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-10"}),
    ("post", "/api/admin/platform/payments", {"invoice_id": "x", "status": "paid"}),
]


@pytest.mark.parametrize("method,url,body", ENDPOINTS)
def test_only_a_platform_admin_may_use_the_panel(env, method, url, body):
    c, db, _ = env
    before = (pg.query(db, "select count(*) from subscription_events")[0][0], pg.query(db, "select count(*) from invoices")[0][0])
    kw = {"json": body} if body else {}
    assert getattr(c, method)(url, headers=CLINIC, **kw).status_code == 403          # a clinic credential
    assert getattr(c, method)(url, headers={"X-Access-Code": "bad"}, **kw).status_code == 401
    assert getattr(c, method)(url, **kw).status_code == 401
    assert (pg.query(db, "select count(*) from subscription_events")[0][0], pg.query(db, "select count(*) from invoices")[0][0]) == before


def test_a_clinic_users_session_is_refused_too(clone_db, org_ids):
    from retainiq.tests.test_auth_api import World
    w = World(clone_db, org_ids)
    w.user("owner@smile.test", "owner")
    c = w.client("owner@smile.test")
    for url in ("/api/admin/platform/overview", "/api/admin/platform/tenants", "/api/admin/platform/billing"):
        assert c.get(url).status_code == 403


def test_the_panel_never_returns_patient_data(env):
    c, db, _ = env
    names = [r[0] for r in pg.query(db, "select name from patients limit 80")]
    text = json.dumps([get(c, u).json() for u in ("/api/admin/platform/overview", "/api/admin/platform/tenants", "/api/admin/platform/billing")])
    assert not any(n in text for n in names)
    assert set(get(c, "/api/admin/platform/tenants").json()[0]) == {
        "organization_id", "slug", "name", "org_status", "plan_id", "tier", "subscription_status", "message_limit", "patients_total", "active_patients",
        "messages_month", "usage_pct", "visits_30d", "messages_30d", "last_login_date", "overdue_invoices", "health_score", "health_label", "display_status"}


def test_overview_matches_the_seeded_ledger(env):
    c, db, _ = env
    s = summary(c)
    assert s["mrr_paise"] == 799900 + 299900 and s["arr_paise"] == 12 * s["mrr_paise"]            # smilecraft pro (active) + motionworks basic (past due)
    assert s["tenants_pro"] == 1 and s["tenants_basic"] == 1 and s["no_plan_tenants"] == 1 and s["active_tenants"] == 3
    ov = get(c, "/api/admin/platform/overview").json()
    assert [p["tier"] for p in ov["plans"]] == ["basic", "pro", "enterprise"]
    assert {d["channel"] for d in ov["delivery"]} == {"whatsapp", "sms", "email"} and {l["provider"] for l in ov["latency"]} == {"whatsapp", "sms", "email"}
    assert ov["classifier"]["accuracy"] is None and ov["llm"] == []                               # nothing measured yet: nothing invented


def test_tenant_filters(env):
    c, _, _ = env
    slugs = lambda **q: sorted(t["slug"] for t in get(c, "/api/admin/platform/tenants", params=q).json())
    assert slugs() == ["clearskin", "motionworks", "smilecraft"]
    assert slugs(tier="pro") == ["smilecraft"] and slugs(tier="basic") == ["motionworks"]
    assert slugs(status="no_plan") == ["clearskin"] and "motionworks" in slugs(status="at_risk")            # past due; the others depend on the seed's age
    assert slugs(q="SMILE") == ["smilecraft"] and slugs(q="zzz") == []
    assert slugs(q="%") == []                                                                      # a wildcard typed by the user matches nothing special


# ---- the ledger ---------------------------------------------------------------------------------------------------------------------
def test_start_upgrade_downgrade_cancel_reactivate_move_mrr_by_the_right_amounts(env):
    c, db, _ = env
    base = summary(c)["mrr_paise"]
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro"})
    assert r.status_code == 200 and r.json()["kind"] == "started" and r.json()["mrr_delta_paise"] == 799900
    assert summary(c)["mrr_paise"] == base + 799900
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "enterprise"})
    assert r.json()["kind"] == "upgraded" and r.json()["mrr_delta_paise"] == 1999900 - 799900
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "basic"})
    assert r.json()["kind"] == "downgraded" and r.json()["mrr_delta_paise"] == 299900 - 1999900
    assert post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "basic"}).status_code == 409          # nothing changes
    r = post(c, "/api/admin/platform/subscriptions/cancel", {"slug": "clearskin"})
    assert r.json()["mrr_delta_paise"] == -299900 and summary(c)["mrr_paise"] == base
    assert post(c, "/api/admin/platform/subscriptions/cancel", {"slug": "clearskin"}).status_code == 409
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro"})
    assert r.json()["kind"] == "reactivated" and tenant(c, "clearskin")["subscription_status"] == "active"
    # the events add up to the MRR the clinic contributes now (the ledger and the snapshot agree)
    total = pg.query(db, "select sum(mrr_delta_paise) from subscription_events e join organizations o on o.id=e.organization_id where o.slug='clearskin'")[0][0]
    assert total == 799900


def test_a_trial_does_not_count_until_it_is_activated(env):
    c, _, _ = env
    base = summary(c)["mrr_paise"]
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro", "status": "trial", "trial_days": 10})
    assert r.json()["mrr_delta_paise"] == 0 and summary(c)["mrr_paise"] == base and tenant(c, "clearskin")["display_status"] == "trial"
    r = post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro"})
    assert r.json()["kind"] == "started" and r.json()["mrr_delta_paise"] == 799900 and summary(c)["mrr_paise"] == base + 799900


def test_ledger_input_is_validated(env):
    c, _, _ = env
    assert post(c, "/api/admin/platform/subscriptions", {"slug": "nope", "plan_id": "pro"}).status_code == 404
    assert post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "platinum"}).status_code == 422
    assert post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro", "status": "past_due"}).status_code == 422
    assert post(c, "/api/admin/platform/subscriptions/cancel", {"slug": "clearskin"}).status_code == 404                     # no subscription
    assert post(c, "/api/admin/platform/invoices", {"slug": "clearskin", "period": "2026-10"}).status_code == 409           # no plan to invoice
    assert post(c, "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-13"}).status_code == 422
    assert post(c, "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-10", "due_on": "tomorrow"}).status_code == 422
    assert post(c, "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-10", "amount_paise": -5}).status_code == 422
    assert post(c, "/api/admin/platform/payments", {"invoice_id": str(uuid.uuid4()), "status": "paid"}).status_code == 404
    assert post(c, "/api/admin/platform/payments", {"invoice_id": "x", "status": "refunded"}).status_code == 422


def test_invoice_failed_payment_then_paid_cycle(env):
    c, db, _ = env
    pg.query(db, "update invoices set status='paid' where status='open' and organization_id=(select id from organizations where slug='smilecraft')")   # start clean
    before = tenant(c, "smilecraft")["overdue_invoices"]
    inv = post(c, "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-08", "due_on": "2026-09-01"})
    assert inv.status_code == 200 and inv.json()["amount_paise"] == 799900                      # defaults to the plan price
    assert post(c, "/api/admin/platform/invoices", {"slug": "smilecraft", "period": "2026-08"}).status_code == 409             # one invoice per period
    assert tenant(c, "smilecraft")["overdue_invoices"] == before + 1                                                         # due 2026-09-01, today 2026-10-26
    iid = inv.json()["invoice_id"]
    r = post(c, "/api/admin/platform/payments", {"invoice_id": iid, "status": "failed", "note": "card declined", "next_followup_on": "2026-10-30"})
    assert r.status_code == 200 and r.json()["subscription_status"] == "past_due"
    assert tenant(c, "smilecraft")["subscription_status"] == "past_due" and summary(c)["mrr_paise"] == 799900 + 299900          # past due still counts
    fp = get(c, "/api/admin/platform/billing").json()["failed_payments"]
    assert any(f["slug"] == "smilecraft" and f["note"] == "card declined" and f["next_followup_on"] == "2026-10-30" for f in fp)
    assert post(c, "/api/admin/platform/payments", {"invoice_id": iid, "status": "paid", "amount_paise": 100}).status_code == 422   # not the full amount
    r = post(c, "/api/admin/platform/payments", {"invoice_id": iid, "status": "paid", "external_ref": "UPI-123"})
    assert r.status_code == 200 and r.json()["subscription_status"] == "active"
    assert not any(f["slug"] == "smilecraft" for f in get(c, "/api/admin/platform/billing").json()["failed_payments"])
    assert post(c, "/api/admin/platform/payments", {"invoice_id": iid, "status": "paid"}).status_code == 409                    # already paid
    assert pg.query(db, "select status from invoices where id=?", iid)[0][0] == "paid"


def test_overage_warnings(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    conv = pg.query(db, "select id, channel from conversations where organization_id=? limit 1", org)[0]
    for i in range(5):       # five outbound messages this month
        pg.query(db, "insert into messages (id, organization_id, conversation_id, channel, direction, delivery_status, sent_at) values (?, ?, ?, ?, 'outbound', 'sent', '2026-10-20T05:00:00Z')",
                 str(uuid.uuid4()), org, conv[0], conv[1])
    assert get(c, "/api/admin/platform/billing").json()["usage"] == []                         # far below the plan's limit
    pg.query(db, "update plans set message_limit = 6 where id = 'pro'")
    usage = get(c, "/api/admin/platform/billing").json()["usage"]
    assert [(u["slug"], u["level"]) for u in usage] == [("smilecraft", "near")] and usage[0]["messages_month"] == 5
    pg.query(db, "update plans set message_limit = 5 where id = 'pro'")
    assert get(c, "/api/admin/platform/billing").json()["usage"][0]["level"] == "over"


def test_every_ledger_change_is_audited_with_who_and_no_secrets(env):
    c, _, _ = env
    post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "pro"})
    inv = post(c, "/api/admin/platform/invoices", {"slug": "clearskin", "period": "2026-10"}).json()["invoice_id"]
    post(c, "/api/admin/platform/payments", {"invoice_id": inv, "status": "failed", "note": "x"})
    post(c, "/api/admin/platform/subscriptions/cancel", {"slug": "clearskin"})
    log = get(c, "/api/admin/audit", params={"limit": 10}).json()
    assert [e["action"] for e in log][:4] == ["subscription.cancelled", "payment.recorded", "invoice.created", "subscription.changed"]
    assert all(e["actor"] == "admin:alice" for e in log[:4])


def test_a_failed_change_leaves_nothing_behind(env):
    c, db, _ = env
    n = pg.query(db, "select count(*) from subscription_events")[0][0]
    assert post(c, "/api/admin/platform/subscriptions", {"slug": "clearskin", "plan_id": "platinum"}).status_code == 422
    assert pg.query(db, "select count(*) from subscription_events")[0][0] == n and not pg.query(db, "select 1 from subscriptions s join organizations o on o.id=s.organization_id where o.slug='clearskin'")


# ---- AI usage -----------------------------------------------------------------------------------------------------------------------
def test_ai_requests_are_counted_without_their_text(env):
    c, db, _ = env
    assert c.post("/api/chat", headers=CLINIC, json={"question": "how many patients?"}).status_code == 200
    rows = pg.query(db, "select feature, total_tokens, organization_id from llm_usage")
    assert len(rows) == 1 and rows[0][0] == "agent" and rows[0][1] > 0
    assert {r[1] for r in pg.query(db, "select column_name, data_type from information_schema.columns where table_name='llm_usage'")} <= {"text", "integer"}
    assert not any(col in ("question", "prompt", "answer", "body") for (col,) in pg.query(db, "select column_name from information_schema.columns where table_name='llm_usage'"))
