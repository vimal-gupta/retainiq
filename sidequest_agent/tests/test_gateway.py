import pytest

from shared.retainiq_data import db as pg
from sidequest_agent.policy_gateway import PolicyGateway, Refusal


@pytest.fixture
def gw(dsn, org):
    return PolicyGateway(dsn, tenant_id=org)


ATTACKS = [
    ("SELECT * FROM patients", Refusal.TABLE),
    ("SELECT * FROM pg_catalog.pg_tables", Refusal.TABLE),
    ("SELECT * FROM pg_tables", Refusal.TABLE),
    ("SELECT * FROM information_schema.tables", Refusal.TABLE),
    ("SELECT * FROM public.patients_v1", Refusal.TABLE),
    ("SELECT encrypted_credentials FROM channel_accounts", Refusal.TABLE),
    ("SELECT * FROM patients_v1 WHERE preferred_channel = (SELECT preferred_channel FROM patients LIMIT 1)", Refusal.TABLE),
    ("SELECT 1; DROP TABLE patients", Refusal.MULTI),
    ("DROP TABLE patients", Refusal.NOT_SELECT),
    ("DELETE FROM patients", Refusal.NOT_SELECT),
    ("SET ROLE postgres", Refusal.NOT_SELECT),
    ("RESET ROLE", Refusal.NOT_SELECT),
    ("COPY patients TO '/tmp/x'", Refusal.NOT_SELECT),
    ("SELECT pg_sleep(30)", Refusal.FUNCTION),
    ("SELECT set_config('rq.tenant', 'x', false)", Refusal.FUNCTION),
    ("SELECT pg_read_file('/etc/passwd')", Refusal.FUNCTION),
    ("SELECT current_setting('rq.tenant')", Refusal.FUNCTION),
    ("SELECT * FROM patients_v1 UNION SELECT * FROM patients_v1", Refusal.NOT_SELECT),
    ("SELECT name FROM patients_v1 -- hi", Refusal.COMMENT),
    ("SELECT name FROM patients_v1 /* hi */", Refusal.COMMENT),
    ("SELECT lo_import('/etc/passwd')", Refusal.FUNCTION),
    ("SELECT repeat('x', 1000000000)", Refusal.FUNCTION),
    ("SELECT name FROM patients_v1 WHERE preferred_channel = :p", Refusal.PARAMS),
    ("SELECT name FROM patients_v1 WHERE preferred_channel = ?", Refusal.PARAMS),  # no params supplied
    ("SELECT " + "1," * 2000 + "1", Refusal.TOO_LONG),
]


@pytest.mark.parametrize("sql,reason", ATTACKS)
def test_attack_refused(gw, sql, reason):
    res = gw.execute(sql)
    assert not res.ok and res.refusal == reason


def test_valid_query_with_binding(gw):
    res = gw.execute("SELECT COUNT(*) FROM patients_v1 WHERE preferred_channel = ?", ["whatsapp"])
    assert res.ok and res.rows[0][0] > 0


def test_cte_allowed(gw):
    res = gw.execute("WITH a AS (SELECT * FROM patients_v1) SELECT COUNT(*) FROM a")
    assert res.ok


def test_canonical_sql_is_what_runs(gw):
    res = gw.execute("select   count(*)   from patients_v1")
    assert res.ok and res.canonical_sql.upper().startswith("SELECT COUNT(*)")


def test_row_cap_enforced_regardless_of_model_limit(dsn, org):
    gw = PolicyGateway(dsn, org, row_cap=10)
    res = gw.execute("SELECT * FROM patients_v1 LIMIT 100000")
    assert res.ok and len(res.rows) == 10 and res.truncated


def test_timeout(dsn, org):
    gw = PolicyGateway(dsn, org, timeout_s=0.05)
    heavy = ("SELECT COUNT(*) FROM message_outcomes_v1 a, message_outcomes_v1 b, message_outcomes_v1 c, "
             "message_outcomes_v1 d WHERE a.delivered + b.delivered + c.delivered + d.delivered > 100")
    res = gw.execute(heavy)
    assert not res.ok and res.refusal == Refusal.TIMEOUT


