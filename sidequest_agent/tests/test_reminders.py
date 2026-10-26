from shared.retainiq_data import db as pg
import uuid
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.transactions.reminders import build_message, national_number
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService

TODAY = date(2026, 10, 26)
H = {"X-Access-Code": "good"}


class ForbiddenLLM:
    def complete(self, *a, **k):
        raise AssertionError("LLM must not be called for reminders")


@pytest.fixture
def env(dsn, org_ids, clone_db):
    db = clone_db()
    svc = ChatService(llm=ForbiddenLLM(), dsn=db, tenants=org_ids, access_codes={"good": "smilecraft"}, today=lambda: TODAY)
    return TestClient(create_app(svc)), db, org_ids


def q(db, sql, *a):
    return pg.query(db, sql, *a)


def patient(db, org, channel, consent, *, email=False):
    sql = ("SELECT id FROM patients WHERE organization_id=? AND preferred_channel=? AND communication_consent_status=? "
           + ("AND email IS NOT NULL AND email != '' " if email else "") + "ORDER BY id LIMIT 1")
    return q(db, sql, org, channel, consent)[0][0]


def add_reminder(db, org, pid, due, *, status="pending", rtype="follow_up", title="Follow up: Root canal", body=None):
    rid = str(uuid.uuid4())
    with pg.connect(db) as c:
        c.execute("INSERT INTO reminders (id, organization_id, patient_id, reminder_type, title, body, due_at, status) VALUES (?,?,?,?,?,?,?,?)",
                  (rid, org, pid, rtype, title, body, f"{due}T04:30:00Z", status))
    return rid


def items(c):
    return c.get("/api/dashboard", headers=H).json()["followups"]


def test_window_is_today_through_15_days_ahead(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org, "whatsapp", "granted")
    day = lambda n: (TODAY + timedelta(days=n)).isoformat()
    ids = {n: add_reminder(db, org, pid, day(n)) for n in (-1, 0, 3, 15, 16)}
    done = add_reminder(db, org, pid, day(2), status="completed")
    birthday = add_reminder(db, org, pid, day(2), rtype="birthday")
    f = items(c)
    got = [i["reminder_id"] for i in f["items"]]
    assert f["window_days"] == 15
    assert [ids[0], ids[3], ids[15]] == [g for g in got if g in ids.values()]  # inclusive both ends, ordered by due date
    assert not {ids[-1], ids[16], done, birthday} & set(got)
    by = {i["reminder_id"]: i for i in f["items"]}
    assert by[ids[0]]["days_until"] == 0 and by[ids[15]]["days_until"] == 15


