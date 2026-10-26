"""Preview, commit and undo of a data import, per clinic.

Preview and commit run the SAME planner. The preview returns a hash of the plan; commit re-reads the files, rebuilds the plan
inside its write transaction and refuses unless the hash is unchanged, so what is saved is exactly what was reviewed (and a
change in the clinic's data in between forces a new preview). Nothing from the files is kept on the server: a batch stores
file names and sha256 only.
"""
import base64
import binascii
import hashlib
import threading
from datetime import date
from typing import Callable

from shared.retainiq_data import db
from sidequest_agent.imports import executor, parsing
from sidequest_agent.imports.planner import FILES, build_plan
from sidequest_agent.transactions.service import CommandService, DomainError

PROBLEMS_SHOWN = 200
TEMPLATES = {
    "patients": ("patients.csv", "external_id,name,phone,email,date_of_birth,preferred_channel,consent,consent_date,consent_source,notes,created_date\n"
                 "P-1001,Asha Verma,98765 43210,asha@example.com,1988-04-12,whatsapp,granted,2024-03-02,intake_form,Prefers morning appointments,2024-03-02\n"
                 "P-1002,Rahul Nair,+91 91234 56789,,15/08/1975,sms,,,,,01/06/2023\n"),
    "treatments": ("treatments.csv", "external_id,patient_external_id,treatment,status,start_date,end_date,source,notes\n"
                   "T-2001,P-1001,Root canal,completed,2024-03-02,2024-05-20,walk_in,\n"
                   "T-2002,P-1002,Braces,active,2023-06-01,,referral,Monthly adjustment\n"),
    "visits": ("visits.csv", "external_id,treatment_external_id,date,time,status,amount,notes\n"
               "V-3001,T-2001,2024-03-02,10:30,completed,2500,First sitting\n"
               "V-3002,T-2002,2023-06-15,16:00,completed,\"1,200.50\",\n"),
}


class ImportService:
    def __init__(self, commands: CommandService, today: Callable[[], date] | None = None):
        self.cmd, self._today = commands, today
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def today(self) -> date:
        return (self._today or self.cmd.today)()

    def _lock(self, org: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(org, threading.Lock())

    # ---- inputs ------------------------------------------------------------------------------------------------
    @staticmethod
    def decode_files(payload: dict[str, str | None]) -> tuple[dict[str, bytes | None], list[dict]]:
        files, meta = {}, []
        for kind in FILES:
            b64 = (payload or {}).get(kind)
            if b64 is None:                   # not provided; an empty string is an empty FILE and is reported as such
                files[kind] = None
                continue
            try:
                raw = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise DomainError(422, f"The {kind} file could not be read.")
            if len(raw) > parsing.MAX_BYTES:
                raise DomainError(413, f"The {kind} file is larger than {parsing.MAX_BYTES // 1_000_000} MB.")
            files[kind] = raw
            meta.append({"kind": kind, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        return files, meta

    @staticmethod
    def _names(payload: dict | None) -> dict:
        out = {}
        for kind in FILES:
            n = ((payload or {}).get(kind) or "")[:100]
            out[kind] = "".join(ch for ch in n.replace("\\", "/").split("/")[-1] if ch.isprintable())
        return out

    # ---- preview -----------------------------------------------------------------------------------------------
    def preview(self, slug: str, payload: dict, options: dict) -> dict:
        org = self.cmd.tenants[slug]
        files, _ = self.decode_files(payload)
        c = self.cmd._connect()
        try:
            plan = build_plan(c, org, files, options, self.today())
        finally:
            c.close()
        return self.report(plan)

    @staticmethod
    def report(plan) -> dict:
        errors, warnings = plan.errors, [p for p in plan.problems if p.severity == "warning"]
        will_create = len(plan.patients) + len(plan.episodes) + len(plan.visits) + len(plan.new_treatments)
        s = dict(plan.stats)
        return {
            "hash": plan.digest(), "can_commit": not errors and will_create > 0,
            "nothing_new": not errors and will_create == 0 and not plan.matched,
            "summary": s, "new_treatments": plan.new_treatments, "unknown_treatments": plan.unknown_treatments,
            "problem_counts": {"error": len(errors), "warning": len(warnings)},
            "problems": [p.as_dict() for p in (errors + warnings)[:PROBLEMS_SHOWN]],
            "problems_truncated": max(0, len(errors) + len(warnings) - PROBLEMS_SHOWN),
        }

    # ---- commit ------------------------------------------------------------------------------------------------
    def commit(self, slug: str, payload: dict, options: dict, expected_hash: str, *, user_id: str | None, actor: str,
               names: dict | None = None) -> dict:
        org = self.cmd.tenants[slug]
        files, meta = self.decode_files(payload)
        names = self._names(names)
        for m in meta:
            m["name"] = names.get(m["kind"]) or f"{m['kind']}.csv"
        lock = self._lock(org)
        if not lock.acquire(blocking=False):
            raise DomainError(409, "Another import for this clinic is running. Try again in a moment.")
        c = self.cmd._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)             # across processes too: the threading lock above only covers this one
            plan = build_plan(c, org, files, options, self.today())
            if plan.errors:
                raise DomainError(422, "The files still have errors. Run a preview and fix them first.")
            if plan.digest() != expected_hash:
                raise DomainError(409, "The files or the clinic's data changed since the preview. Please preview again before importing.")
            if not (plan.patients or plan.episodes or plan.visits or plan.new_treatments):
                raise DomainError(422, "Nothing new to import: everything in the files is already in the clinic.")
            out = executor.commit_plan(c, org, plan, user_id=user_id, files_meta=meta, actor=actor)
            c.execute("COMMIT")
            return out
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
            lock.release()

    # ---- undo / history ----------------------------------------------------------------------------------------------
    def undo(self, slug: str, batch_id: str, *, user_id: str | None, actor: str) -> dict:
        org = self.cmd.tenants[slug]
        lock = self._lock(org)
        if not lock.acquire(blocking=False):
            raise DomainError(409, "Another import for this clinic is running. Try again in a moment.")
        c = self.cmd._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)
            out = executor.undo_batch(c, org, batch_id, user_id=user_id, actor=actor)
            c.execute("COMMIT")
            return out
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
            lock.release()

    def batches(self, slug: str, limit: int = 20) -> list[dict]:
        org = self.cmd.tenants[slug]
        import json
        c = self.cmd._connect()
        try:
            out = []
            for bid, uid, status, summary, files, created, undone in c.execute(
                    "SELECT b.id, COALESCE(u.full_name, 'command line'), b.status, b.summary_json, b.files_json, b.created_at, b.undone_at "
                    "FROM import_batches b LEFT JOIN users u ON u.id = b.user_id WHERE b.organization_id = ? ORDER BY b.created_at DESC, b.seq DESC LIMIT ?",
                    (org, max(1, min(limit, 100)))):
                s = json.loads(summary)
                blockers = executor.find_blockers(c, org, bid) if status == "committed" else {}
                out.append({"batch_id": bid, "by": uid, "status": status, "created_at": created, "undone_at": undone,
                            "files": [f.get("name") or f["kind"] for f in json.loads(files)],
                            "counts": {"patients": s.get("patients_new", 0), "treatments": s.get("episodes_new", 0), "visits": s.get("visits_new", 0)},
                            "can_undo": status == "committed" and not blockers, "blockers": blockers})
            return out
        finally:
            c.execute("DROP TABLE IF EXISTS temp._undo")
            c.close()

    @staticmethod
    def template(kind: str) -> tuple[str, str]:
        if kind not in TEMPLATES:
            raise DomainError(404, "Unknown template.")
        return TEMPLATES[kind]
