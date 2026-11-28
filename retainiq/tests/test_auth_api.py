import json
from retainiq.data import db as pg
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from retainiq.agent.loop import LLMReply
from retainiq.web.app import create_app
from retainiq.web.service import ChatService

TODAY = date(2026, 10, 26)
PW = "correct-horse-battery-1"


class StubLLM:
    def complete(self, messages, response_format):
        return LLMReply(json.dumps({"action": "final_answer", "answer": "ok"}), 5)


class World:
    def __init__(self, clone_db, org_ids, **svc_kwargs):
        self.db = clone_db()
        self.orgs = org_ids
        self.svc = ChatService(llm=StubLLM(), dsn=self.db, tenants=org_ids, access_codes={}, allow_demo_codes=False,
                               scrypt_n=1024, today=lambda: TODAY, **svc_kwargs)
        self.app = create_app(self.svc)
        with pg.connect(self.db) as c:          # start every clinic from an empty team: no seeded owners
            c.execute("UPDATE reminders SET assigned_user_id = NULL")
            c.execute("DELETE FROM organization_members")

    def q(self, sql, *a):
        return pg.query(self.db, sql, *a)

    def user(self, email, role="staff", slug="smilecraft", name=None, temp=False):
        self.svc.users.bootstrap_clinic_user(slug, email, name or email.split("@")[0].title() + " Person", role, PW)
        if not temp:
            with pg.connect(self.db) as c:
                c.execute("UPDATE user_credentials SET must_change_password = 0 WHERE user_id = (SELECT id FROM users WHERE email = ?)", (email,))
        return email

    def platform_admin(self, email="root@platform.test"):
        self.svc.users.bootstrap_platform_admin(email, "Root Admin", PW)
        with pg.connect(self.db) as c:
            c.execute("UPDATE user_credentials SET must_change_password = 0 WHERE user_id = (SELECT id FROM users WHERE email = ?)", (email,))
        return email

    def client(self, email=None, pw=PW):
        c = TestClient(self.app)
        if email:
            r = c.post("/api/auth/login", json={"email": email, "password": pw})
            assert r.status_code == 200, r.text
            c.headers["X-CSRF-Token"] = r.json()["csrf"]
            c.login = r.json()
        return c


@pytest.fixture
def world(clone_db, org_ids):
    return World(clone_db, org_ids)


def uid(world, email):
    return world.q("select id from users where email=?", email)[0][0]


# ---------------------------------------------------------------- demo codes are off by default
def test_shared_codes_are_ignored_unless_demo_mode_is_on(clone_db, org_ids):
    w = World(clone_db, org_ids)
    w.svc.access_codes, w.svc.admin_codes = {"a-demo-code": "smilecraft"}, {"admin-demo-code-1": "bob"}   # configured, but switched off
    c = TestClient(w.app)
    assert c.get("/api/config").json() == {"demo_codes": False}
    for h in ({"X-Access-Code": "a-demo-code"}, {"X-Access-Code": "admin-demo-code-1"}):
        assert c.get("/api/dashboard", headers=h).status_code == 401 and c.get("/api/admin/overview", headers=h).status_code == 401
    w.svc.allow_demo_codes = True
    assert c.get("/api/config").json() == {"demo_codes": True} and c.get("/api/dashboard", headers={"X-Access-Code": "a-demo-code"}).status_code == 200


def test_demo_principals_cannot_manage_users(clone_db, org_ids):
    w = World(clone_db, org_ids)
    w.svc.access_codes, w.svc.allow_demo_codes = {"a-demo-code": "smilecraft"}, True
    h = {"X-Access-Code": "a-demo-code"}
    c = TestClient(w.app)
    assert c.get("/api/users", headers=h).status_code == 403
    assert c.post("/api/users", headers=h, json={"email": "x@y.test", "name": "Xy Zed", "role": "staff"}).status_code == 403


