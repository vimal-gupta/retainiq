import json
from retainiq.data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from retainiq import admin
from retainiq.transactions import CommandService, catalog
from retainiq.web.app import create_app
from retainiq.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called here")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft", "derm": "clearskin"},
                      today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def commit(c, kind, code="good", **fields):
    return c.post("/api/commit", headers={"X-Access-Code": code}, json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields})


def names(c, code="good", all_=False):
    r = c.get("/api/treatments" + ("?all=true" if all_ else ""), headers={"X-Access-Code": code})
    assert r.status_code == 200
    return r.json()


def test_each_clinic_gets_its_own_category_and_list(env):
    c, db, orgs = env
    dental, derm = names(c), names(c, "derm")
    assert (dental["category"], dental["label"]) == ("dental", "Dental") and (derm["category"], derm["label"]) == ("dermatology", "Dermatology")
    d, s = [t["name"] for t in dental["treatments"]], [t["name"] for t in derm["treatments"]]
    assert {"Root canal", "Implant", "Braces", "Whitening"} <= set(d)          # what the clinic already uses
    assert {"Laser session", "Peel course", "Acne programme"} <= set(s)
    assert not set(d) & {"Laser session", "Acne programme"} and not set(s) & {"Root canal", "Braces"}   # never mixed across categories
    assert d == sorted(d, key=str.lower)


def test_catalog_includes_treatments_already_in_the_data_and_is_not_reseeded_over_edits(env):
    c, db, orgs = env
    in_data = {r[0] for r in q(db, "select distinct treatment_type from treatment_episodes where organization_id=? and treatment_type is not null", orgs["smilecraft"])}
    assert in_data <= {t["name"] for t in names(c)["treatments"]}
    assert commit(c, "treatment_retire", name="Veneers").status_code == 200
    CommandService(db, orgs)                         # a restart re-runs seeding
    after = {t["name"]: t["active"] for t in names(c, all_=True)["treatments"]}
    assert after["Veneers"] is False                  # staff's edit survived


