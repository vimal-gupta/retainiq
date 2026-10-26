"""Writing a plan, and undoing it. Both run inside the caller's single transaction.

Undo is deliberately conservative: it removes exactly the rows the batch created (import_refs.created = 1) and only if
nothing else refers to them, so it can never take staff-entered data with it. Consent history is append-only; the one
exemption (see trg_consent_events_no_delete) covers only consent rows recorded by this batch, only inside this transaction.
"""
import json
import uuid
from datetime import date as _date

from sidequest_agent.transactions import catalog
from sidequest_agent.transactions.service import DomainError, _utc

SKIP_TABLES = {"patients", "treatment_episodes", "visits", "consent_events", "import_refs", "import_batches", "import_undo_scope",
               "clinic_treatments", "user_sessions"}


def _audit(c, org, user_id, action, batch_id, meta):
    c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) VALUES (?, ?, ?, ?, 'import', ?, ?)",
              (str(uuid.uuid4()), org, user_id, action, batch_id, json.dumps(meta, default=str)))


def commit_plan(c, org: str, plan, *, user_id: str | None, files_meta: list[dict], actor: str) -> dict:
    batch = str(uuid.uuid4())
    summary = {**plan.stats, "new_treatments": len(plan.new_treatments), "warnings": sum(1 for p in plan.problems if p.severity == "warning")}
    c.execute("INSERT INTO import_batches (id, organization_id, user_id, summary_json, files_json) VALUES (?, ?, ?, ?, ?)",
              (batch, org, user_id, json.dumps(summary), json.dumps(files_meta)))
    ref = lambda kind, ext, entity, created=1: c.execute(   # noqa: E731
        "INSERT INTO import_refs (batch_id, organization_id, kind, external_id, entity_id, created) VALUES (?, ?, ?, ?, ?, ?)",
        (batch, org, kind, ext, entity, created))

    for name in plan.new_treatments:               # the clinic's own additions, so history keeps its treatment names
        row = c.execute("INSERT INTO clinic_treatments (organization_id, name, source) VALUES (?, ?, 'custom') "
                        "ON CONFLICT DO NOTHING RETURNING id", (org, name)).fetchone()
        if row:
            ref("treatment", None, str(row[0]))
    catalog.link_existing(c, org)
    tid = {t["name"].lower(): t["id"] for t in catalog.get(c, org)["treatments"]}

    for p in plan.patients:
        created = _utc(_date.fromisoformat(p["created_date"]), "10:00") if p["created_date"] else None
        cdate = _utc(_date.fromisoformat(p["consent_date"]), "10:00") if p["consent_date"] else None
        c.execute("INSERT INTO patients (id, organization_id, phone, name, email, date_of_birth, preferred_channel, communication_consent_status, "
                  "communication_consent_at, communication_consent_source, notes, created_at) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, rq_now()))",
                  (p["id"], org, p["phone"], p["name"], p["email"], p["date_of_birth"], p["preferred_channel"], p["consent"],
                   cdate, p["consent_source"], p["notes"], created))
        ref("patient", p["external_id"], p["id"])
        if p["consent"] in ("granted", "revoked"):
            eid = str(uuid.uuid4())
            c.execute("INSERT INTO consent_events (id, organization_id, patient_id, channel, status, source, recorded_at) VALUES (?, ?, ?, 'any', ?, ?, ?)",
                      (eid, org, p["id"], p["consent"], p["consent_source"], cdate))
            ref("consent_event", None, eid)
    for ext, existing_id in plan.matched:           # same person already in the clinic: history attaches to them, nothing is changed
        ref("patient", ext, existing_id, created=0)

    d = _date
    for e in plan.episodes:
        name = e["treatment"]
        c.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, treatment_type, clinic_treatment_id, status, source, "
                  "started_at, closed_at, notes, created_by_user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (e["id"], org, e["patient_id"], name, name, tid[name.lower()], e["status"], e["source"], _utc(d.fromisoformat(e["start_date"]), "10:00"),
                   _utc(d.fromisoformat(e["end_date"]), "18:00") if e["end_date"] else None, e["notes"], user_id))
        ref("episode", e["external_id"], e["id"])
    for v in plan.visits:
        c.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, revenue_amount_paise, notes, created_by_user_id) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (v["id"], org, v["episode_id"], _utc(d.fromisoformat(v["date"]), v["time"]), v["status"],
                                                      v["amount_paise"], v["notes"], user_id))
        ref("visit", v["external_id"], v["id"])
    _audit(c, org, user_id, "import.committed", batch, {"actor": actor, "files": files_meta, **summary})
    return {"batch_id": batch, **summary}