# ---------------------------------------------------------------- login, cookie, headers
def test_login_sets_a_hardened_cookie_and_returns_the_session(world):
    world.user("s@smile.test", "staff")
    c = TestClient(world.app)
    r = c.post("/api/auth/login", json={"email": "S@Smile.test", "password": PW})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "rq_session=" in cookie and "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie and "max-age=43200" in cookie
    assert "secure" not in cookie                                         # plain http in development
    j = r.json()
    assert j["role"] == "staff" and j["clinic"]["slug"] == "smilecraft" and j["user"]["email"] == "s@smile.test" and j["csrf"]
    assert j["must_change_password"] is False and "agent.ask" not in j["permissions"] and "dashboard.view" in j["permissions"]
    assert "rq_session" not in r.text                                     # the token is only in the cookie, never in the body
    assert r.headers["cache-control"] == "no-store"


def test_the_cookie_is_secure_on_https_and_when_forced(world, monkeypatch):
    world.user("s@smile.test", "staff")
    r = TestClient(world.app).post("/api/auth/login", json={"email": "s@smile.test", "password": PW}, headers={"X-Forwarded-Proto": "https"})
    assert "secure" in r.headers["set-cookie"].lower()
    monkeypatch.setenv("COOKIE_SECURE", "1")
    r = TestClient(world.app).post("/api/auth/login", json={"email": "s@smile.test", "password": PW})
    assert "secure" in r.headers["set-cookie"].lower()


def test_security_headers_on_pages_and_api(world):
    c = TestClient(world.app)
    for path in ("/", "/healthz", "/api/config", "/api/me"):
        r = c.get(path)
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
        assert r.headers["referrer-policy"] == "no-referrer"
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "default-src 'self'" in csp and "base-uri 'none'" in csp
    assert c.get("/api/config").headers["cache-control"] == "no-store"


def test_failed_logins_are_generic_rate_limited_and_lock_the_account(world):
    world.user("s@smile.test", "staff")
    c = TestClient(world.app)
    bad = [c.post("/api/auth/login", json={"email": e, "password": p}) for e, p in
           (("nobody@x.test", PW), ("s@smile.test", "wrong-password-123"))]
    assert {r.status_code for r in bad} == {401} and len({r.json()["detail"] for r in bad}) == 1
    assert "rq_session" not in "".join(r.headers.get("set-cookie", "") for r in bad)
    world.svc.auth.email_limiter = type(world.svc.auth.email_limiter)(100, 600)
    for _ in range(4):
        c.post("/api/auth/login", json={"email": "s@smile.test", "password": "wrong-password-123"})
    assert c.post("/api/auth/login", json={"email": "s@smile.test", "password": PW}).status_code == 401      # locked now


def test_login_rate_limit_returns_429(world):
    world.user("s@smile.test", "staff")
    c = TestClient(world.app)
    codes = [c.post("/api/auth/login", json={"email": "s@smile.test", "password": "wrong-password-123"}).status_code for _ in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]


# ---------------------------------------------------------------- sessions and CSRF
def test_no_cookie_bad_cookie_logout_and_csrf(world):
    world.user("s@smile.test", "staff")
    assert TestClient(world.app).get("/api/dashboard").status_code == 401
    bad = TestClient(world.app)
    bad.cookies.set("rq_session", "forged-token")
    assert bad.get("/api/dashboard").status_code == 401
    c = world.client("s@smile.test")
    assert c.get("/api/dashboard").status_code == 200
    body = {"proposal_id": str(uuid.uuid4()), "kind": "lead", "fields": {}}
    no_csrf = TestClient(world.app)
    no_csrf.cookies.update(c.cookies)                                      # same session, but without the CSRF header
    assert no_csrf.post("/api/commit", json=body).status_code == 403 and "CSRF" in no_csrf.post("/api/commit", json=body).json()["detail"]
    no_csrf.headers["X-CSRF-Token"] = "wrong"
    assert no_csrf.post("/api/commit", json=body).status_code == 403
    assert c.post("/api/commit", json=body).status_code != 403              # right token: reaches validation (422)
    assert no_csrf.get("/api/dashboard").status_code == 200                 # reads never need the token
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/dashboard").status_code == 401                        # the server-side session is gone, not just the cookie


def test_logout_everywhere_and_cross_device_sessions(world):
    world.user("s@smile.test", "staff")
    a, b = world.client("s@smile.test"), world.client("s@smile.test")
    assert a.post("/api/auth/logout-all").status_code == 200
    assert a.get("/api/me").status_code == 401 and b.get("/api/me").status_code == 401


