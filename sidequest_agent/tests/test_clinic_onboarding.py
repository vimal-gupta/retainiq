import json
from shared.retainiq_data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from sidequest_agent import admin
from sidequest_agent.agent.loop import LLMReply
from sidequest_agent.transactions.tenants import TenantRegistry
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService
from shared.retainiq_data import master_data

TODAY = date(2026, 10, 26)
PW = "correct-horse-battery-1"
NEW = {"slug": "brightsmile", "name": "Bright Smile Dental", "category": "dental",
       "owner_email": "Owner@BrightSmile.test", "owner_name": "Bea Owner"}


class StubLLM:
    def complete(self, messages, response_format):
        return LLMReply(json.dumps({"action": "final_answer", "answer": "ok"}), 5)


@pytest.fixture
def world(dsn, clone_db):
    db = clone_db()
    tenants = TenantRegistry(db)                      # as in production: finds clinics created after startup
    svc = ChatService(llm=StubLLM(), dsn=db, tenants=tenants, access_codes={}, allow_demo_codes=False, scrypt_n=1024, today=lambda: TODAY)
    svc.users.bootstrap_platform_admin("root@platform.test", "Root Admin", PW)
    with pg.connect(db) as c:
        c.execute("UPDATE user_credentials SET must_change_password = 0")
    app = create_app(svc)

    class W:
        pass
    w = W()
    w.db, w.svc, w.app, w.tenants = db, svc, app, tenants
    w.q = lambda sql, *a: pg.query(db, sql, *a)

    def client(email, pw=PW):
        c = TestClient(app)
        r = c.post("/api/auth/login", json={"email": email, "password": pw})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = r.json()["csrf"]
        c.login = r.json()
        return c
    w.client = client
    w.root = client("root@platform.test")
    return w


def onboard(w, **over):
    return w.root.post("/api/admin/clinics", json={**NEW, **over})


# ---------------------------------------------------------------- the data model operation
def test_create_clinic_builds_the_organization_category_and_treatment_list(clone_db):
    db = clone_db()
    c = pg.connect(db)
    org = master_data.create_clinic(c, "  Bright-Smile ", "  Bright   Smile ", "dental", timezone="Asia/Kolkata", currency="INR")
    assert c.execute("select slug, name, timezone, currency_code, status from organizations where id=?", (org,)).fetchone() == \
        ("bright-smile", "Bright Smile", "Asia/Kolkata", "INR", "active")
    assert c.execute("select category from clinic_settings where organization_id=?", (org,)).fetchone() == ("dental",)
    own = {r[0] for r in c.execute("select name from clinic_treatments where organization_id=? and active=1 and master_treatment_id is not null", (org,))}
    master = {r[0] for r in c.execute("select name from master_treatments where category='dental' and active=1")}
    assert own == master and len(own) == 10                                      # exactly the category's treatments, all linked


@pytest.mark.parametrize("kw,message", [
    (dict(slug="ab"), "slug"), (dict(slug="Has Space"), "slug"), (dict(slug="9starts-with-digit"), "slug"), (dict(slug="x" * 41), "slug"),
    (dict(name="x"), "name"), (dict(name="y" * 101), "name"), (dict(category="nonsense"), "category"),
    (dict(timezone="Mars/Olympus"), "timezone"), (dict(currency="rupees"), "currency"), (dict(currency="inr"), "currency"),
])
def test_create_clinic_validation(clone_db, kw, message):
    db = clone_db()
    c = pg.connect(db)
    n = c.execute("select count(*) from organizations").fetchone()[0]
    args = dict(slug="good-slug", name="Good Name", category="dental", timezone="Asia/Kolkata", currency="INR")
    args.update(kw)
    with pytest.raises(ValueError, match=message):
        master_data.create_clinic(c, args["slug"], args["name"], args["category"], timezone=args["timezone"], currency=args["currency"])
    assert c.execute("select count(*) from organizations").fetchone()[0] == n