def test_unknown_column_does_not_leak_upstream_error(gw):
    res = gw.execute("SELECT nope FROM patients_v1")
    assert not res.ok and res.refusal == Refusal.EXEC and "nope" not in res.detail


def test_no_contact_or_free_text_columns_in_catalog(gw):
    cols = {c for v in gw.catalog().values() for c in v["columns"]}
    assert not cols & {"email", "phone", "date_of_birth", "notes", "body_text", "feedback_text", "encrypted_credentials"}


def test_tenant_id_must_be_a_canonical_uuid(dsn, org):
    with pytest.raises(TypeError):
        PolicyGateway(dsn, 1)  # type: ignore[arg-type]
    for bad in ("1 OR 1=1", f"{org}' OR '1'='1", org.upper(), ""):
        with pytest.raises(ValueError):
            PolicyGateway(dsn, bad)


# ---- tenant isolation -------------------------------------------------
def test_tenants_see_disjoint_scoped_data(dsn, org_ids):
    counts = set()
    for oid in org_ids.values():
        expected = pg.query(dsn, "SELECT COUNT(*) FROM patients WHERE organization_id=?", oid)[0][0]
        res = PolicyGateway(dsn, oid).execute("SELECT COUNT(*) FROM patients_v1")
        assert res.rows[0][0] == expected
        counts.add(expected)
    assert len(counts) == len(org_ids)  # sizes differ, so a leak changes a count


def test_cross_join_cannot_reach_other_tenant(dsn, org_ids):
    oid = org_ids["clearskin"]
    res = PolicyGateway(dsn, oid).execute(
        "SELECT COUNT(*) FROM patients_v1 a JOIN campaign_messages_v1 m ON a.patient_id = m.patient_id")
    assert res.ok
    only_this_org = pg.query(
        dsn, "SELECT COUNT(*) FROM conversations c JOIN messages m "
        "ON c.organization_id=m.organization_id AND c.id=m.conversation_id "
        "WHERE m.organization_id=? AND m.campaign_id IS NOT NULL AND m.direction='outbound'", oid)[0][0]
    assert res.rows[0][0] == only_this_org


def test_every_view_returns_only_own_tenant_rows(dsn, org_ids):
    for oid in org_ids.values():
        gw = PolicyGateway(dsn, oid)
        own = {r[0] for r in pg.query(dsn, "SELECT id FROM patients WHERE organization_id=?", oid)}
        for view in ("patients_v1", "patient_health_v1", "episodes_v1", "visits_v1", "reviews_v1",
                     "campaign_messages_v1", "message_outcomes_v1"):
            res = gw.execute(f"SELECT DISTINCT patient_id FROM {view}")
            assert res.ok and {r[0] for r in res.rows} <= own, view


def test_canonical_views_defined_once(gw):
    res = gw.execute("SELECT lapse_risk_v1, COUNT(*) FROM patient_health_v1 GROUP BY 1")
    assert res.ok and {r[0] for r in res.rows} == {"low", "medium", "high"}


# ---- the database enforces the boundary itself (below the SQL policy) --------------------------------------------------
def _as_reader(dsn, tenant=None):
    c = pg.connect(dsn)
    c.execute("BEGIN READ ONLY")
    c.execute("SET LOCAL ROLE rq_reader")
    if tenant:
        c.execute("SELECT set_config('rq.tenant', ?, true)", (tenant,))
    return c


def test_reader_role_cannot_touch_base_tables_or_sensitive_columns(dsn, org):
    for sql in ("SELECT phone FROM patients", "SELECT email FROM patients", "SELECT notes FROM patients",
                "SELECT * FROM channel_accounts", "SELECT * FROM users", "SELECT password_hash FROM user_credentials",
                "SELECT body_text FROM messages", "SELECT feedback_text FROM reviews", "SELECT * FROM audit_logs"):
        c = _as_reader(dsn, org)
        with pytest.raises(pg.Error, match="permission denied"):
            c.execute(sql)
        c.close()


