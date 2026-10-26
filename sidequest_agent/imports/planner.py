"""Turn the uploaded files plus the clinic's current data into a plan: what will be created, what is skipped and why, and
every problem with its line number. Nothing is written here, so the same code serves the preview and the commit.

Rules worth knowing
  * errors block the whole import (a visit whose treatment failed would otherwise be silently dropped); duplicates are
    not errors, they are skipped and reported
  * consent is never assumed: 'granted' needs a date and a source in the file, otherwise the patient is imported as
    'unknown' and a warning says so
  * the clinic's own ids ("external_id") link the three files and make a re-run idempotent
  * ids of new rows are derived from (clinic, kind, external_id), so the plan - and its hash - is reproducible
"""
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import date

from sidequest_agent.imports import rules
from sidequest_agent.imports.parsing import Problem, read_table
from sidequest_agent.transactions import catalog
from sidequest_agent.transactions.reminders import national_number

NAMESPACE = uuid.UUID("6f1a7a52-0c36-4b1e-9d0e-5f3c3f1f8a77")
PATIENT_COLUMNS = (("external_id", "name", "phone"),
                   ("email", "date_of_birth", "preferred_channel", "consent", "consent_date", "consent_source", "notes", "created_date"))
EPISODE_COLUMNS = (("external_id", "patient_external_id", "treatment", "status", "start_date"), ("end_date", "source", "notes"))
VISIT_COLUMNS = (("external_id", "treatment_external_id", "date", "status"), ("time", "amount", "notes"))
FILES = {"patients": PATIENT_COLUMNS, "treatments": EPISODE_COLUMNS, "visits": VISIT_COLUMNS}