# ---------------------------------------------------------------- the role matrix: every endpoint
PID = "00000000-0000-4000-8000-000000000001"
ENDPOINTS = [   # (method, url, body, lowest role that may call it)
    ("get", "/api/dashboard", None, "staff"),
    ("get", "/api/patients?q=ab", None, "staff"),
    ("get", f"/api/patients/{PID}", None, "staff"),
    ("get", f"/api/patients/{PID}/episodes", None, "staff"),
    ("get", "/api/treatments", None, "staff"),
    ("get", "/api/treatments?all=true", None, "admin"),
    ("post", "/api/draft", {"question": "book arjun"}, "staff"),
    ("post", "/api/chat", {"question": "how many patients?"}, "clinician"),
    ("post", f"/api/reminders/{PID}/prepare", None, "staff"),
    ("post", f"/api/reminders/{PID}/sent", {"key": PID, "channel": "whatsapp"}, "staff"),
    ("get", "/api/users", None, "admin"),
    ("post", "/api/users", {"email": "nobody@x.test", "name": "No Body", "role": "staff"}, "admin"),
    ("post", f"/api/users/{PID}/role", {"role": "staff"}, "admin"),
    ("post", f"/api/users/{PID}/active", {"active": False}, "admin"),
    ("post", f"/api/users/{PID}/reset-password", None, "admin"),
]
RANK = {"staff": 0, "clinician": 1, "admin": 2, "owner": 3}


@pytest.mark.parametrize("role", ["staff", "clinician", "admin", "owner"])
def test_every_endpoint_enforces_the_role_matrix(world, role):
    world.user(f"{role}@smile.test", role)
    c = world.client(f"{role}@smile.test")
    for method, url, body, lowest in ENDPOINTS:
        r = getattr(c, method)(url, **({"json": body} if body else {}))
        allowed = RANK[role] >= RANK[lowest]
        assert (r.status_code == 403) == (not allowed), (role, method, url, r.status_code, r.text[:80])


COMMITS = {  # kind -> (lowest role, fields that pass the permission check; validation may still say 422)
    "appointment": ("staff", {}), "lead": ("staff", {}), "patient": ("staff", {}), "followup": ("staff", {}), "visit": ("staff", {}),
    "visit_outcome": ("staff", {}), "followup_done": ("staff", {}), "consent": ("staff", {}),
    "episode_start": ("clinician", {}), "episode_stage": ("clinician", {}), "episode_close": ("clinician", {}),
    "treatment_add": ("admin", {}), "treatment_retire": ("admin", {}),
}


@pytest.mark.parametrize("role", ["staff", "clinician", "admin", "owner"])
def test_every_write_command_enforces_the_role_matrix(world, role):
    world.user(f"{role}@smile.test", role)
    c = world.client(f"{role}@smile.test")
    for kind, (lowest, fields) in COMMITS.items():
        r = c.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields})
        assert (r.status_code == 403) == (RANK[role] < RANK[lowest]), (role, kind, r.status_code)


@pytest.mark.parametrize("kind", ["visit", "visit_outcome"])
def test_a_final_visit_needs_treatment_rights_as_well(world, kind):
    world.user("staff@smile.test", "staff")
    world.user("clin@smile.test", "clinician")
    fields = {"complete_treatment": True}
    staff, clin = world.client("staff@smile.test"), world.client("clin@smile.test")
    body = {"proposal_id": str(uuid.uuid4()), "kind": kind, "fields": fields}
    assert staff.post("/api/commit", json=body).status_code == 403          # completing a treatment is a clinician's decision
    assert clin.post("/api/commit", json=body).status_code == 422           # allowed: it only fails validation
    assert staff.post("/api/commit", json={**body, "fields": {}}).status_code == 422


def test_unknown_commit_kinds_still_need_a_clinic_session(world):
    world.user("staff@smile.test", "staff")
    assert world.client("staff@smile.test").post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": "nonsense", "fields": {}}).status_code == 422
    assert TestClient(world.app).post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": "nonsense", "fields": {}}).status_code == 401