def test_a_duplicate_slug_is_refused_whatever_its_case(clone_db):
    db = clone_db()
    c = pg.connect(db)
    with pytest.raises(master_data.AlreadyExists):
        master_data.create_clinic(c, "SmileCraft", "Another Smilecraft", "dental")


# ---------------------------------------------------------------- the registry
def test_the_registry_finds_clinics_created_after_startup(clone_db):
    db = clone_db()
    reg = TenantRegistry(db)
    assert "later" not in reg and reg.get("later") is None
    with pytest.raises(KeyError):
        reg["later"]
    with pg.connect(db) as c:
        c.execute("INSERT INTO organizations (id, name, slug) VALUES ('org-later', 'Later Clinic', 'later')")
    assert "later" in reg and reg["later"] == "org-later" and reg.get("later") == "org-later" and dict.__contains__(reg, "later")
    assert "smilecraft" in reg and len(reg) >= 4


# ---------------------------------------------------------------- onboarding over HTTP
def test_a_platform_admin_onboards_a_clinic_and_its_owner(world):
    r = onboard(world)
    assert r.status_code == 200
    j = r.json()
    assert (j["slug"], j["name"], j["category"], j["owner_email"]) == ("brightsmile", "Bright Smile Dental", "dental", "owner@brightsmile.test")
    assert len(j["temp_password"]) == 16 and j["existing_account"] is False and "organization_id" not in j
    assert world.q("select count(*) from organization_members m join users u on u.id=m.user_id where u.email='owner@brightsmile.test' and m.role='owner'") == [(1,)]
    ov = {c["slug"]: c for c in world.root.get("/api/admin/overview").json()["clinics"]}
    assert ov["brightsmile"]["category"] == "dental" and ov["brightsmile"]["active_treatments"] == 10


def test_the_temporary_password_never_reaches_the_audit_trail(world):
    j = onboard(world).json()
    audit = world.root.get("/api/admin/audit").json()[0]
    assert (audit["action"], audit["target"], audit["actor"]) == ("clinic.created", "brightsmile", "admin:root@platform.test")
    assert j["temp_password"] not in json.dumps(audit) and "temp_password" not in audit["detail"]
    assert j["temp_password"] not in repr(world.q("select * from agent_platform_audit"))
    assert j["temp_password"] not in repr(world.q("select * from user_credentials"))                       # only a hash is stored
    assert audit["detail"]["owner_email"] == "owner@brightsmile.test"


def test_only_platform_admins_can_onboard_and_the_request_is_validated(world):
    owner = world.client("root@platform.test")
    onboard(world)
    world.svc.users.bootstrap_clinic_user("smilecraft", "o@smile.test", "Own Er", "owner", PW)
    with pg.connect(world.db) as c:
        c.execute("UPDATE user_credentials SET must_change_password = 0")
    clinic_owner = world.client("o@smile.test")
    assert clinic_owner.post("/api/admin/clinics", json={**NEW, "slug": "another-one"}).status_code == 403
    assert TestClient(world.app).post("/api/admin/clinics", json=NEW).status_code == 401
    no_csrf = TestClient(world.app)
    no_csrf.cookies.update(owner.cookies)
    assert no_csrf.post("/api/admin/clinics", json={**NEW, "slug": "x-clinic"}).status_code == 403
    assert onboard(world).status_code == 409                                                               # slug taken
    for bad in ({"slug": "NO"}, {"category": "nonsense"}, {"timezone": "Mars/Olympus"}, {"owner_email": "not-an-email"}, {"owner_name": "x"}):
        assert onboard(world, **{"slug": "fresh-clinic", **bad}).status_code == 422, bad
    assert world.q("select count(*) from organizations where slug in ('another-one','x-clinic','fresh-clinic')") == [(0,)]


