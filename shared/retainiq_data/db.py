"""PostgreSQL access for the whole application: one place that knows about the driver.

* `connect(dsn)` checks a connection out of a per-DSN pool; `close()` (or leaving a `with` block) returns it. Connections are
  AUTOCOMMIT: transactions are explicit (`BEGIN` ... `COMMIT`/`ROLLBACK`), exactly as the code was written for SQLite.
* SQL is written with `?` placeholders and translated to the driver's `%s` form (`qmark`). Quoted text and comments are left
  alone, and a literal `%` is escaped, so `LIKE '%x%'` keeps working when parameters are passed.
* `read(dsn)` is a READ ONLY, REPEATABLE READ transaction: a consistent snapshot for dashboards and profiles, and the database
  refuses writes from it.
* `lock(c, key)` is a transaction-scoped advisory lock. It replaces SQLite's `BEGIN IMMEDIATE` (one writer at a time) with
  something finer: callers lock per clinic, so clinics never block each other.
* Rows are plain tuples; `dict_row` is available where code wants names.
"""
import hashlib
import os
import re
import threading
from contextlib import contextmanager

import psycopg
import psycopg.conninfo
from psycopg import sql as _sql
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import ConnectionPool

DEV_DSN = "postgresql://retainiq:retainiq-dev@localhost:5432/retainiq"

Error = psycopg.Error
IntegrityError = psycopg.errors.IntegrityError
UniqueViolation = psycopg.errors.UniqueViolation
__all__ = ["connect", "read", "query", "lock", "default_dsn", "dispose", "dispose_all", "Error", "IntegrityError", "UniqueViolation",
           "dict_row", "qmark", "create_database", "drop_database", "with_database"]


def default_dsn() -> str:
    return os.environ.get("DATABASE_URL") or DEV_DSN


# ---- qmark -> pyformat ------------------------------------------------------------------------------------------------
_TOKEN = re.compile(r"""('(?:[^']|'')*')|("(?:[^"]|"")*")|(--[^\n]*)|(\?)|(%)""")
_cache: dict[str, str] = {}


def qmark(query: str) -> str:
    """`?` -> `%s` outside quotes and comments; `%` -> `%%` everywhere, quoted or not (the driver treats a bare `%` as a
    placeholder whenever parameters are passed)."""
    out = _cache.get(query)
    if out is None:
        out = _TOKEN.sub(lambda m: "%s" if m.group(4) else m.group(0).replace("%", "%%"), query)
        if len(_cache) < 2000:
            _cache[query] = out
    return out


class _Cursor(psycopg.Cursor):
    def execute(self, query, params=None, **kw):
        if isinstance(query, str):
            query = qmark(query) if params is not None else query
        return super().execute(query, params, **kw)

    def executemany(self, query, params_seq, **kw):
        if isinstance(query, str):
            query = qmark(query)
        return super().executemany(query, params_seq, **kw)


class Conn(psycopg.Connection):
    """A pooled, autocommit connection. `close()` returns it to its pool instead of closing the socket."""
    _rq_pool: ConnectionPool | None = None

    def close(self) -> None:
        pool, self._rq_pool = self._rq_pool, None
        if pool is not None:
            if self.in_transaction and not self.closed:
                self.rollback()       # an unfinished transaction is abandoned, never carried to the next user of the connection
            pool.putconn(self)
        else:
            super().close()

    def __del__(self):
        # A checkout that is garbage-collected without close() goes back to its pool instead of leaking a slot forever.
        pool = getattr(self, "_rq_pool", None)
        if pool is not None:
            self._rq_pool = None
            try:
                pool.putconn(self)
            except Exception:
                pass
        else:
            super().__del__()

    @property
    def in_transaction(self) -> bool:
        return self.info.transaction_status != psycopg.pq.TransactionStatus.IDLE

    def dict_cursor(self):
        return self.cursor(row_factory=dict_row)


# ---- pools --------------------------------------------------------------------------------------------------------------
_pools: dict[str, ConnectionPool] = {}
_guard = threading.Lock()


def _pool(dsn: str) -> ConnectionPool:
    with _guard:
        p = _pools.get(dsn)
        if p is None:
            p = ConnectionPool(
                dsn, connection_class=Conn, min_size=0, max_size=int(os.environ.get("DB_POOL_MAX", "10")), open=True,
                kwargs={"autocommit": True, "row_factory": tuple_row, "cursor_factory": _Cursor, "application_name": "retainiq"}, timeout=10,
                max_idle=60)
            _pools[dsn] = p
        return p


def connect(dsn: str | None = None) -> Conn:
    dsn = dsn or default_dsn()
    pool = _pool(dsn)
    c = pool.getconn()
    c._rq_pool = pool
    return c


@contextmanager
def read(dsn: str | None = None):
    """A READ ONLY snapshot. Writes fail inside it, whatever the SQL says."""
    c = connect(dsn)
    try:
        c.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield c
    finally:
        c.close()           # rolls back: nothing to commit


def query(dsn: str | None, sql: str, *params) -> list[tuple]:
    """One statement on a short-lived checkout; returns all rows (empty for statements without a result)."""
    c = connect(dsn)
    try:
        cur = c.execute(sql, params if params else None)
        return cur.fetchall() if cur.description else []
    finally:
        c.close()


def lock(c: Conn, key: str) -> None:
    """Transaction-scoped advisory lock on a name (a clinic id, 'platform', ...). Released at COMMIT/ROLLBACK."""
    h = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
    c.execute("SELECT pg_advisory_xact_lock(?)", (h,))


def dispose(dsn: str) -> None:
    with _guard:
        p = _pools.pop(dsn, None)
    if p is not None:
        p.close()


def dispose_all() -> None:
    for dsn in list(_pools):
        dispose(dsn)


# ---- databases (tests, tooling) ------------------------------------------------------------------------------------------
def with_database(dsn: str, name: str) -> str:
    """The same server and credentials, another database."""
    u = psycopg.conninfo.conninfo_to_dict(dsn)
    u["dbname"] = name
    return psycopg.conninfo.make_conninfo(**u)


def _admin(dsn: str):
    return psycopg.connect(with_database(dsn, "postgres"), autocommit=True)


def create_database(dsn: str, name: str, template: str | None = None) -> str:
    """CREATE DATABASE name [TEMPLATE template]; returns its DSN. The template must have no open connections."""
    with _admin(dsn) as a:
        q = _sql.SQL("CREATE DATABASE {}").format(_sql.Identifier(name))
        if template:
            q += _sql.SQL(" TEMPLATE {}").format(_sql.Identifier(template))
        a.execute(q)
    return with_database(dsn, name)


def drop_database(dsn: str, name: str) -> None:
    dispose(with_database(dsn, name))
    with _admin(dsn) as a:
        a.execute(_sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(_sql.Identifier(name)))
