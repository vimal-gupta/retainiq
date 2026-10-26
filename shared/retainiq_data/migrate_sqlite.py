"""One-off: copy a RetainIQ SQLite database into an EMPTY PostgreSQL database.

  uv run python -m shared.retainiq_data.migrate_sqlite path/to/retainiq.db [--dsn postgresql://...] [--dry-run]

* The SQLite file is opened read-only and never modified; take a backup copy of it anyway (use SQLite's backup API, not `cp`,
  while the old app is running).
* The target must have no clinics and no users. The schema is created first. Everything is copied in ONE transaction, so a
  problem leaves the target empty and you can simply run it again.
* Ids, timestamps (ISO text), password hashes, sessions, consent history and audit rows are copied as they are. Insertion
  order of the append-only tables is kept (they gained a `seq` column). Sequences are moved past the copied ids.
* Afterwards every table's row count is compared with the source and the foreign keys are re-validated.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

from shared.retainiq_data import db, master_data

# Parents before children.
ORDER = [
    "treatment_categories", "master_treatments", "organizations", "users", "organization_members", "clinic_settings",
    "clinic_treatments", "patients", "leads", "treatment_episodes", "visits", "conversations", "campaigns", "messages",
    "reminders", "notifications", "reviews", "consent_events", "segments", "segment_members", "channel_accounts",
    "webhook_events", "audit_logs", "user_credentials", "user_sessions", "platform_admins", "login_attempts",
    "import_batches", "import_refs", "agent_proposals", "agent_platform_audit", "agent_reminder_sends",
]
# Not copied: transient, or rebuilt by the app.
SKIPPED = {"import_undo_scope", "rq_meta"}
APPEND_ORDERED = {"audit_logs", "consent_events", "import_batches", "agent_platform_audit", "login_attempts"}   # keep insertion order
LEGACY = {"agent_treatment_categories", "agent_master_treatments", "agent_clinic_settings", "agent_treatment_catalog"}


def _identity_columns(c) -> dict[str, list[str]]:
    rows = c.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public' "
                     "AND is_identity = 'YES' ORDER BY 1, 2").fetchall()
    out: dict[str, list[str]] = {}
    for t, col in rows:
        out.setdefault(t, []).append(col)
    return out


def migrate(sqlite_path: str | Path, dsn: str, *, dry_run: bool = False, out=print) -> dict[str, int]:
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    try:
        have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
        if have & LEGACY:
            raise SystemExit("This SQLite file still has the old agent_* catalog tables. Start the previous version of the app on it once "
                             "(it migrates them), then run this again.")
        unknown = have - set(ORDER) - SKIPPED
        if unknown:
            raise SystemExit(f"Tables this tool does not know how to copy: {sorted(unknown)}")

        c = db.connect(dsn)
        try:
            master_data.apply_schema(c)
            if c.execute("SELECT (SELECT count(*) FROM organizations) + (SELECT count(*) FROM users)").fetchone()[0]:
                raise SystemExit("The target database already has clinics or users. It must be empty: create a new database and use that.")
            identity = _identity_columns(c)
            counts: dict[str, int] = {}
            c.execute("BEGIN")
            try:
                for table in ORDER:
                    if table not in have:
                        continue
                    pg_cols = [r[0] for r in c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
                                                       "AND table_name = ? ORDER BY ordinal_position", (table,))]
                    src_cols = [r[1] for r in src.execute(f"PRAGMA table_info({table})")]
                    cols = [x for x in src_cols if x in pg_cols]
                    dropped = [x for x in src_cols if x not in pg_cols]
                    if dropped:
                        raise SystemExit(f"{table}: SQLite columns {dropped} do not exist in the PostgreSQL schema")
                    order = " ORDER BY rowid" if table in APPEND_ORDERED else ""
                    rows = [tuple(r) for r in src.execute(f"SELECT {', '.join(cols)} FROM {table}{order}")]
                    override = " OVERRIDING SYSTEM VALUE" if any(x in identity.get(table, []) for x in cols) else ""
                    if rows:
                        c.cursor().executemany(f"INSERT INTO {table} ({', '.join(cols)}){override} VALUES ({', '.join('?' * len(cols))})", rows)
                    counts[table] = len(rows)
                    out(f"  {table:24} {len(rows):>8}")
                for table, cols in identity.items():
                    for col in cols:
                        if col == "id":      # explicit ids were copied: move the sequence past them
                            c.execute(f"SELECT setval(pg_get_serial_sequence('{table}', '{col}'), COALESCE((SELECT max({col}) FROM {table}), 0) + 1, false)")
                # verify before committing
                for table, n in counts.items():
                    got = c.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    if got != n:
                        raise SystemExit(f"{table}: copied {n} rows but the target has {got}")
                bad = c.execute("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND NOT convalidated").fetchone()[0]
                if bad:
                    raise SystemExit("some foreign keys are not validated")
                if dry_run:
                    c.execute("ROLLBACK")
                    out("dry run: everything copied and verified, then rolled back")
                else:
                    c.execute("COMMIT")
                    out("committed")
            except BaseException:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                raise
            return counts
        finally:
            c.close()
    finally:
        src.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sqlite_file")
    ap.add_argument("--dsn", default=db.default_dsn(), help="target PostgreSQL (default: $DATABASE_URL)")
    ap.add_argument("--dry-run", action="store_true", help="copy and verify, then roll back")
    a = ap.parse_args(argv)
    if not Path(a.sqlite_file).exists():
        print(f"no such file: {a.sqlite_file}")
        return 1
    try:
        migrate(a.sqlite_file, a.dsn, dry_run=a.dry_run)
    except db.Error as e:
        print(f"database error: {str(e).splitlines()[0]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