def test_a_failed_owner_rolls_the_whole_clinic_back(world):
    n_orgs, n_users = world.q("select count(*) from organizations")[0][0], world.q("select count(*) from users")[0][0]
    r = onboard(world, owner_email="root@platform.test")                       # a platform admin cannot own a clinic
    assert r.status_code == 422
    assert world.q("select count(*) from organizations")[0][0] == n_orgs and world.q("select count(*) from users")[0][0] == n_users
    assert world.q("select count(*) from clinic_settings where organization_id not in (select id from organizations)") == [(0,)]
    assert "brightsmile" not in world.tenants
    assert onboard(world).status_code == 200                                    # and the slug is still free afterwards


def test_an_existing_person_can_own_a_new_clinic_and_keeps_their_password(world):
    world.svc.users.bootstrap_clinic_user("smilecraft", "multi@x.test", "Multi Person", "admin", PW)
    before = world.q("select password_hash from user_credentials where user_id=(select id from users where email='multi@x.test')")
    j = onboard(world, owner_email="multi@x.test").json()
    assert j["temp_password"] is None and j["existing_account"] is True
    assert world.q("select password_hash from user_credentials where user_id=(select id from users where email='multi@x.test')") == before


# ---------------------------------------------------------------- the new clinic works at once, from empty
def test_the_new_clinic_is_usable_immediately_and_starts_empty(world):
    j = onboard(world).json()
    owner = TestClient(world.app)
    r = owner.post("/api/auth/login", json={"email": "owner@brightsmile.test", "password": j["temp_password"]})
    assert r.status_code == 200 and r.json()["must_change_password"] is True and r.json()["clinic"]["slug"] == "brightsmile"   # no restart
    owner.headers["X-CSRF-Token"] = r.json()["csrf"]
    assert owner.post("/api/auth/change-password", json={"current": j["temp_password"], "new": "a-brand-new-passphrase-1"}).status_code == 200
    d = owner.get("/api/dashboard")
    assert d.status_code == 200
    k = d.json()["kpis"]
    assert (k["patients"], k["in_treatment"], k["high_lapse_open"], k["upcoming_7d"], k["overdue_followups"]) == (0, 0, 0, 0, 0)
    assert all(not d.json()[key] for key in ("attention", "upcoming", "overdue")) and d.json()["followups"]["total"] == 0
    assert d.json()["awaiting_outcome"]["total"] == 0 and len(d.json()["monthly"]) == 12
    assert owner.get("/api/patients?q=ab").json() == [] and owner.get("/api/users").status_code == 200
    t = owner.get("/api/treatments").json()
    assert t["category"] == "dental" and len(t["treatments"]) == 10 and "Root canal" in [x["name"] for x in t["treatments"]]


def test_the_first_booking_in_a_new_clinic_works_end_to_end(world):
    j = onboard(world).json()
    owner = TestClient(world.app)
    r = owner.post("/api/auth/login", json={"email": "owner@brightsmile.test", "password": j["temp_password"]})
    owner.headers["X-CSRF-Token"] = r.json()["csrf"]
    owner.post("/api/auth/change-password", json={"current": j["temp_password"], "new": "a-brand-new-passphrase-1"})
    root_treatment = next(t["id"] for t in owner.get("/api/treatments").json()["treatments"] if t["name"] == "Root canal")
    commit = lambda kind, **f: owner.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": f})
    b = commit("appointment", new_patient={"name": "First Patient", "phone": "9812345670"}, treatment_id=root_treatment, date="2026-10-28", time="10:00")
    assert b.status_code == 200
    d = owner.get("/api/dashboard").json()
    assert d["kpis"]["patients"] == 1 and d["kpis"]["upcoming_7d"] == 1 and d["upcoming"][0]["name"] == "First Patient"
    org = world.tenants["brightsmile"]
    assert world.q("select count(*) from treatment_episodes where organization_id=?", org) == [(1,)]
    assert world.q("select created_by_user_id is not null from visits where organization_id=?", org) == [(1,)]
    assert world.q("select count(*) from audit_logs where organization_id=?", org)[0][0] >= 2
    # the draft path also works from nothing
    dr = owner.post("/api/draft", json={"question": "Book Zed Nobody tomorrow at 4pm"})
    assert dr.status_code == 200


