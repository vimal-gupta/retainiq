"""Fail-closed SQL policy gateway.

Trust boundary: everything that arrives in `sql` / `params` is untrusted model
output. The tenant id is NOT part of the request; it is fixed when the gateway
is constructed by trusted code.

Layers (any single failure refuses the query):
  1. text pre-checks (size, comments)
  2. AST policy (sqlglot): one SELECT, approved views only, approved functions
  3. canonical re-serialisation: only the parser's SQL is executed
  4. execution as the database role rq_reader inside a READ ONLY transaction, with the clinic and as-of date passed as
     transaction-local settings (the tenant id is a validated UUID, never from the model). Postgres itself then enforces the
     boundary: rq_reader has no table privileges beyond the columns the approved views read, and row-level security limits
     every one of those tables to the clinic in rq.tenant
  5. row cap and statement timeout
"""
import os
import uuid
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from retainiq.data import db
from retainiq.data.views import AS_OF, VIEWS

MAX_SQL_CHARS = 2000
MAX_PARAMS = 10
ALLOWED_FUNCS = {
    "COUNT", "SUM", "AVG", "MIN", "MAX", "ROUND", "ABS", "COALESCE", "NULLIF", "LOWER", "UPPER",
    "LENGTH", "CAST", "CASE", "IF", "AND", "OR", "NOT",
    # text/date helpers (the ISO text columns are sliced, truncated and formatted); sqlglot names for left/substring/
    # extract/date_trunc/to_char
    "LEFT", "SUBSTRING", "EXTRACT", "TIMESTAMP_TRUNC", "TIME_TO_STR",
}


class Refusal(StrEnum):
    TOO_LONG = "query_too_long"
    COMMENT = "comments_not_allowed"
    PARSE = "could_not_parse"
    MULTI = "single_statement_only"
    NOT_SELECT = "only_select_allowed"
    TABLE = "table_not_allowed"
    FUNCTION = "function_not_allowed"
    PARAMS = "invalid_parameters"
    TIMEOUT = "query_timed_out"
    EXEC = "execution_failed"


@dataclass
class GatewayResult:
    ok: bool
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    refusal: Refusal | None = None
    detail: str = ""  # short, safe-to-show message; never upstream error text
    canonical_sql: str = ""


def _refuse(reason: Refusal, detail: str = "") -> GatewayResult:
    return GatewayResult(ok=False, refusal=reason, detail=detail or reason.value)