def test_a_role_change_applies_to_the_live_session_immediately(world):
    world.user("s@smile.test", "staff")
    c = world.client("s@smile.test")
    assert c.post("/api/chat", json={"question": "x"}).status_code == 403
    with pg.connect(world.db) as conn:
        conn.execute("UPDATE organization_members SET role='clinician'")
    r = c.post("/api/chat", json={"question": "how many patients?"})
    assert r.status_code == 200 and r.json()["answer"] == "ok"
    with pg.connect(world.db) as conn:
        conn.execute("UPDATE users SET status='disabled'")
    assert c.get("/api/me").status_code == 401                              # a disabled person is out at once


# ---------------------------------------------------------------- temporary passwords
def test_a_temporary_password_must_be_changed_before_anything_else(world):
    world.user("n@smile.test", "owner", temp=True)
    c = TestClient(world.app)
    r = c.post("/api/auth/login", json={"email": "n@smile.test", "password": PW})
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    c.headers["X-CSRF-Token"] = r.json()["csrf"]
    blocked = c.get("/api/dashboard")
    assert blocked.status_code == 403 and blocked.json()["detail"]["must_change_password"] is True
    assert c.get("/api/me").status_code == 200                                # the page can still learn it must ask
    assert c.post("/api/auth/change-password", json={"current": "wrong-current-pass", "new": "a-brand-new-passphrase-1"}).status_code == 403
    assert c.post("/api/auth/change-password", json={"current": PW, "new": "short"}).status_code == 422
    assert c.post("/api/auth/change-password", json={"current": PW, "new": "a-brand-new-passphrase-1"}).status_code == 200
    assert c.get("/api/dashboard").status_code == 200
    assert TestClient(world.app).post("/api/auth/login", json={"email": "n@smile.test", "password": PW}).status_code == 401


# ---------------------------------------------------------------- clinics and tenancy
def test_several_clinics_require_a_choice_and_data_follows_it(world):
    world.user("multi@x.test", "admin", "smilecraft")
    world.svc.users.bootstrap_clinic_user("clearskin", "multi@x.test", "Multi Person", "staff", PW)
    with pg.connect(world.db) as conn:
        conn.execute("UPDATE user_credentials SET must_change_password = 0")
    c = world.client("multi@x.test")
    assert c.login["needs_clinic"] is True and c.login["role"] == "none" and c.login["permissions"] == []
    r = c.get("/api/dashboard")
    assert r.status_code == 409 and r.json()["detail"]["needs_clinic"] is True
    assert c.post("/api/auth/switch-clinic", json={"slug": "motionworks"}).status_code == 403          # not a member there
    smile = c.post("/api/auth/switch-clinic", json={"slug": "smilecraft"}).json()
    assert smile["role"] == "admin" and smile["clinic"]["slug"] == "smilecraft"
    work = lambda d: (d["followups"]["total"], d["awaiting_outcome"]["total"], d["kpis"]["upcoming_7d"], d["kpis"]["overdue_followups"], [u["patient_id"] for u in d["upcoming"]])
    d1 = work(c.get("/api/dashboard").json())              # operational figures: they are what every role receives
    skin = c.post("/api/auth/switch-clinic", json={"slug": "clearskin"}).json()
    assert skin["role"] == "staff" and work(c.get("/api/dashboard").json()) != d1         # the clinic comes from the session
    assert c.get("/api/users").status_code == 403                                                        # staff there, even though admin elsewhere


def test_a_user_cannot_read_another_clinics_patient(world):
    world.user("s@smile.test", "staff", "smilecraft")
    other = world.q("select id from patients where organization_id=? limit 1", world.orgs["clearskin"])[0][0]
    c = world.client("s@smile.test")
    assert c.get(f"/api/patients/{other}").status_code == 404 and c.get(f"/api/patients/{other}/episodes").status_code == 404


