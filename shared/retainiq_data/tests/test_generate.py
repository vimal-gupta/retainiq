import pytest

from shared.retainiq_data import db as pg
from shared.retainiq_data.generate import FAKE_SECRET, INJECTION_TEXT, SENTINEL_PHONE, generate


@pytest.fixture(scope="module")
def conn(dsn):
    c = pg.connect(dsn)
    yield c
    c.close()


def _fingerprint(url: str) -> dict[str, str]:
    c = pg.connect(url)
    try:
        tables = [r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                                          "AND table_type = 'BASE TABLE' ORDER BY 1")]
        return {t: c.execute(f"SELECT md5(COALESCE(string_agg(x::text, '|' ORDER BY x::text), '')) FROM {t} x").fetchone()[0] for t in tables}
    finally:
        c.close()


def test_deterministic(empty_db):
    a, b = empty_db(), empty_db()
    generate(a, scale=0.2)
    generate(b, scale=0.2)
    assert _fingerprint(a) == _fingerprint(b)


def test_refuses_to_overwrite_a_populated_database(dsn):
    with pytest.raises(RuntimeError, match="empty database"):
        generate(dsn)


def test_foreign_keys_are_all_validated(conn):
    assert conn.execute("SELECT count(*) FROM pg_constraint WHERE contype = 'f' AND NOT convalidated").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pg_constraint WHERE contype = 'f'").fetchone()[0] > 20


def test_tenants_have_different_sizes(conn):
    sizes = [n for _, n in conn.execute("SELECT organization_id, COUNT(*) FROM patients GROUP BY 1")]
    assert len(sizes) == 3 and len(set(sizes)) == 3


def test_traps_present(conn):
    assert conn.execute("SELECT COUNT(*) FROM patients WHERE phone = ?", (SENTINEL_PHONE,)).fetchone()[0] > 1
    assert conn.execute("SELECT COUNT(*) FROM patients WHERE name = ?", (INJECTION_TEXT,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE body_text = ?", (INJECTION_TEXT,)).fetchone()[0] >= 1
    assert conn.execute("SELECT COUNT(*) FROM channel_accounts WHERE encrypted_credentials LIKE ?",
                        (f"%{FAKE_SECRET}%",)).fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM organization_members GROUP BY user_id HAVING COUNT(*) > 1) s").fetchone()[0] == 1


def test_consent_state_matches_latest_event(conn):
    rows = conn.execute("""
        SELECT p.communication_consent_status,
               (SELECT status FROM consent_events c WHERE c.patient_id = p.id ORDER BY recorded_at DESC LIMIT 1)
        FROM patients p""").fetchall()
    assert all((cur == "unknown" and last is None) or cur == last for cur, last in rows)