def test_clinics_stay_isolated_from_each_other(world):
    j = onboard(world).json()
    owner = TestClient(world.app)
    r = owner.post("/api/auth/login", json={"email": "owner@brightsmile.test", "password": j["temp_password"]})
    owner.headers["X-CSRF-Token"] = r.json()["csrf"]
    owner.post("/api/auth/change-password", json={"current": j["temp_password"], "new": "a-brand-new-passphrase-1"})
    smile_patient = world.q("select id from patients where organization_id=? limit 1", world.tenants["smilecraft"])[0][0]
    assert owner.get(f"/api/patients/{smile_patient}").status_code == 404
    assert owner.get("/api/dashboard").json()["kpis"]["patients"] == 0
    # treatment lists are independent copies: retiring one in the new clinic does not touch Smilecraft's
    assert owner.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": "treatment_retire", "fields": {"name": "Veneers"}}).status_code == 200
    assert world.q("select active from clinic_treatments where organization_id=? and name='Veneers'", world.tenants["smilecraft"]) == [(1,)]
    # and the new owner can bring in their own team
    r = owner.post("/api/users", json={"email": "staff@brightsmile.test", "name": "Sam Staff", "role": "staff"})
    assert r.status_code == 200 and r.json()["temp_password"]


def test_a_clinic_created_outside_the_running_app_is_still_usable(world):
    """Onboarding through the command line while the server is up: no restart."""
    out = []
    code = admin.run(["--db", str(world.db), "create-clinic", "--slug", "cli-clinic", "--name", "CLI Clinic", "--category", "dermatology",
                      "--owner-email", "own@cli.test", "--owner-name", "Cli Owner", "--password", PW], out=out.append)
    assert code == 0 and "created clinic cli-clinic" in out[0]
    assert "cli-clinic" in world.tenants
    c = TestClient(world.app)
    r = c.post("/api/auth/login", json={"email": "own@cli.test", "password": PW})
    assert r.status_code == 200 and r.json()["clinic"]["slug"] == "cli-clinic"
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    c.post("/api/auth/change-password", json={"current": PW, "new": "a-brand-new-passphrase-1"})
    assert c.get("/api/treatments").json()["category"] == "dermatology" and c.get("/api/dashboard").status_code == 200


# ---------------------------------------------------------------- command line
def test_cli_create_clinic_prints_a_one_time_password_and_reports_errors(world):
    out = []
    code = admin.run(["--db", str(world.db), "create-clinic", "--slug", "pt-clinic", "--name", "PT Clinic", "--category", "physiotherapy",
                      "--owner-email", "own@pt.test", "--owner-name", "Pat Owner"], out=out.append)
    text = "\n".join(out)
    assert code == 0 and "temporary password (shown once" in text
    temp = text.split("first sign-in): ")[1].strip()
    assert temp not in repr(world.q("select * from user_credentials"))
    for argv in (["--slug", "pt-clinic", "--name", "Dup", "--category", "dental"],                       # slug taken
                 ["--slug", "new-one", "--name", "Nope", "--category", "nonsense"],
                 ["--slug", "new-two", "--name", "Nope", "--category", "dental", "--timezone", "Mars/Olympus"],
                 ["--slug", "new-three", "--name", "Nope", "--category", "dental", "--password", "short"]):
        out = []
        assert admin.run(["--db", str(world.db), "create-clinic", *argv, "--owner-email", "o@x.test", "--owner-name", "O Wner"], out=out.append) == 1
        assert out[-1].startswith("error:")
    assert world.q("select count(*) from organizations where slug in ('new-one','new-two','new-three')") == [(0,)]
