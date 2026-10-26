from shared.retainiq_data import db as pg
from datetime import datetime, timedelta, timezone

import pytest

from sidequest_agent.auth import passwords
from sidequest_agent.auth.permissions import ROLES, commit_permissions, manageable_roles, role_permissions
from sidequest_agent.auth.service import GENERIC_FAILURE, AuthError, AuthService, hash_token
from sidequest_agent.auth.users import UserService

PW = "correct-horse-battery-1"


class Clock:
    def __init__(self):
        self.t = datetime(2026, 10, 26, 9, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def env(clone_db, org_ids):
    db = clone_db()
    clock = Clock()
    auth = AuthService(db, clock=clock, scrypt_n=1024)
    return auth, UserService(auth), clock, db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def user(users, email="owner@smile.test", role="owner", slug="smilecraft", pw=PW, name="Olive Owner"):
    users.bootstrap_clinic_user(slug, email, name, role, pw)
    return email


def login(auth, email, pw=PW, ip="1.2.3.4"):
    return auth.login(email, pw, ip=ip, user_agent="pytest")


# ---------------------------------------------------------------- passwords
def test_hash_format_verify_and_unique_salts():
    a, b = passwords.hash_password(PW, 1024), passwords.hash_password(PW, 1024)
    assert a != b and a.startswith("scrypt$1024$8$1$")
    assert passwords.verify_password(PW, a) and not passwords.verify_password(PW + "x", a)
    assert not passwords.verify_password(PW, "garbage") and not passwords.verify_password(PW, "bcrypt$1$2$3$4$5")
    assert PW not in a


@pytest.mark.parametrize("pw,ok", [("short", False), ("password1234", False), ("aaaaaaaaaaaaaaaa", False), ("me@x.org", False),
                                    ("a-fine-passphrase-9", True), ("x" * 129, False), (None, False)])
def test_password_policy(pw, ok):
    assert (passwords.check_policy(pw, email="me@x.org") is None) == ok


def test_temporary_passwords_are_random_and_pass_the_policy():
    pws = {passwords.temporary_password() for _ in range(20)}
    assert len(pws) == 20 and all(passwords.check_policy(p) is None for p in pws)


# ---------------------------------------------------------------- the permission table
def test_roles_are_cumulative_and_platform_is_separate():
    sets = [role_permissions(r) for r in ROLES]
    assert sets[0] < sets[1] < sets[2] and sets[2] == sets[3]               # staff < clinician < admin; owner = admin's permissions
    assert manageable_roles("owner") > manageable_roles("admin")            # ...an owner differs in WHOM they may manage
    assert "agent.ask" not in role_permissions("staff") and "agent.ask" in role_permissions("clinician")
    assert "users.manage" not in role_permissions("clinician") and "users.manage" in role_permissions("admin")
    assert role_permissions("platform_admin") == {"platform.admin"} and "dashboard.view" not in role_permissions("platform_admin")
    assert "users.manage" not in role_permissions("demo") and role_permissions("nonsense") == frozenset()


def test_commit_permissions_and_the_final_visit_escalation():
    assert commit_permissions("appointment", {}) == {"entry.create"} and commit_permissions("nonsense", {}) is None
    assert commit_permissions("visit_outcome", {"outcome": "completed"}) == {"visit.outcome"}
    assert commit_permissions("visit_outcome", {"complete_treatment": True}) == {"visit.outcome", "treatment.manage"}
    assert commit_permissions("visit", {"complete_treatment": True}) == {"entry.create", "treatment.manage"}
    assert manageable_roles("owner") == set(ROLES) and "owner" not in manageable_roles("admin") and manageable_roles("clinician") == set()


# ---------------------------------------------------------------- login
def test_login_creates_a_session_and_never_stores_the_token(env):
    auth, users, clock, db, orgs = env
    token, p = login(auth, user(users))
    assert p.role == "owner" and p.slug == "smilecraft" and p.org_id == orgs["smilecraft"] and "users.manage" in p.permissions
    assert p.must_change_password is True and p.csrf and not p.needs_clinic
    dump = repr(q(db, "select * from user_sessions"))
    assert token not in dump and hash_token(token) in dump
    assert q(db, "select last_login_at is not null from users where email='owner@smile.test'") == [(1,)]
    assert auth.resolve(token).user_id == p.user_id


def test_email_is_case_insensitive_and_whitespace_tolerant(env):
    auth, users, *_ = env
    user(users)
    assert login(auth, "  OWNER@Smile.Test ")[1].role == "owner"


def test_every_failure_looks_the_same(env):
    auth, users, clock, db, orgs = env
    user(users, "a@smile.test")
    user(users, "off@smile.test")
    with pg.connect(db) as conn:
        conn.execute("UPDATE users SET status='disabled' WHERE email='off@smile.test'")
    messages = set()
    for email, pw in (("nobody@smile.test", PW), ("a@smile.test", "wrong-password-123"), ("off@smile.test", PW), ("", PW), ("a@smile.test", "")):
        with pytest.raises(AuthError) as e:
            login(auth, email, pw, ip=f"9.9.9.{len(messages)}")
        messages.add((e.value.status, e.value.message))
    assert messages == {(401, GENERIC_FAILURE)}                          # no way to tell which one it was


def test_lockout_after_five_failures_even_for_the_right_password_then_recovers(env):
    auth, users, clock, db, _ = env
    user(users)
    for i in range(5):
        with pytest.raises(AuthError):
            login(auth, "owner@smile.test", "wrong-password-123", ip=f"7.7.7.{i}")
        auth.email_limiter = type(auth.email_limiter)(100, 600)          # isolate lockout from the rate limiter
    with pytest.raises(AuthError):
        login(auth, "owner@smile.test", PW, ip="7.7.7.9")                # locked: the correct password is refused too
    assert q(db, "select locked_until is not null from user_credentials")[0][0] == 1
    clock.advance(minutes=16)
    token, p = login(auth, "owner@smile.test", PW, ip="7.7.7.10")
    assert p.role == "owner" and q(db, "select failed_attempts, locked_until from user_credentials where user_id=?", p.user_id) == [(0, None)]


def test_a_success_resets_the_failure_counter(env):
    auth, users, *_ = env
    user(users)
    for _ in range(3):
        with pytest.raises(AuthError):
            login(auth, "owner@smile.test", "wrong-password-123")
    login(auth, "owner@smile.test")
    for _ in range(4):
        with pytest.raises(AuthError):
            login(auth, "owner@smile.test", "wrong-password-123")
    assert login(auth, "owner@smile.test")[1].role == "owner"           # 4 < 5: never locked


def test_rate_limits_by_email_and_by_ip(env):
    auth, users, *_ = env
    user(users)
    codes = []
    for i in range(12):
        try:
            login(auth, "owner@smile.test", "wrong-password-123", ip=f"5.5.5.{i}")
        except AuthError as e:
            codes.append(e.status)
    assert codes[:10] == [401] * 10 and codes[10:] == [429, 429]
    auth2 = AuthService(env[3], clock=env[2], scrypt_n=1024, ip_limit=3)
    out = []
    for i in range(5):
        try:
            login(auth2, f"u{i}@x.test", "wrong-password-123", ip="8.8.8.8")
        except AuthError as e:
            out.append(e.status)
    assert out == [401, 401, 401, 429, 429]


def test_every_attempt_is_recorded(env):
    auth, users, clock, db, _ = env
    user(users)
    with pytest.raises(AuthError):
        login(auth, "owner@smile.test", "wrong-password-123")
    login(auth, "owner@smile.test")
    assert q(db, "select succeeded from login_attempts order by id") == [(0,), (1,)]


# ---------------------------------------------------------------- sessions
def test_session_expiry_idle_timeout_and_logout(env):
    auth, users, clock, db, _ = env
    user(users)
    token, p = login(auth, "owner@smile.test")
    clock.advance(minutes=119)
    assert auth.resolve(token) is not None                               # touches last_seen
    clock.advance(minutes=119)
    assert auth.resolve(token) is not None
    clock.advance(minutes=121)                                           # idle > 2h
    assert auth.resolve(token) is None
    token, _ = login(auth, "owner@smile.test")
    for _ in range(8):                                                   # stays active the whole time, but the absolute limit is 12h
        clock.advance(minutes=100)
        auth.resolve(token)
    assert auth.resolve(token) is None
    token, p = login(auth, "owner@smile.test")
    auth.logout(p.session_id)
    assert auth.resolve(token) is None and auth.resolve("nope") is None and auth.resolve(None) is None


def test_role_and_status_changes_apply_on_the_next_request(env):
    auth, users, clock, db, orgs = env
    user(users, "s@smile.test", "staff")
    token, p = login(auth, "s@smile.test")
    assert p.role == "staff" and not p.can("agent.ask")
    with pg.connect(db) as conn:
        conn.execute("UPDATE organization_members SET role='clinician' WHERE user_id=?", (p.user_id,))
    assert auth.resolve(token).role == "clinician" and auth.resolve(token).can("agent.ask")
    with pg.connect(db) as conn:
        conn.execute("UPDATE organization_members SET status='disabled' WHERE user_id=?", (p.user_id,))
    gone = auth.resolve(token)
    assert gone.role == "none" and gone.permissions == frozenset() and gone.org_id is None   # no clinic access any more
    with pg.connect(db) as conn:
        conn.execute("UPDATE organization_members SET status='active' WHERE user_id=?", (p.user_id,))
        conn.execute("UPDATE users SET status='disabled' WHERE id=?", (p.user_id,))
    assert auth.resolve(token) is None                                   # a disabled account is signed out everywhere


def test_a_user_without_any_clinic_cannot_sign_in(env):
    auth, users, clock, db, orgs = env
    user(users, "s@smile.test", "staff")
    with pg.connect(db) as conn:
        conn.execute("UPDATE organization_members SET status='disabled'")
    with pytest.raises(AuthError) as e:
        login(auth, "s@smile.test")
    assert e.value.status == 403


def test_several_clinics_require_a_choice_and_switching_is_checked(env):
    auth, users, clock, db, orgs = env
    user(users, "multi@x.test", "admin", "smilecraft")
    users.bootstrap_clinic_user("clearskin", "multi@x.test", "Multi", "staff", PW)
    token, p = login(auth, "multi@x.test")
    assert p.needs_clinic and p.org_id is None and p.permissions == frozenset() and {m["slug"] for m in p.memberships} == {"smilecraft", "clearskin"}
    auth.switch_clinic(p, "clearskin")
    p2 = auth.resolve(token)
    assert p2.slug == "clearskin" and p2.role == "staff" and not p2.needs_clinic
    auth.switch_clinic(p2, "smilecraft")
    assert auth.resolve(token).role == "admin"
    with pytest.raises(AuthError) as e:
        auth.switch_clinic(p2, "motionworks")
    assert e.value.status == 403


def test_a_platform_admin_has_no_clinic_and_cannot_become_a_member(env):
    auth, users, clock, db, orgs = env
    users.bootstrap_platform_admin("root@platform.test", "Root", PW)
    token, p = login(auth, "root@platform.test")
    assert p.role == "platform_admin" and p.org_id is None and p.permissions == {"platform.admin"} and not p.needs_clinic
    with pytest.raises(ValueError):
        users.bootstrap_clinic_user("smilecraft", "root@platform.test", "Root", "owner", PW)          # trigger: never both
    user(users, "member@smile.test", "staff")
    with pytest.raises(ValueError):
        users.bootstrap_platform_admin("member@smile.test", "M", PW)


# ---------------------------------------------------------------- passwords: change
def test_change_password_rules_and_signing_out_other_devices(env):
    auth, users, clock, db, _ = env
    user(users)
    t1, p = login(auth, "owner@smile.test")
    t2, _ = login(auth, "owner@smile.test")
    with pytest.raises(AuthError) as e:
        auth.change_password(p, "wrong-current-pass", "a-brand-new-passphrase-1")
    assert e.value.status == 403
    for bad in ("short", "password1234", PW):
        with pytest.raises(AuthError) as e:
            auth.change_password(p, PW, bad)
        assert e.value.status == 422
    auth.change_password(p, PW, "a-brand-new-passphrase-1")
    assert auth.resolve(t1) is not None and auth.resolve(t2) is None     # this device stays, the other is signed out
    assert auth.resolve(t1).must_change_password is False
    with pytest.raises(AuthError):
        login(auth, "owner@smile.test", PW)
    assert login(auth, "owner@smile.test", "a-brand-new-passphrase-1")[1].role == "owner"


# ---------------------------------------------------------------- managing people
def sess(auth, email, pw=PW):
    return login(auth, email, pw)[1]


def test_only_admin_and_owner_can_manage_users(env):
    auth, users, *_ = env
    for role in ("staff", "clinician"):
        user(users, f"{role}@smile.test", role)
        p = sess(auth, f"{role}@smile.test")
        for call in (lambda: users.list_users(p), lambda: users.create_user(p, "n@x.test", "New Person", "staff")):
            with pytest.raises(AuthError) as e:
                call()
            assert e.value.status == 403


def test_create_user_returns_a_one_time_password_that_must_be_changed(env):
    auth, users, clock, db, orgs = env
    user(users, "own@smile.test", "owner")
    p = sess(auth, "own@smile.test")
    out = users.create_user(p, "  New.Person@Smile.test ", "New  Person", "clinician")
    assert out["email"] == "new.person@smile.test" and out["temp_password"] and not out["existing_account"]
    q1 = q(db, "select must_change_password from user_credentials where user_id=?", out["user_id"])
    assert q1 == [(1,)] and out["temp_password"] not in repr(q(db, "select * from user_credentials"))
    newp = login(auth, "new.person@smile.test", out["temp_password"])[1]
    assert newp.role == "clinician" and newp.must_change_password
    assert q(db, "select action, user_id from audit_logs where action='user.created' and entity_id=?", out["user_id"]) == [("user.created", p.user_id)]
    with pytest.raises(AuthError) as e:
        users.create_user(p, "new.person@smile.test", "Dup", "staff")
    assert e.value.status == 409


@pytest.mark.parametrize("email,name,role,status", [("not-an-email", "Valid Name", "staff", 422), ("ok@x.test", "x", "staff", 422),
                                                     ("ok@x.test", "Valid Name", "superuser", 403), ("ok@x.test", "Valid Name", "owner", 403)])
def test_create_user_validation_and_an_admin_cannot_create_owners(env, email, name, role, status):
    auth, users, *_ = env
    user(users, "adm@smile.test", "admin")
    with pytest.raises(AuthError) as e:
        users.create_user(sess(auth, "adm@smile.test"), email, name, role)
    assert e.value.status == status


def test_an_existing_account_is_added_to_the_clinic_without_touching_its_password(env):
    auth, users, clock, db, orgs = env
    user(users, "own@smile.test", "owner")
    user(users, "multi@x.test", "staff", "clearskin", pw="other-clinic-pass-77")
    out = users.create_user(sess(auth, "own@smile.test"), "multi@x.test", "Multi", "clinician")
    assert out["existing_account"] and out["temp_password"] is None
    assert login(auth, "multi@x.test", "other-clinic-pass-77")[1].needs_clinic      # same password, now two clinics


def test_admin_cannot_touch_owners_and_nobody_edits_themselves(env):
    auth, users, clock, db, orgs = env
    owner = user(users, "own@smile.test", "owner")
    user(users, "adm@smile.test", "admin")
    po, pa = sess(auth, owner), sess(auth, "adm@smile.test")
    for call in (lambda: users.change_role(pa, po.user_id, "staff"), lambda: users.set_active(pa, po.user_id, False),
                 lambda: users.reset_password(pa, po.user_id)):
        with pytest.raises(AuthError) as e:
            call()
        assert e.value.status == 403
    for call in (lambda: users.change_role(pa, pa.user_id, "staff"), lambda: users.set_active(pa, pa.user_id, False),
                 lambda: users.reset_password(pa, pa.user_id)):
        with pytest.raises(AuthError) as e:
            call()
        assert e.value.status == 403
    assert users.change_role(po, pa.user_id, "clinician")["role"] == "clinician"      # an owner may


def test_a_clinic_always_keeps_one_active_owner(env):
    auth, users, clock, db, orgs = env
    with pg.connect(db) as conn:          # the generated clinic has its own seeded owner: start from an empty team
        conn.execute("UPDATE reminders SET assigned_user_id = NULL")
        conn.execute("DELETE FROM organization_members WHERE organization_id=?", (orgs["smilecraft"],))
    user(users, "own1@smile.test", "owner")
    user(users, "own2@smile.test", "owner")
    p1, p2 = sess(auth, "own1@smile.test"), sess(auth, "own2@smile.test")
    assert users.change_role(p1, p2.user_id, "admin")["role"] == "admin"           # two owners: demoting one is fine
    admin2 = sess(auth, "own2@smile.test")                                         # a fresh sign-in sees the new role
    assert admin2.role == "admin"
    with pytest.raises(AuthError) as e:
        users.change_role(admin2, p1.user_id, "staff")                             # an admin cannot touch an owner
    assert e.value.status == 403
    # Defence in depth for a stale principal: owner 2 was disabled after their request began.
    users.change_role(p1, p2.user_id, "owner")
    p2 = sess(auth, "own2@smile.test")
    with pg.connect(db) as conn:
        conn.execute("UPDATE organization_members SET status='disabled' WHERE user_id=?", (p2.user_id,))
    for call in (lambda: users.change_role(p2, p1.user_id, "staff"), lambda: users.set_active(p2, p1.user_id, False)):
        with pytest.raises(AuthError) as e:
            call()
        assert e.value.status == 409 and "at least one active owner" in e.value.message
    assert q(db, "select count(*) from organization_members where organization_id=? and role='owner' and status='active'", orgs["smilecraft"]) == [(1,)]
    with pytest.raises(AuthError) as e:
        users.change_role(p1, p1.user_id, "admin")                                 # and nobody edits themselves
    assert e.value.status == 403


def test_disabling_a_person_signs_them_out_and_is_audited(env):
    auth, users, clock, db, orgs = env
    user(users, "own@smile.test", "owner")
    user(users, "s@smile.test", "staff")
    po = sess(auth, "own@smile.test")
    token, ps = login(auth, "s@smile.test")
    users.set_active(po, ps.user_id, False)
    assert auth.resolve(token) is None                                                 # their sessions end immediately
    with pytest.raises(AuthError) as e:
        login(auth, "s@smile.test")
    assert e.value.status == 403                                                       # no active clinic access
    assert q(db, "select action from audit_logs where entity_id=? order by seq", ps.user_id) == [("user.disabled",)]
    users.set_active(po, ps.user_id, True)
    assert login(auth, "s@smile.test")[1].role == "staff"


def test_password_reset_forces_a_change_signs_out_and_is_blocked_across_clinics(env):
    auth, users, clock, db, orgs = env
    user(users, "own@smile.test", "owner")
    user(users, "s@smile.test", "staff")
    po = sess(auth, "own@smile.test")
    token, ps = login(auth, "s@smile.test")
    out = users.reset_password(po, ps.user_id)
    assert auth.resolve(token) is None
    with pytest.raises(AuthError):
        login(auth, "s@smile.test", PW)
    assert login(auth, "s@smile.test", out["temp_password"])[1].must_change_password
    user(users, "multi@x.test", "staff", "clearskin")
    users.bootstrap_clinic_user("smilecraft", "multi@x.test", "Multi", "staff", PW)
    multi = q(db, "select id from users where email='multi@x.test'")[0][0]
    with pytest.raises(AuthError) as e:
        users.reset_password(po, multi)
    assert e.value.status == 403 and "other clinics" in e.value.message


def test_list_users_is_scoped_to_the_clinic_and_ordered_by_role(env):
    auth, users, clock, db, orgs = env
    with pg.connect(db) as conn:
        conn.execute("UPDATE reminders SET assigned_user_id = NULL")
        conn.execute("DELETE FROM organization_members WHERE organization_id=?", (orgs["smilecraft"],))
    user(users, "s@smile.test", "staff", name="Zed Staff")
    user(users, "own@smile.test", "owner", name="Ann Owner")
    user(users, "c@skin.test", "clinician", "clearskin")
    rows = users.list_users(sess(auth, "own@smile.test"))
    assert [r["email"] for r in rows] == ["own@smile.test", "s@smile.test"] and rows[0]["you"] is True
    assert set(rows[0]) == {"user_id", "email", "name", "role", "status", "last_login_at", "must_change_password", "you"}


# ---------------------------------------------------------------- admin command: bootstrapping accounts
def run_cli(db, *argv):
    from sidequest_agent import admin
    out = []
    return admin.run(["--db", str(db), *argv], out=out.append), "\n".join(out)


def test_cli_creates_the_first_owner_with_a_one_time_password(env):
    auth, users, clock, db, orgs = env
    with pg.connect(db) as conn:
        conn.execute("UPDATE reminders SET assigned_user_id = NULL")
        conn.execute("DELETE FROM organization_members")
    code, out = run_cli(db, "create-user", "--clinic", "smilecraft", "--email", "First.Owner@Smile.test", "--name", "First Owner", "--role", "owner")
    assert code == 0 and "created first.owner@smile.test as owner of smilecraft" in out
    temp = out.split("changed at first sign-in): ")[1].strip()
    assert temp not in repr(q(db, "select * from user_credentials"))                  # only the hash is stored
    p = auth.login("first.owner@smile.test", temp, ip="1.1.1.1")[1]
    assert p.role == "owner" and p.must_change_password and p.slug == "smilecraft"
    code, out = run_cli(db, "list-users", "--clinic", "smilecraft")
    assert code == 0 and "first.owner@smile.test" in out and "owner" in out


def test_cli_platform_admin_set_password_and_errors(env):
    auth, users, clock, db, orgs = env
    code, out = run_cli(db, "create-platform-admin", "--email", "root@platform.test", "--name", "Root Admin", "--password", PW)
    assert code == 0 and "temporary password" not in out                               # a chosen password is not echoed
    assert auth.login("root@platform.test", PW, ip="2.2.2.2")[1].role == "platform_admin"
    token = auth.login("root@platform.test", PW, ip="2.2.2.3")[0]
    code, out = run_cli(db, "set-password", "--email", "root@platform.test")
    assert code == 0 and "temporary password" in out and auth.resolve(token) is None   # sessions end with a reset
    for argv in (["create-user", "--clinic", "ghost", "--email", "a@b.test", "--name", "A B", "--role", "staff"],
                 ["create-user", "--clinic", "smilecraft", "--email", "bad", "--name", "A B", "--role", "staff"],
                 ["create-user", "--clinic", "smilecraft", "--email", "a@b.test", "--name", "A B", "--role", "staff", "--password", "short"],
                 ["create-user", "--clinic", "smilecraft", "--email", "root@platform.test", "--name", "A B", "--role", "staff"],   # a platform admin
                 ["set-password", "--email", "nobody@x.test"]):
        code, out = run_cli(db, *argv)
        assert code == 1 and out.startswith("error:"), argv


# ---------------------------------------------------------------- creating twice must never reset anything
def test_running_a_create_command_twice_changes_nothing(env):
    auth, users, clock, db, orgs = env
    with pg.connect(db) as conn:
        conn.execute("UPDATE reminders SET assigned_user_id = NULL")
        conn.execute("DELETE FROM organization_members")
    code, out = run_cli(db, "create-platform-admin", "--email", "root@platform.test", "--name", "Root", "--password", PW)
    assert code == 0
    before = q(db, "select password_hash, password_changed_at from user_credentials")
    code, out = run_cli(db, "create-platform-admin", "--email", "root@platform.test", "--name", "Root", "--password", "another-pass-phrase-77")
    assert code == 1 and "already a platform administrator" in out and "set-password" in out
    assert q(db, "select password_hash, password_changed_at from user_credentials") == before            # untouched
    assert auth.login("root@platform.test", PW, ip="3.3.3.3")[1].role == "platform_admin"                # the first password still works

    code, _ = run_cli(db, "create-user", "--clinic", "smilecraft", "--email", "own@smile.test", "--name", "Own Er", "--role", "owner", "--password", PW)
    assert code == 0
    before = q(db, "select password_hash from user_credentials where user_id=(select id from users where email='own@smile.test')")
    code, out = run_cli(db, "create-user", "--clinic", "smilecraft", "--email", "own@smile.test", "--name", "Own Er", "--role", "staff")
    assert code == 1 and "already on smilecraft's team as owner" in out
    assert q(db, "select role from organization_members m join users u on u.id=m.user_id where u.email='own@smile.test'") == [("owner",)]      # role not replaced
    assert q(db, "select password_hash from user_credentials where user_id=(select id from users where email='own@smile.test')") == before


def test_adding_an_existing_person_to_another_clinic_keeps_their_password(env):
    auth, users, clock, db, orgs = env
    with pg.connect(db) as conn:
        conn.execute("UPDATE reminders SET assigned_user_id = NULL")
        conn.execute("DELETE FROM organization_members")
    run_cli(db, "create-user", "--clinic", "smilecraft", "--email", "multi@x.test", "--name", "Multi", "--role", "admin", "--password", PW)
    before = q(db, "select password_hash from user_credentials")
    code, out = run_cli(db, "create-user", "--clinic", "clearskin", "--email", "multi@x.test", "--name", "Multi", "--role", "staff")
    assert code == 0 and "password was left unchanged" in out and "temporary password" not in out
    assert q(db, "select password_hash from user_credentials") == before
    assert auth.login("multi@x.test", PW, ip="4.4.4.4")[1].needs_clinic                                  # both clinics, same password


def test_a_seeded_account_without_a_password_can_still_be_given_one(env):
    auth, users, clock, db, orgs = env
    seeded = q(db, "select u.email from users u where not exists (select 1 from user_credentials c where c.user_id=u.id) "
                   "and not exists (select 1 from organization_members m where m.user_id=u.id) limit 1")
    if not seeded:                                                                                       # every seeded user is a member
        with pg.connect(db) as conn:
            conn.execute("UPDATE reminders SET assigned_user_id = NULL")
            conn.execute("DELETE FROM organization_members WHERE user_id = (SELECT id FROM users LIMIT 1)")
        seeded = q(db, "select email from users where id not in (select user_id from organization_members) limit 1")
    code, out = run_cli(db, "create-user", "--clinic", "smilecraft", "--email", seeded[0][0], "--name", "Seeded", "--role", "staff", "--password", PW)
    assert code == 0 and auth.login(seeded[0][0], PW, ip="5.5.5.5")[1].role == "staff"
