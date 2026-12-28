"""Platform-admin operations on master data. Every change is one transaction with a platform audit row.

A platform admin manages categories, master treatments and which category a clinic belongs to. It has no access to any
clinic's patients, visits or messages: nothing here reads or writes them.
"""
import re
import uuid
from datetime import date, timedelta

from retainiq.data import db
from retainiq.data.platform_views import PLATFORM_VIEWS
from retainiq.transactions import catalog
from retainiq.transactions.service import CommandService, DomainError


SECRET_KEYS = {"temp_password", "password"}      # never written to the audit trail
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
INVOICE_DUE_DAYS = 14
_COUNTED = ("active", "past_due")                # subscription statuses that count towards MRR


class PlatformService:
    def __init__(self, commands: CommandService, users=None):
        self.cmd = commands
        self.users = users          # UserService: used to create a clinic's first owner in the same transaction

    def _run(self, actor: str, action: str, target: str, fn, detail=None):
        c = self.cmd._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, "platform")          # master data and clinic creation are global: one at a time
            result = fn(c)
            shown = {k: v for k, v in (result if isinstance(result, dict) else {}).items() if k not in SECRET_KEYS}
            catalog.record_platform_audit(c, actor, action, target, {**(detail or {}), **shown})
            c.execute("COMMIT")
            return result
        except catalog.AlreadyExists as e:
            c.execute("ROLLBACK")
            raise DomainError(409, str(e))
        except ValueError as e:
            c.execute("ROLLBACK")
            raise DomainError(422, str(e))
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    def overview(self) -> dict:
        c = self.cmd._connect()
        try:
            return catalog.overview(c)
        finally:
            c.close()

    def add_category(self, actor: str, key: str, label: str) -> dict:
        return self._run(actor, "category.added", key, lambda c: (catalog.add_category(c, key, label), {"label": label})[1])

    def add_master(self, actor: str, category: str, name: str) -> dict:
        return self._run(actor, "master_treatment.added", f"{category}/{name}",
                         lambda c: {"clinics_updated": catalog.add_master(c, category, name)})

    def rename_master(self, actor: str, category: str, name: str, new_name: str) -> dict:
        """One UPDATE per clinic entry: episodes reference treatments by id, so nothing else needs rewriting."""
        return self._run(actor, "master_treatment.renamed", f"{category}/{name}", lambda c: catalog.rename_master(c, category, name, new_name))

    def retire_master(self, actor: str, category: str, name: str) -> dict:
        def op(c):
            if not catalog.retire_master(c, category, name):
                raise ValueError("nothing to retire: unknown or already retired")
            return {}
        return self._run(actor, "master_treatment.retired", f"{category}/{name}", op)

    def create_clinic(self, actor: str, slug: str, name: str, category: str, owner_email: str, owner_name: str, *,
                      timezone: str = "Asia/Kolkata", currency: str = "INR", owner_password: str | None = None, then=None) -> dict:
        """Onboard a clinic and its first owner atomically. The clinic is usable immediately (no restart).
        `then(c, organization_id)` runs in the same transaction."""
        def op(c):
            org = catalog.create_clinic(c, slug, name, category, timezone=timezone, currency=currency)
            owner = self.users.add_clinic_user(c, slug.strip().lower(), owner_email, owner_name, "owner", owner_password)
            if then:
                then(c, org)
            return {"organization_id": org, "slug": slug.strip().lower(), "name": " ".join(name.split()), "category": category,
                    "owner_email": owner["email"], "temp_password": owner["temp_password"], "existing_account": owner["existing_account"]}
        out = self._run(actor, "clinic.created", slug.strip().lower(), op)
        self.cmd.tenants[out["slug"]] = out.pop("organization_id")      # visible to every service straight away
        return out

    def set_clinic_category(self, actor: str, slug: str, category: str) -> dict:
        org = self.cmd.tenants.get(slug)
        if org is None:
            raise DomainError(404, "Unknown clinic.")
        def op(c):
            (before,) = c.execute("SELECT category FROM clinic_settings WHERE organization_id = ?", (org,)).fetchone()
            catalog.set_category(c, org, category)
            return {"from": before, "to": category}
        return self._run(actor, "clinic.category_changed", slug, op)

    def audit(self, limit: int = 50) -> list[dict]:
        import json
        c = self.cmd._connect()
        try:
            return [{"at": at, "actor": actor, "action": action, "target": target, "detail": json.loads(d) if d else {}}
                    for at, actor, action, target, d in c.execute(
                        "SELECT created_at, actor, action, target, detail_json FROM agent_platform_audit "
                        "ORDER BY created_at DESC, seq DESC LIMIT ?", (max(1, min(limit, 200)),))]
        finally:
            c.close()


    # ---- the platform panel: reads go through the aggregate views as the NOLOGIN role rq_platform ----------------------------------
    def _view(self, name: str, where: str = "", params: tuple = (), order: str = "") -> list[dict]:
        """Rows of a platform view. The query runs as rq_platform in a read-only transaction: it can see these views and nothing else."""
        cols = list(PLATFORM_VIEWS[name]["columns"])
        c = self.cmd._connect()
        try:
            c.execute("BEGIN READ ONLY")
            c.execute("SET LOCAL ROLE rq_platform")
            c.execute("SELECT set_config('rq.as_of', ?, true)", (self.cmd.today().isoformat(),))
            rows = c.execute(f"SELECT {', '.join(cols)} FROM {name} {where} {order}", params).fetchall()
        finally:
            c.close()       # rolls back: the role and settings vanish with the transaction
        return [dict(zip(cols, r)) for r in rows]

    def plans(self) -> list[dict]:
        c = self.cmd._connect()
        try:
            return [{"plan_id": i, "name": n, "tier": t, "monthly_price_paise": p, "message_limit": m}
                    for i, n, t, p, m in c.execute("SELECT id, name, tier, monthly_price_paise, message_limit FROM plans WHERE active = 1 "
                                                   "ORDER BY monthly_price_paise").fetchall()]
        finally:
            c.close()

    def platform_overview(self) -> dict:
        return {
            "summary": self._view("platform_summary_v1")[0], "delivery": self._view("platform_delivery_v1", order="ORDER BY channel"),
            "latency": self._view("platform_latency_v1", order="ORDER BY provider"), "llm": self._view("platform_llm_usage_v1", order="ORDER BY month DESC, feature"),
            "classifier": self._view("platform_classifier_v1")[0], "plans": self.plans(),
        }

    def platform_tenants(self, tier: str | None = None, status: str | None = None, q: str | None = None) -> list[dict]:
        where, params = ["org_status = 'active'"], []
        if tier:
            where.append("tier = ?"); params.append(tier)
        if status:
            where.append("display_status = ?"); params.append(status)
        if q:
            esc = q.strip().lower()[:60].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")      # a typed % or _ is a character, not a wildcard
            where.append("(lower(name) LIKE ? ESCAPE '\\' OR slug LIKE ? ESCAPE '\\')"); params += ["%" + esc + "%"] * 2
        return self._view("platform_tenants_v1", "WHERE " + " AND ".join(where), tuple(params), "ORDER BY name")

    def platform_billing(self) -> dict:
        c = self.cmd._connect()
        try:
            invoices = [{"invoice_id": i, "slug": sl, "name": n, "period": per, "amount_paise": a, "status": st, "due_on": due}
                        for i, sl, n, per, a, st, due in c.execute(
                            "SELECT i.id, o.slug, o.name, i.period, i.amount_paise, i.status, i.due_on FROM invoices i JOIN organizations o ON o.id = i.organization_id "
                            "ORDER BY i.due_on DESC, o.name LIMIT 30").fetchall()]
        finally:
            c.close()
        today = self.cmd.today().isoformat()
        for inv in invoices:
            inv["overdue"] = inv["status"] == "open" and inv["due_on"] < today
        return {"failed_payments": self._view("platform_payments_v1", order="ORDER BY next_followup_on NULLS FIRST, name"),
                "usage": self._view("platform_usage_limits_v1", "WHERE level <> 'ok'", order="ORDER BY usage_pct DESC"), "invoices": invoices}

    # ---- the billing ledger (internal; every change is audited) --------------------------------------------------------------------
    def _org(self, slug: str) -> str:
        org = self.cmd.tenants.get(slug)
        if org is None:
            raise DomainError(404, "Unknown clinic.")
        return org

    def assign_plan(self, actor: str, slug: str, plan_id: str, status: str = "active", trial_days: int | None = None) -> dict:
        """Start, change or reactivate a clinic's subscription. MRR movement is recorded as an event with its amount."""
        org = self._org(slug)
        if status not in ("trial", "active"):
            raise DomainError(422, "A subscription starts as a trial or as active.")

        def op(c):
            plan = c.execute("SELECT monthly_price_paise FROM plans WHERE id = ? AND active = 1", (plan_id,)).fetchone()
            if not plan:
                raise ValueError("unknown plan")
            new_price = plan[0] if status == "active" else 0
            old = c.execute("SELECT s.plan_id, s.status, p.monthly_price_paise FROM subscriptions s JOIN plans p ON p.id = s.plan_id "
                            "WHERE s.organization_id = ?", (org,)).fetchone()
            now = _iso_now()
            trial_ends = (self.cmd.today() + timedelta(days=trial_days or 14)).isoformat() if status == "trial" else None
            if not old:
                kind, delta, frm = "started", new_price, None
                c.execute("INSERT INTO subscriptions (organization_id, plan_id, status, started_at, trial_ends_at) VALUES (?, ?, ?, ?, ?)",
                          (org, plan_id, status, now, trial_ends))
            else:
                old_plan, old_status, old_price = old
                old_counted = old_price if old_status in _COUNTED else 0
                delta = new_price - old_counted
                if old_status == "cancelled":
                    kind = "reactivated"
                elif plan_id != old_plan and new_price > old_counted:
                    kind = "upgraded"
                elif plan_id != old_plan and new_price < old_counted:
                    kind = "downgraded"
                elif old_status == "trial" and status == "active":
                    kind = "started"
                else:
                    raise DomainError(409, "That is already this clinic's plan and status.")
                frm = old_plan
                c.execute("UPDATE subscriptions SET plan_id = ?, status = ?, trial_ends_at = ?, cancelled_at = NULL, updated_at = ? WHERE organization_id = ?",
                          (plan_id, status, trial_ends, now, org))
            c.execute("INSERT INTO subscription_events (id, organization_id, kind, from_plan_id, to_plan_id, mrr_delta_paise, occurred_at, recorded_by) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (str(uuid.uuid4()), org, kind, frm, plan_id, delta, now, actor))
            return {"kind": kind, "plan": plan_id, "status": status, "mrr_delta_paise": delta}
        return self._run(actor, "subscription.changed", slug, op)

    def cancel_subscription(self, actor: str, slug: str) -> dict:
        org = self._org(slug)

        def op(c):
            row = c.execute("SELECT s.plan_id, s.status, p.monthly_price_paise FROM subscriptions s JOIN plans p ON p.id = s.plan_id WHERE s.organization_id = ?", (org,)).fetchone()
            if not row:
                raise DomainError(404, "This clinic has no subscription.")
            if row[1] == "cancelled":
                raise DomainError(409, "Already cancelled.")
            now = _iso_now()
            delta = -(row[2] if row[1] in _COUNTED else 0)
            c.execute("UPDATE subscriptions SET status = 'cancelled', cancelled_at = ?, updated_at = ? WHERE organization_id = ?", (now, now, org))
            c.execute("INSERT INTO subscription_events (id, organization_id, kind, from_plan_id, to_plan_id, mrr_delta_paise, occurred_at, recorded_by) "
                      "VALUES (?, ?, 'cancelled', ?, NULL, ?, ?, ?)", (str(uuid.uuid4()), org, row[0], delta, now, actor))
            return {"mrr_delta_paise": delta}
        return self._run(actor, "subscription.cancelled", slug, op)

    def create_invoice(self, actor: str, slug: str, period: str, *, amount_paise: int | None = None, due_on: str | None = None) -> dict:
        org = self._org(slug)
        if not PERIOD_RE.match(period or ""):
            raise DomainError(422, "The period is a month like 2026-10.", errors={"period": "use YYYY-MM"})
        due = _date_or_default(due_on, self.cmd.today() + timedelta(days=INVOICE_DUE_DAYS), "due_on")

        def op(c):
            plan = c.execute("SELECT p.monthly_price_paise FROM subscriptions s JOIN plans p ON p.id = s.plan_id WHERE s.organization_id = ?", (org,)).fetchone()
            if not plan:
                raise DomainError(409, "This clinic has no plan to invoice.")
            if c.execute("SELECT 1 FROM invoices WHERE organization_id = ? AND period = ?", (org, period)).fetchone():
                raise DomainError(409, f"{period} is already invoiced for this clinic.", errors={"period": "already invoiced"})
            amount = plan[0] if amount_paise is None else amount_paise
            iid = str(uuid.uuid4())
            c.execute("INSERT INTO invoices (id, organization_id, period, amount_paise, due_on) VALUES (?, ?, ?, ?, ?)", (iid, org, period, amount, due))
            return {"invoice_id": iid, "period": period, "amount_paise": amount, "due_on": due}
        return self._run(actor, "invoice.created", slug, op)

    def record_payment(self, actor: str, invoice_id: str, status: str, *, note: str | None = None, next_followup_on: str | None = None,
                       external_ref: str | None = None, amount_paise: int | None = None) -> dict:
        if status not in ("paid", "failed", "pending"):
            raise DomainError(422, "A payment is paid, failed or pending.")
        follow = _date_or_default(next_followup_on, None, "next_followup_on") if next_followup_on else None

        def op(c):
            inv = c.execute("SELECT organization_id, amount_paise, status FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
            if not inv:
                raise DomainError(404, "Unknown invoice.")
            org, inv_amount, inv_status = inv
            if inv_status != "open":
                raise DomainError(409, f"This invoice is already {inv_status}.")
            amount = inv_amount if amount_paise is None else amount_paise
            if status == "paid" and amount < inv_amount:
                raise DomainError(422, "A part payment is recorded as pending; mark the invoice paid when the full amount is in.", errors={"amount_paise": "less than the invoice"})
            c.execute("INSERT INTO payments (id, organization_id, invoice_id, amount_paise, status, external_ref, note, next_followup_on, recorded_by) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (str(uuid.uuid4()), org, invoice_id, amount, status, (external_ref or None), (note or None), follow, actor))
            sub = None
            if status == "paid":
                c.execute("UPDATE invoices SET status = 'paid' WHERE id = ?", (invoice_id,))
                still = c.execute("SELECT 1 FROM invoices WHERE organization_id = ? AND status = 'open' AND due_on < ?", (org, self.cmd.today().isoformat())).fetchone()
                if not still and c.execute("UPDATE subscriptions SET status = 'active', updated_at = ? WHERE organization_id = ? AND status = 'past_due'", (_iso_now(), org)).rowcount:
                    sub = "active"
            elif status == "failed":
                if c.execute("UPDATE subscriptions SET status = 'past_due', updated_at = ? WHERE organization_id = ? AND status = 'active'", (_iso_now(), org)).rowcount:
                    sub = "past_due"
            return {"invoice_id": invoice_id, "payment_status": status, "subscription_status": sub}
        return self._run(actor, "payment.recorded", invoice_id, op)


def _iso_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _date_or_default(value: str | None, default: date | None, field: str) -> str:
    if not value:
        return default.isoformat() if default else ""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise DomainError(422, "Use a date like 2026-10-31.", errors={field: "use YYYY-MM-DD"})
