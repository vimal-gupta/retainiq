"""Platform admin commands for treatment master data (clinic staff cannot change it).

  uv run python -m sidequest_agent.admin list
  uv run python -m sidequest_agent.admin load-master [--file treatment_master.json]
  uv run python -m sidequest_agent.admin add-master dental "Night guard"
  uv run python -m sidequest_agent.admin retire-master dental "Night guard"
  uv run python -m sidequest_agent.admin rename-master dental "Night guard" "Occlusal guard"
  uv run python -m sidequest_agent.admin set-category smilecraft dental

  uv run python -m sidequest_agent.admin create-clinic --slug brightsmile --name "Bright Smile" --category dental \\
      --owner-email owner@brightsmile.example --owner-name "Owner Name" [--timezone Asia/Kolkata] [--currency INR]
  uv run python -m sidequest_agent.admin create-user --clinic smilecraft --email you@example.com --name "You" --role owner
  uv run python -m sidequest_agent.admin create-platform-admin --email root@example.com --name "Root"
  uv run python -m sidequest_agent.admin import-data --clinic bright-smile --patients p.csv --treatments t.csv --visits v.csv [--dry-run] [--create-missing-treatments]
  uv run python -m sidequest_agent.admin list-imports --clinic bright-smile
  uv run python -m sidequest_agent.admin undo-import --clinic bright-smile --batch <id>
  uv run python -m sidequest_agent.admin set-password --email you@example.com
  uv run python -m sidequest_agent.admin list-users [--clinic smilecraft]

Accounts get a one-time temporary password (printed here, never stored in clear) that must be changed at first sign-in.
Use --db to point at another database (a PostgreSQL connection string; the default is $DATABASE_URL). Changes apply to clinics immediately; the web app also reloads the seed file on start.
"""
import argparse
import sys
from pathlib import Path

from shared.retainiq_data import db as pg
from shared.retainiq_data import master_data
from sidequest_agent.auth.service import AuthService
from sidequest_agent.auth.users import UserService
from sidequest_agent.transactions import CommandService, DomainError, catalog
from sidequest_agent.transactions.platform import PlatformService
from sidequest_agent.transactions.tenants import TenantRegistry


ACTOR = "cli"


def _connect(dsn: str) -> pg.Conn:
    return pg.connect(dsn)          # autocommit: explicit BEGIN/COMMIT below


def _tenants(c) -> dict[str, str]:
    return dict(c.execute("SELECT slug, id FROM organizations"))


def _imports(args, out) -> int:
    import base64
    import json as _json

    from sidequest_agent.imports.service import ImportService
    tenants = TenantRegistry(args.db)
    if args.clinic not in tenants:
        raise ValueError(f"unknown clinic {args.clinic!r}")
    svc = ImportService(CommandService(args.db, tenants))
    if args.cmd == "list-imports":
        for b in svc.batches(args.clinic):
            c = b["counts"]
            out(f"  {b['batch_id']}  {b['status']:9} {b['created_at'][:19]}  by {b['by']}: {c['patients']} patients, {c['treatments']} treatments, "
                f"{c['visits']} visits  {'(can be undone)' if b['can_undo'] else ''}")
        return 0
    if args.cmd == "undo-import":
        try:
            r = svc.undo(args.clinic, args.batch, user_id=None, actor="cli")
        except DomainError as e:
            raise ValueError(e.message) from e
        out(f"undone: removed {r['removed']}")
        return 0
    payload, names = {}, {}
    for kind in ("patients", "treatments", "visits"):
        path = getattr(args, kind)
        if path:
            with open(path, "rb") as fh:
                payload[kind] = base64.b64encode(fh.read()).decode()
            names[kind] = Path(path).name
    options = {"create_missing_treatments": args.create_missing_treatments}
    try:
        rep = svc.preview(args.clinic, payload, options)
    except DomainError as e:
        raise ValueError(e.message) from e
    s = rep["summary"]
    out(f"patients:   {s['patients_new']} new, {s['patients_already_imported']} already imported, {s['patients_matched_existing']} matched an existing patient")
    out(f"treatments: {s['episodes_new']} new, {s['episodes_already_imported']} already imported" + (f"; adding to the clinic's list: {', '.join(rep['new_treatments'])}" if rep["new_treatments"] else ""))
    out(f"visits:     {s['visits_new']} new, {s['visits_already_imported']} already imported; revenue Rs {s['revenue_paise'] / 100:,.2f}")
    out(f"consent:    {s['consent_granted']} granted (with evidence), {s['consent_revoked']} revoked, {s['consent_unknown']} unknown"
        + (f", {s['consent_downgraded']} 'granted' without evidence imported as unknown" if s["consent_downgraded"] else ""))
    pc = rep["problem_counts"]
    out(f"problems:   {pc['error']} errors, {pc['warning']} warnings")
    for p in rep["problems"][:30]:
        out(f"  [{p['severity']}] {p['file']} line {p['line'] or '-'} {p['field'] or ''}: {p['message']}")
    if rep["problems_truncated"] or len(rep["problems"]) > 30:
        out(f"  ... and {rep['problems_truncated'] + max(0, len(rep['problems']) - 30)} more")
    if rep["unknown_treatments"]:
        out("unknown treatments (add them in Settings or pass --create-missing-treatments): " + ", ".join(f"{n} x{c}" for n, c in rep["unknown_treatments"].items()))
    if pc["error"]:
        out("nothing was imported: fix the errors above and run again")
        return 1
    if args.dry_run:
        out("dry run: nothing was saved")
        return 0
    if not rep["can_commit"]:
        out("nothing new to import")
        return 0
    try:
        r = svc.commit(args.clinic, payload, options, rep["hash"], user_id=None, actor="cli", names=names)
    except DomainError as e:
        raise ValueError(e.message) from e
    out(f"imported. batch {r['batch_id']} (undo with: undo-import --clinic {args.clinic} --batch {r['batch_id']})")
    return 0


