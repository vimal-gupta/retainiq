"""Sign-up is a request: nothing exists until a platform admin approves it."""
import pytest

from retainiq.ratelimit import SlidingWindowLimiter
from retainiq.tests.test_auth_api import PW, World

FORM = {"clinic": "Glow Skin Clinic", "city": "Pune", "contact": "Dr Meera", "email": "meera@glow.test", "phone": "9876500000", "place_id": "ChIJexample"}


@pytest.fixture
def world(clone_db, org_ids):
    w = World(clone_db, dict(org_ids))         # approving adds a clinic to this map; the fixture's is shared by every test
    w.platform_admin()
    w.root = w.client("root@platform.test")
    return w


def ask(client, **changes):
    return client.post("/reputation/request", data={**FORM, **changes})


def pending(world):
    return world.root.get("/api/admin/signups").json()


def test_a_request_creates_no_account_or_clinic(world):
    before = world.q("SELECT (SELECT count(*) FROM organizations), (SELECT count(*) FROM users)")[0]
    r = ask(world.client())
    assert r.status_code == 200 and "received" in r.text
    assert world.q("SELECT (SELECT count(*) FROM organizations), (SELECT count(*) FROM users)")[0] == before
    (row,) = pending(world)
    assert (row["clinic_name"], row["email"], row["place_id"], row["account_exists"]) == ("Glow Skin Clinic", "meera@glow.test", "ChIJexample", False)


def test_approving_creates_the_clinic_and_a_first_owner_who_can_sign_in(world):
    ask(world.client())
    rid = pending(world)[0]["id"]
    r = world.root.post(f"/api/admin/signups/{rid}/approve", json={"slug": "glow-skin", "category": "dental"})
    assert r.status_code == 200, r.text
    signed = world.client().post("/api/auth/login", json={"email": "meera@glow.test", "password": r.json()["temp_password"]}).json()
    assert signed["clinic"]["slug"] == "glow-skin" and signed["role"] == "owner" and signed["must_change_password"]
    assert pending(world) == []
    assert world.root.post(f"/api/admin/signups/{rid}/approve", json={"slug": "glow-two", "category": "dental"}).status_code == 422
    assert world.q("SELECT count(*) FROM organizations WHERE slug = 'glow-two'")[0][0] == 0


def test_a_failed_approval_leaves_the_request_waiting(world):
    ask(world.client())
    rid = pending(world)[0]["id"]
    assert world.root.post(f"/api/admin/signups/{rid}/approve", json={"slug": "smilecraft", "category": "dental"}).status_code == 409
    assert [r["id"] for r in pending(world)] == [rid]


def test_rejecting_deletes_the_contact_details(world):
    ask(world.client())
    rid = pending(world)[0]["id"]
    assert world.root.post(f"/api/admin/signups/{rid}/reject", json={}).status_code == 200
    assert world.q("SELECT count(*) FROM signup_requests")[0][0] == 0
    assert "meera@glow.test" not in str(world.q("SELECT * FROM agent_platform_audit"))


def test_only_a_platform_admin_can_see_or_decide(world):
    ask(world.client())
    rid = pending(world)[0]["id"]
    world.user("owner@smile.test", "owner")
    for client, want in ((world.client(), 401), (world.client("owner@smile.test"), 403)):
        assert client.get("/api/admin/signups").status_code == want
        assert client.post(f"/api/admin/signups/{rid}/approve", json={"slug": "x-clinic", "category": "dental"}).status_code == want
        assert client.post(f"/api/admin/signups/{rid}/reject", json={}).status_code == want
    assert [r["id"] for r in pending(world)] == [rid]


def test_the_answer_never_says_whether_an_email_is_known(world):
    world.user("owner@smile.test", "owner")
    fresh = ask(world.client()).text
    again = ask(world.client()).text
    existing = ask(world.client(), email="owner@smile.test").text
    assert fresh == again == existing and len(pending(world)) == 2
    assert [r["account_exists"] for r in pending(world) if r["email"] == "owner@smile.test"] == [True]


def test_junk_and_floods_are_refused(world):
    c = world.client()
    assert ask(c, email="not-an-email").status_code == 422
    assert ask(c, clinic="").status_code == 422
    assert ask(c, website="http://spam.test").status_code == 200          # a filled hidden field: thanked and ignored
    assert c.post("/reputation/request", data=FORM, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert pending(world) == []
    world.svc.signup_ip_limiter = SlidingWindowLimiter(1, 3600)
    assert [ask(c).status_code, ask(c, email="b@glow.test").status_code] == [200, 429]
