"""Fail-closed SQL policy gateway.

Trust boundary: everything that arrives in `sql` / `params` is untrusted model
output. The tenant id is NOT part of the request; it is fixed when the gateway
is constructed by trusted code.

Layers (any single failure refuses the query):
  1. text pre-checks (size, comments)
  2. AST policy (sqlglot): one SELECT, approved views only, approved functions
  3. canonical re-serialisation: only the parser's SQL is executed
  4. tenant-scoped TEMP views (tenant id is a validated int, never from the model)
  5. read-only connection, row cap, wall-clock timeout
"""
import sqlite3
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from shared.retainiq_data.views import VIEWS

MAX_SQL_CHARS = 2000
MAX_PARAMS = 10
ALLOWED_FUNCS = {
    "COUNT", "SUM", "AVG", "MIN", "MAX", "ROUND", "ABS", "COALESCE", "NULLIF", "LOWER", "UPPER",
    "LENGTH", "CAST", "CASE", "IF", "AND", "OR", "NOT",
    "DATE", "TIME_TO_STR", "TS_OR_DS_TO_TIMESTAMP",
    "JULIANDAY", "STRFTIME",  # parsed as anonymous functions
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
    def __init__(self, db_path: Path | str, tenant_id: int, *, row_cap: int = 200, timeout_s: float = 2.0):
        if not isinstance(tenant_id, int) or isinstance(tenant_id, bool):
            raise TypeError("tenant_id must be an int")
        self.db_path = str(db_path)
        self.tenant_id = tenant_id
        self.row_cap = row_cap
        self.timeout_s = timeout_s

    def catalog(self) -> dict:
        """Explicit schema contract. No INFORMATION_SCHEMA / sqlite_master access."""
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
            statements = sqlglot.parse(sql, dialect="sqlite")
        except SqlglotError:
            return None, _refuse(Refusal.PARSE)
        statements = [s for s in statements if s is not None]
        if len(statements) != 1:
            return None, _refuse(Refusal.MULTI if len(statements) > 1 else Refusal.PARSE)
        tree = statements[0]

        if type(tree) is not exp.Select:  # rejects UNION, INSERT, PRAGMA, DDL, ...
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

        return tree.sql(dialect="sqlite"), None

    # ---- execution ----------------------------------------------------
    def execute(self, sql: str, params: list | None = None) -> GatewayResult:
        params = params or []
        canonical, refusal = self.check(sql, params)
        if refusal:
            return refusal

        # Outer LIMIT enforces the cap regardless of what the model wrote.
        bounded = f"SELECT * FROM ({canonical}) LIMIT {self.row_cap + 1}"

        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            self._create_scoped_views(conn)
            conn.execute("PRAGMA query_only = ON")  # after view setup; belt-and-braces with mode=ro
            deadline = time.monotonic() + self.timeout_s
            conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
            try:
                cur = conn.execute(bounded, params)
                rows = cur.fetchall()
                cols = [d[0] for d in cur.description]
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e).lower():
                    return _refuse(Refusal.TIMEOUT)
                return _refuse(Refusal.EXEC, "query failed to execute (check column names)")
            except sqlite3.Error:
                return _refuse(Refusal.EXEC, "query failed to execute")
        finally:
            conn.close()

        truncated = len(rows) > self.row_cap
        return GatewayResult(
            ok=True, columns=cols, rows=rows[: self.row_cap], truncated=truncated,
            canonical_sql=canonical,
        )

    def _create_scoped_views(self, conn: sqlite3.Connection) -> None:
        # tenant_id was type-checked as int in __init__; formatting it is safe.
        for name, spec in VIEWS.items():
            conn.execute(f"CREATE TEMP VIEW {name} AS {spec['sql'].format(t=self.tenant_id)}")