def run(argv: list[str] | None = None, out=print) -> int:
    ap = argparse.ArgumentParser(prog="sidequest_agent.admin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=pg.default_dsn(), help="PostgreSQL connection string (default: $DATABASE_URL, as the web app uses)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("load-master"); p.add_argument("--file", default=None)
    for name in ("add-master", "retire-master"):
        p = sub.add_parser(name); p.add_argument("category"); p.add_argument("treatment")
    p = sub.add_parser("create-clinic"); p.add_argument("--slug", required=True); p.add_argument("--name", required=True)
    p.add_argument("--category", required=True); p.add_argument("--owner-email", required=True); p.add_argument("--owner-name", required=True)
    p.add_argument("--timezone", default="Asia/Kolkata"); p.add_argument("--currency", default="INR"); p.add_argument("--password", default=None)
    p = sub.add_parser("import-data"); p.add_argument("--clinic", required=True)
    for f in ("patients", "treatments", "visits"):
        p.add_argument(f"--{f}", default=None, help=f"CSV of {f}")
    p.add_argument("--dry-run", action="store_true"); p.add_argument("--create-missing-treatments", action="store_true")
    p = sub.add_parser("list-imports"); p.add_argument("--clinic", required=True)
    p = sub.add_parser("undo-import"); p.add_argument("--clinic", required=True); p.add_argument("--batch", required=True)
    p = sub.add_parser("create-user"); p.add_argument("--clinic", required=True); p.add_argument("--email", required=True)
    p.add_argument("--name", required=True); p.add_argument("--role", required=True, choices=["owner", "admin", "clinician", "staff"])
    p.add_argument("--password", default=None, help="optional; otherwise a random temporary password is generated")
    p = sub.add_parser("create-platform-admin"); p.add_argument("--email", required=True); p.add_argument("--name", required=True)
    p.add_argument("--password", default=None)
    p = sub.add_parser("set-password"); p.add_argument("--email", required=True); p.add_argument("--password", default=None)
    p = sub.add_parser("list-users"); p.add_argument("--clinic", default=None)
    p = sub.add_parser("rename-master"); p.add_argument("category"); p.add_argument("old"); p.add_argument("new")
    p = sub.add_parser("set-category"); p.add_argument("clinic"); p.add_argument("category")
    args = ap.parse_args(argv)

    c = _connect(args.db)
    try:
        # Schema + master-data load run first and outside the command's own transaction. A brand-new database is fine:
        # the schema is created here, so the first account can be created on an empty server.
        master_data.apply_schema(c)
        catalog.ensure(c, _tenants(c), catalog.load_seed(args.file if args.cmd == "load-master" else None))
        if args.cmd in ("import-data", "list-imports", "undo-import"):
            return _imports(args, out)
        if args.cmd == "create-clinic":
            users = UserService(AuthService(args.db))
            plat = PlatformService(CommandService(args.db, TenantRegistry(args.db)), users)
            try:
                r = plat.create_clinic("cli", args.slug, args.name, args.category, args.owner_email, args.owner_name,
                                       timezone=args.timezone, currency=args.currency, owner_password=args.password)
            except DomainError as e:
                raise ValueError(e.message) from e
            out(f"created clinic {r['slug']} ({r['name']}, {r['category']}) with owner {r['owner_email']}")
            if r["temp_password"] and not args.password:
                out(f"temporary password (shown once, must be changed at first sign-in): {r['temp_password']}")
            elif r["temp_password"] is None:
                out("the owner already had an account: their password was left unchanged")
            return 0
        if args.cmd in ("create-user", "create-platform-admin", "set-password", "list-users"):
            users = UserService(AuthService(args.db))
            if args.cmd == "create-user":
                r = users.bootstrap_clinic_user(args.clinic, args.email, args.name, args.role, args.password)
                out(f"created {r['email']} as {args.role} of {args.clinic}")
            elif args.cmd == "create-platform-admin":
                r = users.bootstrap_platform_admin(args.email, args.name, args.password)
                out(f"created platform administrator {r['email']}")
            elif args.cmd == "set-password":
                r = users.set_password_for(args.email, args.password)
                out(f"password reset for {r['email']}; all their sessions were signed out")
            else:
                where, params = ("WHERE o.slug = ?", (args.clinic,)) if args.clinic else ("", ())
                for email, name, role, status, slug in c.execute(
                        "SELECT u.email, u.full_name, m.role, m.status, o.slug FROM organization_members m JOIN users u ON u.id = m.user_id "
                        f"JOIN organizations o ON o.id = m.organization_id {where} ORDER BY o.slug, m.role, u.email", params):
                    out(f"  {slug:12} {role:10} {status:9} {email}  ({name})")
                for (email,) in c.execute("SELECT u.email FROM platform_admins p JOIN users u ON u.id = p.user_id ORDER BY u.email"):
                    out(f"  {'(platform)':12} {'admin':10} {'active':9} {email}")
                return 0
            if r.get("temp_password") and not args.password:
                out(f"temporary password (shown once, must be changed at first sign-in): {r['temp_password']}")
            elif r.get("temp_password") is None and args.cmd != "set-password":
                out("this person already had an account: their password was left unchanged")
            return 0
        c.execute("BEGIN")
        try:
            if args.cmd == "load-master":
                catalog.record_platform_audit(c, ACTOR, "master_data.loaded", args.file or "seed file")
                out("master data loaded and clinics synced")
            elif args.cmd == "list":
                for key, label, n_master, n_clinics in c.execute(
                        "SELECT k.key, k.label, (SELECT COUNT(*) FROM master_treatments m WHERE m.category = k.key AND m.active = 1), "
                        "(SELECT COUNT(*) FROM clinic_settings s WHERE s.category = k.key) FROM treatment_categories k ORDER BY k.key"):
                    out(f"{key:14} {label:14} {n_master:3} master treatments, {n_clinics} clinic(s)")
                for slug, key, active in c.execute(
                        "SELECT o.slug, s.category, (SELECT COUNT(*) FROM clinic_treatments t WHERE t.organization_id = o.id AND t.active = 1) "
                        "FROM organizations o JOIN clinic_settings s ON s.organization_id = o.id ORDER BY o.slug"):
                    out(f"  clinic {slug:12} category={key:14} active treatments={active}")
            elif args.cmd == "add-master":
                n = catalog.add_master(c, args.category, args.treatment)
                catalog.record_platform_audit(c, ACTOR, "master_treatment.added", f"{args.category}/{args.treatment}", {"clinics_updated": n})
                out(f"added; offered to {n} clinic(s)")
            elif args.cmd == "retire-master":
                done = catalog.retire_master(c, args.category, args.treatment)
                if done:
                    catalog.record_platform_audit(c, ACTOR, "master_treatment.retired", f"{args.category}/{args.treatment}")
                out("retired (clinics keep their own entries)" if done else "nothing to retire")
            elif args.cmd == "rename-master":
                res = catalog.rename_master(c, args.category, args.old, args.new)
                catalog.record_platform_audit(c, ACTOR, "master_treatment.renamed", f"{args.category}/{args.old}", res)
                out(f"renamed to {res['to']!r}: {res['clinics_updated']} clinic(s) updated, {res['clinics_skipped']} skipped. "
                    "Update treatment_master.json too, or a reload will re-add the old name.")
            elif args.cmd == "set-category":
                org = _tenants(c).get(args.clinic)
                if org is None:
                    raise ValueError(f"unknown clinic {args.clinic!r}")
                catalog.set_category(c, org, args.category)
                catalog.record_platform_audit(c, ACTOR, "clinic.category_changed", args.clinic, {"to": args.category})
                out(f"{args.clinic} is now {args.category}; new category's treatments added, old entries kept")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    except (ValueError, OSError) as e:
        out(f"error: {e}")
        return 1
    finally:
        c.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())