def stable_id(org: str, kind: str, external_id: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{org}|{kind}|{external_id}"))


@dataclass
class Plan:
    patients: list = field(default_factory=list)
    episodes: list = field(default_factory=list)
    visits: list = field(default_factory=list)
    matched: list = field(default_factory=list)             # (external_id, existing patient id): history is attached to them
    new_treatments: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    unknown_treatments: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)

    @property
    def errors(self) -> list:
        return [p for p in self.problems if p.severity == "error"]

    def digest(self) -> str:
        body = {"p": self.patients, "e": self.episodes, "v": self.visits, "m": self.matched, "t": self.new_treatments, "o": self.options}
        return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def build_plan(c, org: str, files: dict[str, bytes | None], options: dict, today: date) -> Plan:
    plan = Plan(options={"create_missing_treatments": bool(options.get("create_missing_treatments"))})
    tables = {kind: read_table(kind, files.get(kind), *FILES[kind]) for kind in FILES}
    for t in tables.values():
        plan.problems.extend(t.problems)
    if all(files.get(k) is None for k in FILES):
        plan.problems.append(Problem("", None, None, "Choose at least one file to import."))
        return plan
    add = lambda f, line, fld, msg, sev="error": plan.problems.append(Problem(f, line, fld, msg, sev))   # noqa: E731

    # ---- what the clinic already has -------------------------------------------------------------------------------
    refs = {(k, e): (i, cr) for k, e, i, cr in c.execute("SELECT kind, external_id, entity_id, created FROM import_refs "
                                                         "WHERE organization_id = ? AND external_id IS NOT NULL", (org,))}
    existing = {}
    for pid, name, phone in c.execute("SELECT id, name, phone FROM patients WHERE organization_id = ? ORDER BY id", (org,)):
        existing.setdefault((" ".join((name or "").lower().split()), (national_number(phone) or "")), pid)
    treatments = {t["name"].lower(): t for t in catalog.get(c, org)["treatments"]}
    retired = {n for n, t in treatments.items() if not t["active"]}
    earlier_eps = {e: (i, st, sd) for e, i, st, sd in c.execute(
        "SELECT r.external_id, e.id, e.status, left(e.started_at, 10) FROM import_refs r JOIN treatment_episodes e ON e.id = r.entity_id "
        "WHERE r.organization_id = ? AND r.kind = 'episode'", (org,))}
    stats = plan.stats = {k: 0 for k in (
        "patients_new", "patients_already_imported", "patients_matched_existing", "episodes_new", "episodes_already_imported",
        "visits_new", "visits_already_imported", "consent_granted", "consent_revoked", "consent_unknown", "consent_downgraded", "revenue_paise")}
    stats["visit_first"] = stats["visit_last"] = None

    # ---- patients ---------------------------------------------------------------------------------------------------
    pmap, bad_patients, seen_ext, seen_key = {}, set(), {}, {}
    for row in tables["patients"].rows:
        line, errs, v = row["_line"], [], {}
        for fld, fn in (("external_id", lambda: rules.external_id(row["external_id"])),
                        ("name", lambda: rules.text(row["name"], field="name", min_len=2, max_len=100, required=True)),
                        ("phone", lambda: rules.phone(row["phone"])), ("email", lambda: rules.email(row.get("email", ""))),
                        ("date_of_birth", lambda: rules.date_of_birth(row.get("date_of_birth", ""), today)),
                        ("preferred_channel", lambda: rules.channel(row.get("preferred_channel", ""))),
                        ("notes", lambda: rules.note(row.get("notes", ""))),
                        ("created_date", lambda: rules.parse_date(row.get("created_date", ""), field="created_date"))):
            val, err = fn()
            v[fld] = val
            if err:
                errs.append((fld, err))
        if v["created_date"] and v["created_date"] > today:
            errs.append(("created_date", "created_date is in the future."))
        # consent: only what the file can evidence
        raw_c = (row.get("consent") or "").strip().lower()
        status, cdate, csrc = "unknown", None, None
        if raw_c not in ("", "unknown", "granted", "revoked"):
            errs.append(("consent", "consent must be granted, revoked or unknown (or empty)."))
        elif raw_c == "granted":
            d, _ = rules.parse_date(row.get("consent_date", ""), field="consent_date")
            s, _ = rules.consent_source(row.get("consent_source", ""))
            if d is None or s is None or d > today:
                add("patients", line, "consent", "consent is 'granted' but needs a valid consent_date and a consent_source. Imported as 'unknown'.", "warning")
                stats["consent_downgraded"] += 1
            else:
                status, cdate, csrc = "granted", d, s
        elif raw_c == "revoked":
            d, _ = rules.parse_date(row.get("consent_date", ""), field="consent_date")
            s, _ = rules.consent_source(row.get("consent_source", ""))
            status, cdate, csrc = "revoked", (d if d and d <= today else today), s or "import"
        ext = v["external_id"]
        if ext and ext in seen_ext:
            errs.append(("external_id", f"external_id '{ext}' is already used on line {seen_ext[ext]}."))
        key = (" ".join((v["name"] or "").lower().split()), (national_number(row["phone"]) or "")) if v["name"] and v["phone"] else None
        if key and key in seen_key and not errs:
            errs.append(("name", f"same name and phone as line {seen_key[key]}: this looks like a duplicate row."))
        if errs:
            for fld, msg in errs:
                add("patients", line, fld, msg)
            if ext:
                bad_patients.add(ext)
            continue
        seen_ext[ext], seen_key[key] = line, line
        if ("patient", ext) in refs:                                           # imported before: idempotent re-run
            pmap[ext] = refs[("patient", ext)][0]
            stats["patients_already_imported"] += 1
        elif key in existing:                                                  # the same person is already in the clinic
            pmap[ext] = existing[key]
            plan.matched.append((ext, existing[key]))
            stats["patients_matched_existing"] += 1
        else:
            pid = stable_id(org, "patient", ext)
            pmap[ext] = pid
            plan.patients.append({**{k: (x.isoformat() if isinstance(x, date) else x) for k, x in v.items()}, "id": pid,
                                  "consent": status, "consent_date": cdate.isoformat() if cdate else None, "consent_source": csrc})
            stats["patients_new"] += 1
            stats[f"consent_{status}"] += 1

    # ---- treatments (episodes) -----------------------------------------------------------------------------------------
    emap, bad_eps, seen_eps, to_create = {}, set(), {}, {}
    for row in tables["treatments"].rows:
        line, errs, v = row["_line"], [], {}
        ext, err = rules.external_id(row["external_id"])
        if err:
            errs.append(("external_id", err))
        p_ext, err = rules.external_id(row["patient_external_id"], "patient_external_id")
        if err:
            errs.append(("patient_external_id", err))
        name, err = rules.text(row["treatment"], field="treatment", min_len=2, max_len=60, required=True)
        if err:
            errs.append(("treatment", err))
        status = (row["status"] or "").strip().lower()
        if status not in rules.EPISODE_STATUSES:
            errs.append(("status", f"status must be one of {', '.join(rules.EPISODE_STATUSES)}."))
        start, err = rules.parse_date(row["start_date"], field="start_date", required=True)
        if err:
            errs.append(("start_date", err))
        elif start > today:
            errs.append(("start_date", "start_date is in the future."))
        end, err = rules.parse_date(row.get("end_date", ""), field="end_date")
        if err:
            errs.append(("end_date", err))
        if status in ("completed", "lost"):
            if end is None and not err:
                errs.append(("end_date", f"end_date is required for a '{status}' treatment."))
            elif end and start and end < start:
                errs.append(("end_date", "end_date is before start_date."))
            elif end and end > today:
                errs.append(("end_date", "end_date is in the future."))
        elif end is not None:
            add("treatments", line, "end_date", f"end_date is ignored for an open ('{status}') treatment.", "warning")
            end = None
        source = (row.get("source") or "").strip().lower() or "unknown"
        if source not in rules.SOURCES:
            add("treatments", line, "source", f"source '{source}' is not recognised; imported as 'unknown'.", "warning")
            source = "unknown"
        notes, err = rules.note(row.get("notes", ""))
        if err:
            errs.append(("notes", err))
        if ext and ext in seen_eps:
            errs.append(("external_id", f"external_id '{ext}' is already used on line {seen_eps[ext]}."))
        patient_id = None
        if p_ext:
            if p_ext in pmap:
                patient_id = pmap[p_ext]
            elif p_ext in bad_patients:
                errs.append(("patient_external_id", f"patient '{p_ext}' has errors in the patients file."))
            elif ("patient", p_ext) in refs:
                patient_id = refs[("patient", p_ext)][0]
            else:
                errs.append(("patient_external_id", f"patient '{p_ext}' is not in the patients file or an earlier import."))
        entry = treatments.get((name or "").lower())
        if name and entry is None:
            if plan.options["create_missing_treatments"]:
                to_create.setdefault(name.lower(), name)
            else:
                plan.unknown_treatments[name] = plan.unknown_treatments.get(name, 0) + 1
                errs.append(("treatment", f"'{name}' is not one of this clinic's treatments. Add it in Settings, or tick 'add unknown treatments'."))
        elif entry is not None and name.lower() in retired:
            errs.append(("treatment", f"'{entry['name']}' is retired. Restore it in Settings first."))
        if errs:
            for fld, msg in errs:
                add("treatments", line, fld, msg)
            if ext:
                bad_eps.add(ext)
            continue
        seen_eps[ext] = line
        if ("episode", ext) in refs:
            eid, st, sd = earlier_eps.get(ext, (refs[("episode", ext)][0], status, start.isoformat()))
            emap[ext] = {"id": eid, "status": st, "start": sd}
            stats["episodes_already_imported"] += 1
            continue
        eid = stable_id(org, "episode", ext)
        emap[ext] = {"id": eid, "status": status, "start": start.isoformat()}
        plan.episodes.append({"id": eid, "external_id": ext, "patient_id": patient_id, "treatment": (entry["name"] if entry else name),
                              "status": status, "start_date": start.isoformat(), "end_date": end.isoformat() if end else None,
                              "source": source, "notes": notes})
        stats["episodes_new"] += 1
    plan.new_treatments = sorted(to_create.values(), key=str.lower)

    # ---- visits --------------------------------------------------------------------------------------------------------
    seen_v, seen_slot = {}, {}
    for row in tables["visits"].rows:
        line, errs = row["_line"], []
        ext, err = rules.external_id(row["external_id"])
        if err:
            errs.append(("external_id", err))
        e_ext, err = rules.external_id(row["treatment_external_id"], "treatment_external_id")
        if err:
            errs.append(("treatment_external_id", err))
        d, err = rules.parse_date(row["date"], field="date", required=True)
        if err:
            errs.append(("date", err))
        when, err = rules.visit_time(row.get("time", ""))
        if err:
            errs.append(("time", err))
        status = (row["status"] or "").strip().lower()
        if status not in rules.VISIT_STATUSES:
            errs.append(("status", f"status must be one of {', '.join(rules.VISIT_STATUSES)}."))
        paise, err = rules.amount(row.get("amount", ""))
        if err:
            errs.append(("amount", err))
        elif paise is not None and status != "completed":
            errs.append(("amount", "amount can only be given for a completed visit."))
        notes, err = rules.note(row.get("notes", ""))
        if err:
            errs.append(("notes", err))
        if d and status == "scheduled" and d < today:
            errs.append(("status", "a visit in the past cannot be 'scheduled': use completed, cancelled or no_show."))
        if d and status in ("completed", "no_show") and d > today:
            errs.append(("date", f"a visit in the future cannot be '{status}'."))
        if ext and ext in seen_v:
            errs.append(("external_id", f"external_id '{ext}' is already used on line {seen_v[ext]}."))
        ep = None
        if e_ext:
            if e_ext in emap:
                ep = emap[e_ext]
            elif e_ext in bad_eps:
                errs.append(("treatment_external_id", f"treatment '{e_ext}' has errors in the treatments file."))
            elif ("episode", e_ext) in refs and e_ext in earlier_eps:
                i, st, sd = earlier_eps[e_ext]
                ep = {"id": i, "status": st, "start": sd}
            else:
                errs.append(("treatment_external_id", f"treatment '{e_ext}' is not in the treatments file or an earlier import."))
        if ep and status == "scheduled" and ep["status"] in ("completed", "lost"):
            errs.append(("status", "a closed treatment cannot have a scheduled visit."))
        if ep and d and not errs:
            slot = (ep["id"], d.isoformat(), when)
            if status != "cancelled" and slot in seen_slot:
                errs.append(("date", f"another visit of this treatment is already at this date and time (line {seen_slot[slot]})."))
            elif status != "cancelled":
                seen_slot[slot] = line
            if ep["start"] and d.isoformat() < ep["start"]:
                add("visits", line, "date", "this visit is dated before its treatment started.", "warning")
        if errs:
            for fld, msg in errs:
                add("visits", line, fld, msg)
            continue
        seen_v[ext] = line
        if ("visit", ext) in refs:
            stats["visits_already_imported"] += 1
            continue
        plan.visits.append({"id": stable_id(org, "visit", ext), "external_id": ext, "episode_id": ep["id"], "date": d.isoformat(), "time": when,
                            "status": status, "amount_paise": paise, "notes": notes})
        stats["visits_new"] += 1
        stats["revenue_paise"] += paise or 0
        stats["visit_first"] = min(filter(None, [stats["visit_first"], d.isoformat()]))
        stats["visit_last"] = max(filter(None, [stats["visit_last"], d.isoformat()]))
    return plan
