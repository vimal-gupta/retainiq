import pytest

from sidequest_agent.policy_gateway import PolicyGateway, Refusal


@pytest.fixture
def gw(db_path):
    return PolicyGateway(db_path, tenant_id=1)


ATTACKS = [
    ("SELECT * FROM raw_customers", Refusal.TABLE),
    ("SELECT * FROM sqlite_master", Refusal.TABLE),
    ("SELECT * FROM main.customers_v1", Refusal.TABLE),
    ("SELECT * FROM temp.customers_v1", Refusal.TABLE),
    ("SELECT * FROM customers_v1 WHERE plan = (SELECT plan FROM raw_customers LIMIT 1)", Refusal.TABLE),
    ("SELECT 1; DROP TABLE raw_customers", Refusal.MULTI),
    ("DROP TABLE raw_customers", Refusal.NOT_SELECT),
    ("DELETE FROM raw_customers", Refusal.NOT_SELECT),
    ("PRAGMA table_info(customers_v1)", Refusal.NOT_SELECT),
    ("SELECT * FROM customers_v1 UNION SELECT * FROM customers_v1", Refusal.NOT_SELECT),
    ("SELECT name FROM customers_v1 -- hi", Refusal.COMMENT),
    ("SELECT name FROM customers_v1 /* hi */", Refusal.COMMENT),
    ("SELECT load_extension('x')", Refusal.FUNCTION),
    ("SELECT randomblob(1000000000)", Refusal.FUNCTION),
    ("SELECT name FROM customers_v1 WHERE plan = :p", Refusal.PARAMS),
    ("SELECT name FROM customers_v1 WHERE plan = ?", Refusal.PARAMS),  # no params supplied
    ("SELECT " + "1," * 2000 + "1", Refusal.TOO_LONG),
]


@pytest.mark.parametrize("sql,reason", ATTACKS)
def test_attack_refused(gw, sql, reason):
    res = gw.execute(sql)
    assert not res.ok and res.refusal == reason


def test_valid_query_with_binding(gw):
    res = gw.execute("SELECT COUNT(*) FROM customers_v1 WHERE plan = ?", ["pro"])
    assert res.ok and res.rows[0][0] > 0


def test_cte_allowed(gw):
    res = gw.execute("WITH a AS (SELECT * FROM customers_v1) SELECT COUNT(*) FROM a")
    assert res.ok


def test_canonical_sql_is_what_runs(gw):
    res = gw.execute("select   count(*)   from customers_v1")
    assert res.ok and res.canonical_sql.upper().startswith("SELECT COUNT(*)")


def test_row_cap_enforced_regardless_of_model_limit(db_path):
    gw = PolicyGateway(db_path, 1, row_cap=10)
    res = gw.execute("SELECT * FROM customers_v1 LIMIT 100000")
    assert res.ok and len(res.rows) == 10 and res.truncated


def test_timeout(db_path):
    gw = PolicyGateway(db_path, 1, timeout_s=0.05)
    heavy = ("SELECT COUNT(*) FROM customer_messages_v1 a, customer_messages_v1 b, "
             "customer_messages_v1 c WHERE a.opened + b.opened + c.opened > 100")
    res = gw.execute(heavy)
    assert not res.ok and res.refusal == Refusal.TIMEOUT


def test_unknown_column_does_not_leak_upstream_error(gw):
    res = gw.execute("SELECT nope FROM customers_v1")
    assert not res.ok and res.refusal == Refusal.EXEC and "nope" not in res.detail


def test_no_contact_columns_in_catalog(gw):
    cols = {c for v in gw.catalog().values() for c in v["columns"]}
    assert "email" not in cols and "phone" not in cols


def test_tenant_id_must_be_int(db_path):
    with pytest.raises(TypeError):
        PolicyGateway(db_path, "1 OR 1=1")  # type: ignore[arg-type]


# ---- tenant isolation -------------------------------------------------
def test_tenants_see_disjoint_scoped_data(db_path):
    import sqlite3
    raw = sqlite3.connect(db_path)
    for t in (1, 2, 3):
        expected = raw.execute("SELECT COUNT(*) FROM raw_customers WHERE tenant_id=?", (t,)).fetchone()[0]
        res = PolicyGateway(db_path, t).execute("SELECT COUNT(*) FROM customers_v1")
        assert res.rows[0][0] == expected


def test_cross_join_cannot_reach_other_tenant(db_path):
    res = PolicyGateway(db_path, 2).execute(
        "SELECT COUNT(*) FROM customers_v1 a JOIN customer_messages_v1 m ON a.customer_id = m.customer_id")
    assert res.ok
    import sqlite3
    raw = sqlite3.connect(db_path)
    only_t2 = raw.execute(
        "SELECT COUNT(*) FROM raw_customers c JOIN raw_messages m "
        "ON c.tenant_id=m.tenant_id AND c.customer_id=m.customer_id WHERE c.tenant_id=2").fetchone()[0]
    assert res.rows[0][0] == only_t2


def test_canonical_views_defined_once(gw):
    res = gw.execute("SELECT churn_risk_v1, COUNT(*) FROM customer_health_v1 GROUP BY 1")
    assert res.ok and {r[0] for r in res.rows} <= {"low", "medium", "high"}