class PolicyGateway:
    def __init__(self, dsn: str, tenant_id: str, *, row_cap: int = 200, timeout_s: float = 2.0,
                 as_of: str | None = None, reader_dsn: str | None = None):
        if not isinstance(tenant_id, str):
            raise TypeError("tenant_id must be a UUID string")
        # Canonical lowercase form only: anything that is not a plain UUID is rejected.
        canonical = str(uuid.UUID(tenant_id))  # ValueError on anything else
        if canonical != tenant_id:
            raise ValueError("tenant_id must be a canonical lowercase UUID")
        self.dsn = str(dsn)
        # With READER_DATABASE_URL (a login role that is only a member of rq_reader) the query runs on a connection that
        # cannot become anything else. Without it the app's own connection does SET LOCAL ROLE rq_reader, which is enforced
        # the same way but could in principle RESET ROLE, a statement the SQL policy above never lets through.
        self.reader_dsn = reader_dsn or os.environ.get("READER_DATABASE_URL") or None
        self.tenant_id = canonical
        # The date time-dependent metrics are measured at. Callers pass the clinic's current date; the default is the demo
        # dataset's generation date. Validated to a plain ISO date.
        if as_of is not None and not isinstance(as_of, str):
            raise TypeError("as_of must be an ISO date string")
        self.as_of = date.fromisoformat(as_of or AS_OF).isoformat()   # ValueError on anything else
        self.row_cap = row_cap
        self.timeout_s = timeout_s

    def catalog(self) -> dict:
        """Explicit schema contract. No information_schema / pg_catalog access."""
        return {n: {"description": v["description"], "columns": v["columns"]} for n, v in VIEWS.items()}

    # ---- policy -------------------------------------------------------
    def check(self, sql: str, params: list | None = None) -> tuple[str | None, GatewayResult | None]:
        """Return (canonical_sql, None) when allowed, else (None, refusal)."""
        params = params or []
        if len(sql) > MAX_SQL_CHARS:
            return None, _refuse(Refusal.TOO_LONG)
        if "--" in sql or "/*" in sql or "*/" in sql:
            return None, _refuse(Refusal.COMMENT)
        if len(params) > MAX_PARAMS or not all(
            isinstance(p, (str, int, float)) and not isinstance(p, bool) for p in params
        ):
            return None, _refuse(Refusal.PARAMS)

        try:
            statements = sqlglot.parse(sql, dialect="postgres")
        except SqlglotError:
            return None, _refuse(Refusal.PARSE)
        statements = [s for s in statements if s is not None]
        if len(statements) != 1:
            return None, _refuse(Refusal.MULTI if len(statements) > 1 else Refusal.PARSE)
        tree = statements[0]

        if type(tree) is not exp.Select:  # rejects UNION, INSERT, SET, DDL, ...
            return None, _refuse(Refusal.NOT_SELECT)

        cte_names = {c.alias_or_name for c in tree.find_all(exp.CTE)}
        for table in tree.find_all(exp.Table):
            if table.db or table.catalog:
                return None, _refuse(Refusal.TABLE, "schema-qualified names are not allowed")
            if table.name in cte_names:
                continue
            if table.name not in VIEWS:
                return None, _refuse(Refusal.TABLE, f"'{table.name}' is not an approved view")

        for func in tree.find_all(exp.Func):
            name = func.name.upper() if isinstance(func, exp.Anonymous) else func.sql_name().upper()
            if name not in ALLOWED_FUNCS:
                return None, _refuse(Refusal.FUNCTION, f"function '{name}' is not allowed")

        if len(list(tree.find_all(exp.Placeholder))) != len(params):
            return None, _refuse(Refusal.PARAMS, "placeholder count does not match params")
        if any(isinstance(n, exp.Parameter) or (isinstance(n, exp.Placeholder) and n.this) for n in tree.walk()):
            return None, _refuse(Refusal.PARAMS, "only positional '?' placeholders are allowed")

        return tree.sql(dialect="postgres"), None

    # ---- execution ----------------------------------------------------
    def execute(self, sql: str, params: list | None = None) -> GatewayResult:
        params = params or []
        canonical, refusal = self.check(sql, params)
        if refusal:
            return refusal

        # Outer LIMIT enforces the cap regardless of what the model wrote.
        bounded = f"SELECT * FROM ({canonical}) LIMIT {self.row_cap + 1}"

        conn = db.connect(self.reader_dsn or self.dsn)
        try:
            conn.execute("BEGIN READ ONLY")
            try:
                if not self.reader_dsn:
                    conn.execute("SET LOCAL ROLE rq_reader")
                conn.execute(f"SET LOCAL statement_timeout = {int(self.timeout_s * 1000)}")     # an int: nothing to inject
                conn.execute("SELECT set_config('rq.tenant', ?, true), set_config('rq.as_of', ?, true), set_config('rq.tz', ?, true)",
                             (self.tenant_id, self.as_of, os.environ.get("CLINIC_TZ", "Asia/Kolkata")))
                cur = conn.execute(bounded, params)
                rows = cur.fetchall()
                cols = [d.name for d in cur.description]
            except db.Error as e:
                if getattr(e, "sqlstate", None) == "57014":          # query_canceled: statement_timeout
                    return _refuse(Refusal.TIMEOUT)
                if isinstance(e, db.psycopg.errors.SyntaxError | db.psycopg.errors.UndefinedColumn | db.psycopg.errors.UndefinedFunction
                              | db.psycopg.errors.DatatypeMismatch | db.psycopg.errors.AmbiguousColumn):
                    return _refuse(Refusal.EXEC, "query failed to execute (check column names)")
                return _refuse(Refusal.EXEC, "query failed to execute")
        finally:
            conn.close()                # rolls back: the transaction-local role and settings vanish with it

        truncated = len(rows) > self.row_cap
        return GatewayResult(
            ok=True, columns=cols, rows=rows[: self.row_cap], truncated=truncated,
            canonical_sql=canonical,
        )