def test_the_server_refuses_a_treatment_that_is_not_in_the_clinics_list(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    book = lambda **f: commit(c, "appointment", patient_id=pid, date="2026-11-05", time="10:00", **f)
    for kind_fields in (lambda t: book(treatment=t, new_treatment=True),
                        lambda t: commit(c, "episode_start", patient_id=pid, treatment=t),
                        lambda t: commit(c, "visit", patient_id=pid, date="2026-10-26", time="11:00", treatment=t, new_treatment=True)):
        r = kind_fields("Laser session")               # a dermatology treatment, offered to a dental clinic
        assert r.status_code == 422 and "treatment" in r.json()["detail"]["errors"]
    assert commit(c, "episode_start", patient_id=pid, treatment="Zzz made up").status_code == 422


def test_typed_treatment_is_stored_in_the_catalogs_spelling(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    r = commit(c, "episode_start", patient_id=pid, treatment="  scaling   &  POLISHING ")
    assert r.status_code == 200
    assert q(db, "select title, treatment_type from treatment_episodes where id=?", r.json()["entity_id"]) == [("Scaling & polishing", "Scaling & polishing")]


def test_clinics_cannot_use_each_others_treatments(env):
    c, db, orgs = env
    pid = q(db, "select id from patients where organization_id=? limit 1", orgs["clearskin"])[0][0]
    assert commit(c, "episode_start", "derm", patient_id=pid, treatment="Laser session").status_code == 200
    assert commit(c, "episode_start", "derm", patient_id=pid, treatment="Root canal").status_code == 422


def test_retired_treatments_are_hidden_but_history_keeps_them(env):
    c, db, orgs = env
    r = commit(c, "treatment_retire", name="braces")           # case-insensitive
    assert r.status_code == 200 and "retired" in r.json()["summary"] and "open treatment" in r.json()["summary"]
    assert "Braces" not in [t["name"] for t in names(c)["treatments"]]
    assert {t["name"]: t["active"] for t in names(c, all_=True)["treatments"]}["Braces"] is False
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    assert commit(c, "episode_start", patient_id=pid, treatment="Braces").status_code == 422     # not offered any more
    assert q(db, "select count(*) from treatment_episodes where organization_id=? and treatment_type='Braces'", orgs["smilecraft"])[0][0] > 0
    again = commit(c, "treatment_retire", name="Braces")
    assert again.status_code == 409
    back = commit(c, "treatment_add", name="Braces")
    assert back.status_code == 200 and "available again" in back.json()["summary"]
    assert "Braces" in [t["name"] for t in names(c)["treatments"]]


def test_add_a_custom_treatment_and_use_it(env):
    c, db, orgs = env
    r = commit(c, "treatment_add", name="  Teeth   whitening  kit ")
    assert r.status_code == 200
    assert "Teeth whitening kit" in [t["name"] for t in names(c)["treatments"]]
    assert commit(c, "treatment_add", name="teeth whitening KIT").status_code == 409      # duplicate, any case
    pid = q(db, "select id from patients where organization_id=? and name='Arjun Menon'", orgs["smilecraft"])[0][0]
    assert commit(c, "episode_start", patient_id=pid, treatment="teeth whitening kit").status_code == 200
    # it belongs to this clinic only
    assert "Teeth whitening kit" not in [t["name"] for t in names(c, "derm")["treatments"]]


def test_catalog_edits_are_audited_and_validated(env):
    c, db, orgs = env
    commit(c, "treatment_add", name="Night guard")
    commit(c, "treatment_retire", name="Night guard")
    tid = str(q(db, "select id from clinic_treatments where name='Night guard'")[0][0])      # audited by stable id, not by name
    actions = [r[0] for r in q(db, "select action from audit_logs where entity_id=? order by seq", tid)]
    assert actions == ["treatment.added", "treatment.retired"]
    assert commit(c, "treatment_add", name="x").status_code == 422 and commit(c, "treatment_add", name="y" * 61).status_code == 422
    assert commit(c, "treatment_retire", name="Not in list").status_code == 404
    assert commit(c, "treatment_add", "bad-code", name="Night guard").status_code == 401


def test_the_last_active_treatment_cannot_be_retired(env):
    c, db, orgs = env
    active = [t["name"] for t in names(c)["treatments"]]
    for n in active[:-1]:
        assert commit(c, "treatment_retire", name=n).status_code == 200
    r = commit(c, "treatment_retire", name=active[-1])
    assert r.status_code == 409 and "at least one" in r.json()["detail"]["message"]


# ------------------------------------------------------------------ master data tables
def clinic_rows(db, slug):
    return q(db, "SELECT t.name, t.active, t.source, t.master_treatment_id IS NOT NULL FROM clinic_treatments t "
                 "JOIN organizations o ON o.id=t.organization_id WHERE o.slug=? ORDER BY t.name", slug)


def wipe_catalog(db):
    """The generated dataset already has categories assigned; some tests need a database that has none yet."""
    with pg.connect(db) as conn:
        conn.execute("UPDATE treatment_episodes SET clinic_treatment_id = NULL")
        conn.execute("DELETE FROM clinic_treatments")
        conn.execute("DELETE FROM clinic_settings")


def run_admin(db, *argv):
    out = []
    code = admin.run(["--db", str(db), *argv], out=out.append)
    return code, "\n".join(out)


def test_master_tables_are_seeded_from_the_reviewed_file(env):
    c, db, orgs = env
    cats = dict(q(db, "select key, label from treatment_categories"))
    assert cats == {"dental": "Dental", "dermatology": "Dermatology", "physiotherapy": "Physiotherapy", "general": "General"}
    assert q(db, "select category, count(*) from master_treatments group by 1 order by 1") == \
        [("dental", 10), ("dermatology", 7), ("general", 2), ("physiotherapy", 6)]
    assert dict(q(db, "select o.slug, s.category from clinic_settings s join organizations o on o.id=s.organization_id")) == \
        {"smilecraft": "dental", "clearskin": "dermatology", "motionworks": "physiotherapy"}


def test_every_treatment_already_in_the_data_is_a_master_treatment(env):
    c, db, orgs = env
    for slug in orgs:
        unlinked = [r for r in clinic_rows(db, slug) if not r[3]]
        assert unlinked == [], (slug, unlinked)          # the seed file covers everything the demo clinics already use


def test_clinic_lists_are_linked_to_master_and_the_api_says_so(env):
    c, db, orgs = env
    d = names(c)
    assert all(t["from_master"] and t["source"] == "standard" for t in d["treatments"])
    commit(c, "treatment_add", name="Night guard")
    night = next(t for t in names(c, all_=True)["treatments"] if t["name"] == "Night guard")
    assert night["from_master"] is False and night["source"] == "custom"


def test_a_clinic_unknown_to_the_seed_falls_back_to_general(clone_db, org_ids):
    db = clone_db()
    wipe_catalog(db)
    seed = catalog.load_seed()
    seed["clinic_categories"] = {"smilecraft": "dental"}                 # the other two clinics are not mapped
    CommandService(db, org_ids, master_data=seed)
    got = dict(q(db, "select o.slug, s.category from clinic_settings s join organizations o on o.id=s.organization_id"))
    assert got["clearskin"] == "general" and got["motionworks"] == "general" and got["smilecraft"] == "dental"


def test_reloading_is_idempotent_and_keeps_staff_decisions(env):
    c, db, orgs = env
    commit(c, "treatment_retire", name="Veneers")                          # clinic decision
    before = (q(db, "select count(*) from master_treatments")[0][0], clinic_rows(db, "smilecraft"))
    for _ in range(2):
        CommandService(db, orgs)                                           # = application restart
    assert (q(db, "select count(*) from master_treatments")[0][0], clinic_rows(db, "smilecraft")) == before
    assert dict((r[0], r[1]) for r in clinic_rows(db, "smilecraft"))["Veneers"] == 0   # still retired


def test_reload_updates_labels_but_never_resurrects_retired_master_treatments(env):
    c, db, orgs = env
    run_admin(db, "retire-master", "dental", "Veneers")
    seed = catalog.load_seed()
    seed["categories"][0]["label"] = "Dental care"
    with pg.connect(db) as conn:
        catalog.load_master(conn, seed)
    assert q(db, "select label from treatment_categories where key='dental'") == [("Dental care",)]
    assert q(db, "select active from master_treatments where category='dental' and name='Veneers'") == [(0,)]


def test_a_new_master_treatment_reaches_every_clinic_of_that_category_only(env):
    c, db, orgs = env
    code, out = run_admin(db, "add-master", "dental", "Night guard")
    assert code == 0 and "offered to 1 clinic" in out
    assert ("Night guard", 1, "default", 1) in clinic_rows(db, "smilecraft")
    assert not any(r[0] == "Night guard" for r in clinic_rows(db, "clearskin") + clinic_rows(db, "motionworks"))
    assert "Night guard" in [t["name"] for t in names(c)["treatments"]]                 # visible in the forms straight away
    assert run_admin(db, "add-master", "dental", "night GUARD")[0] == 0                  # idempotent, any case
    assert q(db, "select count(*) from master_treatments where name='Night guard'")[0][0] == 1


def test_propagation_respects_a_clinics_retirement_and_adopts_its_custom_entries(env):
    c, db, orgs = env
    commit(c, "treatment_add", name="Night guard")                                       # clinic's own entry first
    commit(c, "treatment_add", name="Retainer")
    commit(c, "treatment_retire", name="Retainer")                                       # and a retired one
    run_admin(db, "add-master", "dental", "Night guard")
    run_admin(db, "add-master", "dental", "Retainer")
    rows = {r[0]: r for r in clinic_rows(db, "smilecraft")}
    assert rows["Night guard"][3] == 1 and rows["Night guard"][2] == "custom"            # custom entry became the master one
    assert rows["Retainer"][1] == 0 and rows["Retainer"][3] == 1                          # still retired, but linked


def test_retiring_a_master_treatment_does_not_remove_it_from_clinics(env):
    c, db, orgs = env
    code, out = run_admin(db, "retire-master", "dental", "Crown")
    assert code == 0 and "clinics keep their own entries" in out
    assert "Crown" in [t["name"] for t in names(c)["treatments"]]
    assert run_admin(db, "retire-master", "dental", "Crown")[1] == "nothing to retire"


def test_changing_a_clinics_category_adds_the_new_list_and_keeps_the_old(env):
    c, db, orgs = env
    code, out = run_admin(db, "set-category", "smilecraft", "general")
    assert code == 0
    got = {r[0] for r in clinic_rows(db, "smilecraft")}
    assert {"Follow-up care", "Consultation"} <= got and {"Root canal", "Braces"} <= got


def test_admin_errors_exit_non_zero_and_change_nothing(env):
    c, db, orgs = env
    before = (q(db, "select count(*) from master_treatments")[0][0], q(db, "select category from clinic_settings order by organization_id"))
    for argv in (["add-master", "nonsense", "Crown"], ["add-master", "dental", "x"], ["set-category", "smilecraft", "nonsense"],
                 ["set-category", "ghost-clinic", "dental"]):
        code, out = run_admin(db, *argv)
        assert code == 1 and out.startswith("error:"), argv
    assert before == (q(db, "select count(*) from master_treatments")[0][0], q(db, "select category from clinic_settings order by organization_id"))


def test_admin_list_and_load(env):
    c, db, orgs = env
    code, out = run_admin(db, "list")
    assert code == 0 and "dental" in out and "clinic smilecraft" in out and "category=dermatology" in out
    assert run_admin(db, "load-master")[0] == 0


def test_applying_the_schema_is_idempotent_and_skipped_when_nothing_changed(clone_db):
    from retainiq.data import master_data
    db = clone_db()
    c = pg.connect(db)
    fp = master_data.schema_fingerprint()
    assert c.execute("select value from rq_meta where key='schema_fingerprint'").fetchone() == (fp,)
    c.execute(master_data.SCHEMA_PATH.read_text())               # the script itself can run again and again
    c.execute(master_data.SCHEMA_PATH.read_text())
    c.execute("drop view patients_v1")                           # damage that the fingerprint check would not notice ...
    master_data.apply_schema(c)
    assert pg.query(db, "select to_regclass('public.patients_v1') is null") == [(True,)]
    c.execute("update rq_meta set value = 'stale' where key='schema_fingerprint'")       # ... until the schema or views change
    master_data.apply_schema(c)
    assert pg.query(db, "select to_regclass('public.patients_v1') is not null") == [(True,)]
    assert c.execute("select value from rq_meta where key='schema_fingerprint'").fetchone() == (fp,)
    c.close()


def test_the_schema_can_be_applied_to_a_brand_new_database(empty_db):
    from retainiq.data import master_data
    db = empty_db()
    c = pg.connect(db)
    master_data.apply_schema(c)
    master_data.apply_schema(c)
    assert c.execute("select count(*) from organizations").fetchone() == (0,)
    from retainiq.data.platform_views import PLATFORM_VIEWS
    from retainiq.data.views import VIEWS
    found = {r[0] for r in c.execute("select table_name from information_schema.views where table_schema='public' and table_name like '%_v1'").fetchall()}
    assert found == set(VIEWS) | set(PLATFORM_VIEWS)
    c.close()


@pytest.mark.parametrize("mutate,message", [
    (lambda d: d["categories"].pop(), "fallback category"),
    (lambda d: d["categories"][0]["treatments"].append("crown"), "duplicate treatment"),
    (lambda d: d["categories"][0]["treatments"].append("x"), "bad or duplicate treatment"),
    (lambda d: d["categories"][0]["treatments"].append("y" * 61), "bad or duplicate treatment"),
    (lambda d: d["categories"][0].update(key="Dental!"), "category key"),
    (lambda d: d["categories"][1].update(key="dental"), "category key"),
    (lambda d: d["categories"][0].update(label=" "), "needs a label"),
    (lambda d: d["clinic_categories"].update(zz="nonsense"), "unknown category"),
    (lambda d: d.update(categories=[]), "non-empty"),
])
def test_seed_validation(mutate, message):
    seed = catalog.load_seed()
    mutate(seed)
    with pytest.raises(ValueError, match=message):
        catalog.validate_seed(seed)


def test_the_repo_seed_file_is_valid():
    seed = catalog.load_seed()
    assert {c["key"] for c in seed["categories"]} >= {"dental", "dermatology", "physiotherapy", "general"}