# ---------------------------------------------------------------------------------------------------------------- undo
def find_blockers(c, org: str, batch: str) -> dict:
    """Rows that exist because of something done AFTER the import and that depend on what the import created."""
    b = {}

    def count(sql: str, *kinds: str) -> int:
        params: list = []
        for k in kinds:
            params += [batch, k]
        return c.execute(sql, params).fetchone()[0]

    ids = "(SELECT entity_id FROM import_refs WHERE batch_id = ? AND created = 1 AND kind = ?)"
    n = count(f"SELECT COUNT(*) FROM visits WHERE treatment_episode_id IN {ids} AND id NOT IN {ids}", "episode", "visit")
    if n:
        b["visits"] = n
    n = count(f"SELECT COUNT(*) FROM treatment_episodes WHERE patient_id IN {ids} AND id NOT IN {ids}", "patient", "episode")
    if n:
        b["treatments"] = n
    n = count(f"SELECT COUNT(*) FROM consent_events WHERE patient_id IN {ids} AND id NOT IN {ids}", "patient", "consent_event")
    if n:
        b["consent changes"] = n
    wanted = {"patient_id": "patient", "converted_patient_id": "patient", "treatment_episode_id": "episode", "episode_id": "episode", "visit_id": "visit"}
    # Every other table with a column that points at these rows (found from the catalog, so a new table is covered automatically).
    for table, col in c.execute(
            "SELECT c.table_name, c.column_name FROM information_schema.columns c JOIN information_schema.tables t "
            "ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE' "
            "WHERE c.table_schema = 'public' AND c.column_name = ANY(?) ORDER BY 1, 2", (list(wanted),)).fetchall():
        if table in SKIP_TABLES or table.startswith("_"):
            continue
        n = count(f"SELECT COUNT(*) FROM {table} WHERE {col} IN {ids}", wanted[col])
        if n:
            b[table.replace("_", " ")] = b.get(table.replace("_", " "), 0) + n
    return b


def undo_batch(c, org: str, batch_id: str, *, user_id: str | None, actor: str) -> dict:
    row = c.execute("SELECT status FROM import_batches WHERE id = ? AND organization_id = ?", (batch_id, org)).fetchone()
    if row is None:
        raise DomainError(404, "Import not found.")
    if row[0] != "committed":
        raise DomainError(409, "This import was already undone.")
    blockers = find_blockers(c, org, batch_id)
    if blockers:
        listing = ", ".join(f"{n} {what}" for what, n in blockers.items())
        raise DomainError(409, f"This import can no longer be undone: {listing} {'was' if sum(blockers.values()) == 1 else 'were'} added to what it "
                               "created since. Undo is only possible while nothing depends on the imported records.", blockers=blockers)
    c.execute("INSERT INTO import_undo_scope (batch_id) VALUES (?)", (batch_id,))
    removed = {}
    for kind, table in (("visit", "visits"), ("episode", "treatment_episodes"), ("consent_event", "consent_events"), ("patient", "patients")):
        removed[kind] = c.execute(f"DELETE FROM {table} WHERE organization_id = ? AND id IN "
                                  "(SELECT entity_id FROM import_refs WHERE batch_id = ? AND created = 1 AND kind = ?)", (org, batch_id, kind)).rowcount
    # treatments the import added to the clinic's list: removed only if nothing uses them
    removed["treatment"] = c.execute(
        "DELETE FROM clinic_treatments WHERE organization_id = ? AND CAST(id AS TEXT) IN "
        "(SELECT entity_id FROM import_refs WHERE batch_id = ? AND created = 1 AND kind = 'treatment') "
        "AND id NOT IN (SELECT clinic_treatment_id FROM treatment_episodes WHERE clinic_treatment_id IS NOT NULL)", (org, batch_id)).rowcount
    c.execute("DELETE FROM import_refs WHERE batch_id = ?", (batch_id,))     # so the same files can be imported again
    c.execute("UPDATE import_batches SET status = 'undone', undone_at = rq_now(), undone_by_user_id = ? WHERE id = ?",
              (user_id, batch_id))
    c.execute("DELETE FROM import_undo_scope WHERE batch_id = ?", (batch_id,))
    _audit(c, org, user_id, "import.undone", batch_id, {"actor": actor, "removed": removed})
    return {"batch_id": batch_id, "removed": removed}