# ---------------------------------------------------------------- platform administrators
def test_platform_admins_manage_master_data_and_nothing_else(world):
    world.platform_admin()
    world.user("own@smile.test", "owner")
    root, owner = world.client("root@platform.test"), world.client("own@smile.test")
    assert root.login["role"] == "platform_admin" and root.login["clinic"] is None and root.login["permissions"] == ["platform.admin"]
    assert root.get("/api/admin/overview").status_code == 200
    for method, url, body in (("get", "/api/dashboard", None), ("get", "/api/patients?q=ab", None), ("post", "/api/chat", {"question": "x"}),
                              ("get", "/api/users", None), ("get", "/api/treatments", None)):
        assert getattr(root, method)(url, **({"json": body} if body else {})).status_code == 403, url
    assert owner.get("/api/admin/overview").status_code == 403                # not even a clinic owner
    r = root.post("/api/admin/master-treatments", json={"category": "dental", "name": "Night guard"})
    assert r.status_code == 200
    assert root.get("/api/admin/audit").json()[0]["actor"] == "admin:root@platform.test"                # a person, not a shared label


def test_admin_endpoints_need_the_csrf_token_too(world):
    world.platform_admin()
    root = world.client("root@platform.test")
    del root.headers["X-CSRF-Token"]
    assert root.post("/api/admin/categories", json={"key": "ortho", "label": "Orthodontics"}).status_code == 403


# ---------------------------------------------------------------- who did it
def test_writes_are_attributed_to_the_person(world):
    world.user("s@smile.test", "staff", name="Sam Staff")
    me = uid(world, "s@smile.test")
    c = world.client("s@smile.test")
    pid = world.q("select id from patients where organization_id=? and name='Arjun Menon'", world.orgs["smilecraft"])[0][0]
    r = c.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": "appointment",
                                    "fields": {"patient_id": pid, "date": "2026-11-05", "time": "10:00"}})
    assert r.status_code == 200
    vid = r.json()["entity_id"]
    assert world.q("select created_by_user_id from visits where id=?", vid) == [(me,)]
    assert world.q("select user_id from audit_logs where entity_id=? and action='appointment.created'", vid) == [(me,)]
    lead = c.post("/api/commit", json={"proposal_id": str(uuid.uuid4()), "kind": "lead", "fields": {"name": "Meera K", "phone": "9876543210"}}).json()["entity_id"]
    assert world.q("select created_by_user_id from leads where id=?", lead) == [(me,)]
    c.get(f"/api/patients/{pid}")
    assert world.q("select user_id from audit_logs where action='patient.viewed' and entity_id=?", pid) == [(me,)]


# ---------------------------------------------------------------- team management over HTTP
def test_team_management_flow(world):
    world.user("own@smile.test", "owner")
    world.user("adm@smile.test", "admin")
    world.user("s@smile.test", "staff")
    world.user("other@skin.test", "owner", "clearskin")
    adm = world.client("adm@smile.test")
    listing = adm.get("/api/users").json()
    assert {u["email"] for u in listing} == {"own@smile.test", "adm@smile.test", "s@smile.test"}           # only this clinic
    r = adm.post("/api/users", json={"email": "new@smile.test", "name": "New Person", "role": "clinician"})
    assert r.status_code == 200 and r.json()["temp_password"] and r.json()["role"] == "clinician"
    assert adm.post("/api/users", json={"email": "boss@smile.test", "name": "Boss Person", "role": "owner"}).status_code == 403
    assert adm.post("/api/users", json={"email": "new@smile.test", "name": "Dup Person", "role": "staff"}).status_code == 409
    new_id = r.json()["user_id"]
    assert adm.post(f"/api/users/{new_id}/role", json={"role": "staff"}).json()["role"] == "staff"
    assert adm.post(f"/api/users/{uid(world, 'own@smile.test')}/role", json={"role": "staff"}).status_code == 403   # an admin cannot touch the owner
    assert adm.post(f"/api/users/{uid(world, 'other@skin.test')}/active", json={"active": False}).status_code == 404  # another clinic's person
    temp = adm.post(f"/api/users/{new_id}/reset-password").json()["temp_password"]
    assert TestClient(world.app).post("/api/auth/login", json={"email": "new@smile.test", "password": temp}).status_code == 200
    assert adm.post(f"/api/users/{new_id}/active", json={"active": False}).status_code == 200
    assert TestClient(world.app).post("/api/auth/login", json={"email": "new@smile.test", "password": temp}).status_code == 403
    assert world.client("s@smile.test").get("/api/users").status_code == 403
