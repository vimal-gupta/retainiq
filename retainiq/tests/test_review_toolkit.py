"""The manual review toolkit: the clinic's QR code and neutral invitation, and the record of what staff did with them."""
import base64
import io
import json

import segno
from fastapi.testclient import TestClient

from retainiq.tests.test_outreach import LINK, world  # noqa: F401  (world is a fixture)

URL = "/api/outreach/review-toolkit"
ACTIVITY = URL + "/activity"


def set_link(client, url=LINK):
    assert client.post("/api/outreach/review-link", json={"url": url}).status_code == 200


def expected(url, kind):
    out = io.BytesIO()
    segno.make_qr(url, error="m").save(out, kind=kind, scale=10, border=4)
    return out.getvalue()


def decoded(data_uri):
    return base64.b64decode(data_uri.split(",", 1)[1])


def recorded(world):
    return world.q("SELECT organization_id, action, metadata_json FROM audit_logs WHERE action LIKE 'review_toolkit.%' ORDER BY action")


def test_without_a_link_there_is_nothing_to_hand_out_or_record(world):
    body = world.staff.get(URL).json()
    assert body == {"clinic_name": "Smilecraft Dental", "review_url": None, "invitation": None, "qr_svg": None, "qr_png": None}
    assert world.staff.post(ACTIVITY, json={"action": "printed"}).status_code == 409 and recorded(world) == []


def test_the_code_opens_the_clinics_review_link_and_the_invitation_is_neutral(world):
    set_link(world.admin)
    body = world.staff.get(URL).json()
    assert body["qr_svg"].startswith("data:image/svg+xml;base64,") and body["qr_png"].startswith("data:image/png;base64,")
    assert decoded(body["qr_png"]) == expected(LINK, "png") and decoded(body["qr_svg"]) == expected(LINK, "svg")
    assert body["invitation"] == f"Hello, thank you for visiting Smilecraft Dental. We would welcome your honest feedback. You can leave a review here: {LINK}"


def test_each_clinic_gets_only_its_own_code(world):
    set_link(world.admin)
    other = world.client("owner@skin.test")
    assert other.get(URL).json()["review_url"] != LINK
    set_link(other, "https://g.page/r/other-clinic/review")
    mine, theirs = world.staff.get(URL).json(), other.get(URL).json()
    assert mine["review_url"] == LINK and theirs["review_url"] == "https://g.page/r/other-clinic/review" and mine["qr_png"] != theirs["qr_png"]
    assert other.post(ACTIVITY, json={"action": "copied"}).status_code == 200
    assert [r[0] for r in recorded(world)] == [world.orgs["clearskin"]]


def test_staff_may_use_it_and_others_may_not(world):
    set_link(world.admin)
    assert world.staff.post("/api/outreach/review-link", json={"url": LINK}).status_code == 403          # only an admin changes the link
    anon = TestClient(world.admin.app)
    assert anon.get(URL).status_code == 401 and anon.post(ACTIVITY, json={"action": "printed"}).status_code == 401
    world.svc.users.bootstrap_platform_admin("root@rt.test", "Root Admin", "correct-horse-battery-1")
    root = TestClient(world.admin.app)
    login = root.post("/api/auth/login", json={"email": "root@rt.test", "password": "correct-horse-battery-1"}).json()
    root.headers["X-CSRF-Token"] = login["csrf"]
    assert root.get(URL).status_code == 403


def test_what_staff_did_is_recorded_without_the_link(world):
    set_link(world.admin)
    for action in ("printed", "copied", "downloaded_png", "downloaded_svg"):
        assert world.staff.post(ACTIVITY, json={"action": action}).status_code == 200
    assert world.staff.post(ACTIVITY, json={"action": "sent"}).status_code == 422
    rows = recorded(world)
    assert [r[1] for r in rows] == [f"review_toolkit.{a}" for a in ("copied", "downloaded_png", "downloaded_svg", "printed")]
    assert "g.page" not in json.dumps(rows)


def test_the_toolkit_is_rate_limited(world, monkeypatch):
    monkeypatch.setattr(world.svc.outreach_limiter, "allow", lambda key: False)
    assert world.staff.get(URL).status_code == 429 and world.staff.post(ACTIVITY, json={"action": "printed"}).status_code == 429