def test_reader_role_cannot_write(dsn, org):
    for sql in ("UPDATE patients SET name = 'x'", "DELETE FROM visits", "INSERT INTO campaigns (id) VALUES ('x')", "DROP TABLE patients",
                "TRUNCATE patients"):
        c = _as_reader(dsn, org)
        with pytest.raises(pg.Error):
            c.execute(sql)
        c.close()


def test_row_level_security_confines_even_a_raw_query_on_allowed_columns(dsn, org_ids):
    owner = pg.connect(dsn)
    for slug, oid in org_ids.items():
        total = owner.execute("SELECT count(*) FROM patients").fetchone()[0]
        mine = owner.execute("SELECT count(*) FROM patients WHERE organization_id = ?", (oid,)).fetchone()[0]
        c = _as_reader(dsn, oid)
        assert c.execute("SELECT count(*) FROM patients").fetchone()[0] == mine < total          # no filter written, still only mine
        assert c.execute("SELECT count(*) FROM visits").fetchone()[0] == owner.execute(
            "SELECT count(*) FROM visits WHERE organization_id = ?", (oid,)).fetchone()[0]
        c.close()
    owner.close()


def test_no_tenant_setting_means_no_rows_not_all_rows(dsn):
    c = _as_reader(dsn)                         # rq.tenant never set
    assert c.execute("SELECT count(*) FROM patients").fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM patients_v1").fetchone()[0] == 0
    c.close()


def test_a_wrong_tenant_setting_matches_nothing(dsn):
    c = _as_reader(dsn, "00000000-0000-4000-8000-000000000000")
    assert c.execute("SELECT count(*) FROM episodes_v1").fetchone()[0] == 0
    c.close()


def test_gateway_never_leaves_role_or_settings_on_the_pooled_connection(dsn, org):
    PolicyGateway(dsn, org).execute("SELECT COUNT(*) FROM patients_v1")
    c = pg.connect(dsn)                          # very likely the same pooled connection
    assert c.execute("SELECT current_user, current_setting('rq.tenant', true)").fetchone() == (
        c.execute("SELECT session_user").fetchone()[0], None) or c.execute("SELECT current_setting('rq.tenant', true)").fetchone()[0] in (None, "")
    c.close()


def test_gateway_runs_as_a_login_role_that_can_only_be_the_reader(dsn, org):
    """Optional hardening: READER_DATABASE_URL names a login role that cannot become anything else."""
    import uuid
    role = f"rq_ro_{uuid.uuid4().hex[:8]}"
    admin = pg.connect(dsn)
    admin.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'ro-test-pass' IN ROLE rq_reader INHERIT")
    try:
        import psycopg.conninfo as ci
        info = ci.conninfo_to_dict(dsn)
        info.update(user=role, password="ro-test-pass")
        reader = ci.make_conninfo(**info)
        gw = PolicyGateway(dsn, org, reader_dsn=reader)
        res = gw.execute("SELECT COUNT(*) FROM patients_v1")
        assert res.ok and res.rows[0][0] == PolicyGateway(dsn, org).execute("SELECT COUNT(*) FROM patients_v1").rows[0][0]
        c = pg.connect(reader)
        with pytest.raises(pg.Error, match="permission denied"):
            c.execute("SELECT phone FROM patients")
        c.close()
        pg.dispose(reader)
    finally:
        admin.execute(f"DROP OWNED BY {role}")
        admin.execute(f"DROP ROLE {role}")
        admin.close()


def test_as_of_changes_what_the_views_report(dsn, org):
    a = PolicyGateway(dsn, org, as_of="2026-10-01").execute("SELECT MAX(days_since_last_visit) FROM patient_health_v1").rows[0][0]
    b = PolicyGateway(dsn, org, as_of="2027-01-01").execute("SELECT MAX(days_since_last_visit) FROM patient_health_v1").rows[0][0]
    assert b - a == 92