def test_list_carries_flags_but_no_contact_details(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    due = (TODAY + timedelta(days=2)).isoformat()
    rids = {k: add_reminder(db, org, patient(db, org, *k), due) for k in
            (("whatsapp", "granted"), ("whatsapp", "revoked"), ("whatsapp", "unknown"), ("none", "granted"))}
    by = {i["reminder_id"]: i for i in items(c)["items"]}
    ok, revoked, unknown, optout = (by[rids[k]] for k in rids)
    assert ok["can_send"] and ok["blocked_reason"] is None
    assert not revoked["can_send"] and revoked["blocked_reason"] == "Consent revoked"
    assert not unknown["can_send"] and unknown["blocked_reason"] == "No messaging consent"
    assert not optout["can_send"] and "opted out" in optout["blocked_reason"]
    assert not any(k in i for i in by.values() for k in ("phone", "email", "message", "url"))


def test_prepare_whatsapp_builds_link_message_and_audits(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org, "whatsapp", "granted")
    rid = add_reminder(db, org, pid, (TODAY + timedelta(days=3)).isoformat(), title="Follow up: Braces")
    r = c.post(f"/api/reminders/{rid}/prepare", headers=H)
    assert r.status_code == 200
    j = r.json()
    name = q(db, "select name from patients where id=?", pid)[0][0]
    clinic = q(db, "select name from organizations where id=?", org)[0][0]
    assert j["channel"] == "whatsapp" and j["url"].startswith("https://wa.me/91") and len(j["url"].split("?")[0].removeprefix("https://wa.me/91")) == 10
    assert name.split()[0].title() in j["message"] and clinic in j["message"] and "Braces" in j["message"] and "STOP" in j["message"]
    assert "%20" in j["url"] and " " not in j["url"]  # message is URL-encoded
    from urllib.parse import quote
    assert j["url_prefix"].endswith("?text=") and j["url_prefix"] + quote(j["message"]) == j["url"]
    assert q(db, "select count(*) from audit_logs where action='reminder.prepared' and entity_id=?", rid)[0][0] == 1


def test_other_channels(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    due = (TODAY + timedelta(days=3)).isoformat()
    sms = c.post(f"/api/reminders/{add_reminder(db, org, patient(db, org, 'sms', 'granted'), due)}/prepare", headers=H).json()
    assert sms["url"].startswith("sms:+91") and "body=" in sms["url"]
    mail = c.post(f"/api/reminders/{add_reminder(db, org, patient(db, org, 'email', 'granted', email=True), due)}/prepare", headers=H).json()
    assert mail["url"].startswith("mailto:") and "subject=" in mail["url"]
    call = c.post(f"/api/reminders/{add_reminder(db, org, patient(db, org, 'phone', 'granted'), due)}/prepare", headers=H).json()
    assert call["url"].startswith("tel:+91") and call["message"] is None


@pytest.mark.parametrize("channel,consent,expect", [("whatsapp", "revoked", "revoked"), ("whatsapp", "unknown", "consent"), ("none", "granted", "opted out")])
def test_prepare_refused_without_consent_or_channel(env, channel, consent, expect):
    c, db, orgs = env
    org = orgs["smilecraft"]
    rid = add_reminder(db, org, patient(db, org, channel, consent), (TODAY + timedelta(days=3)).isoformat())
    r = c.post(f"/api/reminders/{rid}/prepare", headers=H)
    assert r.status_code == 409 and expect in r.json()["detail"]["message"].lower()
    assert q(db, "select count(*) from audit_logs where action='reminder.prepared' and entity_id=?", rid)[0][0] == 0


def test_prepare_refused_for_closed_foreign_and_unknown_reminders(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org, "whatsapp", "granted")
    due = (TODAY + timedelta(days=3)).isoformat()
    assert c.post(f"/api/reminders/{add_reminder(db, org, pid, due, status='completed')}/prepare", headers=H).status_code == 409
    other = next(s for s in orgs if s != "smilecraft")
    opid = patient(db, orgs[other], "whatsapp", "granted")
    assert c.post(f"/api/reminders/{add_reminder(db, orgs[other], opid, due)}/prepare", headers=H).status_code == 404
    assert c.post(f"/api/reminders/{uuid.uuid4()}/prepare", headers=H).status_code == 404
    assert c.post("/api/reminders/x/prepare", headers={"X-Access-Code": "bad"}).status_code == 401


def test_record_sent_is_idempotent_audited_and_shows_on_dashboard(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    rid = add_reminder(db, org, patient(db, org, "whatsapp", "granted"), (TODAY + timedelta(days=3)).isoformat())
    assert [i for i in items(c)["items"] if i["reminder_id"] == rid][0]["last_sent"] is None
    key = str(uuid.uuid4())
    body = {"key": key, "channel": "whatsapp", "message": "Hi there"}
    r1 = c.post(f"/api/reminders/{rid}/sent", json=body, headers=H).json()
    r2 = c.post(f"/api/reminders/{rid}/sent", json=body, headers=H).json()
    assert r1 == {"recorded": True, "already_recorded": False} and r2["already_recorded"] is True
    assert q(db, "select count(*) from agent_reminder_sends where reminder_id=?", rid)[0][0] == 1
    assert q(db, "select count(*) from audit_logs where action='reminder.sent' and entity_id=?", rid)[0][0] == 1
    assert [i for i in items(c)["items"] if i["reminder_id"] == rid][0]["last_sent"] is not None


def test_consent_revoked_between_prepare_and_sent_is_caught(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    pid = patient(db, org, "whatsapp", "granted")
    rid = add_reminder(db, org, pid, (TODAY + timedelta(days=3)).isoformat())
    assert c.post(f"/api/reminders/{rid}/prepare", headers=H).status_code == 200
    with pg.connect(db) as conn:
        conn.execute("UPDATE patients SET communication_consent_status='revoked' WHERE id=?", (pid,))
    r = c.post(f"/api/reminders/{rid}/sent", json={"key": str(uuid.uuid4()), "channel": "whatsapp"}, headers=H)
    assert r.status_code == 409
    assert q(db, "select count(*) from agent_reminder_sends where reminder_id=?", rid)[0][0] == 0


def test_sent_validation_and_tenant_isolation(env):
    c, db, orgs = env
    org = orgs["smilecraft"]
    rid = add_reminder(db, org, patient(db, org, "whatsapp", "granted"), (TODAY + timedelta(days=3)).isoformat())
    assert c.post(f"/api/reminders/{rid}/sent", json={"key": "nope", "channel": "whatsapp"}, headers=H).status_code == 422
    assert c.post(f"/api/reminders/{rid}/sent", json={"key": str(uuid.uuid4()), "channel": "pigeon"}, headers=H).status_code == 422
    other = next(s for s in orgs if s != "smilecraft")
    orid = add_reminder(db, orgs[other], patient(db, orgs[other], "whatsapp", "granted"), (TODAY + timedelta(days=3)).isoformat())
    assert c.post(f"/api/reminders/{orid}/sent", json={"key": str(uuid.uuid4()), "channel": "whatsapp"}, headers=H).status_code == 404


def test_number_and_message_helpers():
    for raw in ("+91 98765 43210", "09876543210", "9876543210", "+919876543210"):
        assert national_number(raw) == "9876543210"
    assert national_number("12345") is None and national_number(None) is None
    m = build_message("SmileCraft", "kavya RAO", "Follow up: Whitening", None)
    assert m.startswith("Hi Kavya,") and "(Whitening)" in m and "SmileCraft" in m
    assert "(call about crown)" in build_message("X", "A B", "Follow up: Y", "call about crown.")
