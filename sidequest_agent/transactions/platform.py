"""Platform-admin operations on master data. Every change is one transaction with a platform audit row.

A platform admin manages categories, master treatments and which category a clinic belongs to. It has no access to any
clinic's patients, visits or messages: nothing here reads or writes them.
"""
from shared.retainiq_data import db
from sidequest_agent.transactions import catalog
from sidequest_agent.transactions.service import CommandService, DomainError


SECRET_KEYS = {"temp_password", "password"}      # never written to the audit trail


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
                      timezone: str = "Asia/Kolkata", currency: str = "INR", owner_password: str | None = None) -> dict:
        """Onboard a clinic and its first owner atomically. The clinic is usable immediately (no restart)."""
        def op(c):
            org = catalog.create_clinic(c, slug, name, category, timezone=timezone, currency=currency)
            owner = self.users.add_clinic_user(c, slug.strip().lower(), owner_email, owner_name, "owner", owner_password)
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
