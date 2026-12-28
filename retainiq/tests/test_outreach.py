"""Templates, sequences and the staff queue: who is enrolled and when, what may be sent, and the promises around sending."""
import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from retainiq.channel_gateway.crypto import SecretBox
from retainiq.channel_gateway.provider import ProviderError
from retainiq.data import db as pg
from retainiq.policy_gateway import PolicyGateway
from retainiq.tests.test_auth_api import World
from retainiq.tests.test_channels import KEY, NUMBER, TOKEN, FakeWhatsApp

TODAY = date(2026, 10, 26)
LINK = "https://g.page/r/test-clinic/review"


@pytest.fixture
def world(clone_db, org_ids):
    w = World(clone_db, org_ids, channel_providers={"whatsapp": FakeWhatsApp()}, channel_secrets=SecretBox([KEY]))
    w.fake = w.svc.channels.providers["whatsapp"]
    w.user("admin@smile.test", "admin"); w.user("staff@smile.test", "staff"); w.user("owner@skin.test", "owner", slug="clearskin")
    # a clean slate: seeded patients must not join sequences in these tests
    w.q("UPDATE patients SET communication_consent_status = 'unknown' WHERE organization_id = ?", w.orgs["smilecraft"])
    at(w, TODAY)
    w.admin = w.client("admin@smile.test")
    w.staff = w.client("staff@smile.test")
    assert w.admin.post("/api/channels/whatsapp", json={"phone_number_id": NUMBER, "business_account_id": "200000000001", "access_token": TOKEN}).json()["ok"]
    return w


def at(world, d):
    world.svc.today = lambda: d
    world.svc.outreach._now = lambda: datetime(d.year, d.month, d.day, 6, tzinfo=timezone.utc)     # send times follow the same clock


def treatment_id(world):
    return world.q("SELECT id FROM clinic_treatments WHERE organization_id = ? AND active = 1 ORDER BY id LIMIT 1", world.orgs["smilecraft"])[0][0]


def patient(world, name="Asha Rao", phone="+919000011111", last_visit="2026-02-01", consent="granted", channel="whatsapp", scheduled=None, revenue=None):
    org = world.orgs["smilecraft"]
    pid, eid = str(uuid.uuid4()), str(uuid.uuid4())
    world.q("INSERT INTO patients (id, organization_id, phone, name, communication_consent_status, preferred_channel) VALUES (?, ?, ?, ?, ?, ?)", pid, org, phone, name, consent, channel)
    world.q("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, clinic_treatment_id, status) VALUES (?, ?, ?, 't', ?, 'active')", eid, org, pid, treatment_id(world))
    for d, st in ((last_visit, "completed"), (scheduled, "scheduled")):
        if d:
            world.q("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, revenue_amount_paise) VALUES (?, ?, ?, ?, ?, ?)",
                    str(uuid.uuid4()), org, eid, d + "T05:00:00Z", st, revenue if st == "completed" else None)
    return pid


def template(world, name="recall_6m", label="Six month recall", preview="Hi {{1}}, it has been a while since your visit to {{2}}. Reply to book.", variables=("patient_first_name", "clinic_name")):
    r = world.admin.post("/api/outreach/templates", json={"name": name, "language": "en", "label": label, "body_preview": preview, "variables": list(variables)})
    assert r.status_code == 200, r.text
    return r.json()["template_id"]


def sequence(world, tid, kind="recall", name=None, steps=None, active=True, config=None, trigger=None):
    body = {"name": name or f"{kind} seq", "kind": kind, "config": config or {}, "steps": steps or [{"delay_days": 0, "template_id": tid}]}
    if trigger:
        body["trigger"] = trigger
    r = world.admin.post("/api/outreach/sequences", json=body)
    assert r.status_code == 200, r.text
    sid = r.json()["sequence_id"]
    if active:
        assert world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": True}).status_code == 200
    return sid


def queue(world, client=None):
    r = (client or world.staff).get("/api/outreach/queue")
    assert r.status_code == 200, r.text
    return r.json()


def send(world, run_id, client=None):
    return (client or world.staff).post(f"/api/outreach/runs/{run_id}/send")


# ---- who may do what ----------------------------------------------------------------------------------------------------------------
def test_permissions(world):
    tid = template(world)
    for url, body in (("/api/outreach/templates", {"name": "x_y", "label": "Nope", "variables": []}), (f"/api/outreach/templates/{tid}/active", {"active": False}),
                      ("/api/outreach/sequences", {"name": "Nope", "kind": "recall", "steps": [{"delay_days": 0, "template_id": tid}]}),
                      ("/api/outreach/review-link", {"url": LINK})):
        assert world.staff.post(url, json=body).status_code == 403, url
    assert world.staff.get("/api/outreach/templates?all=true").status_code == 403
    assert world.staff.get("/api/outreach/queue").status_code == 200 and world.staff.get("/api/outreach/sequences").status_code == 200
    world.platform_admin()
    root = world.client("root@platform.test")
    assert root.get("/api/outreach/queue").status_code == 403 and root.post("/api/outreach/send-batch", json={"ids": ["x"]}).status_code == 403
    from fastapi.testclient import TestClient
    assert TestClient(world.app).get("/api/outreach/queue").status_code == 401


# ---- templates and sequence rules -------------------------------------------------------------------------------------------------------
def test_template_rules(world):
    tid = template(world)
    assert world.admin.post("/api/outreach/templates", json={"name": "recall_6m", "label": "Dup", "variables": []}).status_code == 409
    r = world.admin.post("/api/outreach/templates", json={"name": "bad_vars", "label": "Bad", "variables": ["patient_phone"]})
    assert r.status_code == 422 and "patient_phone" in r.json()["detail"]["message"]                      # only the fixed list of values
    assert world.admin.post("/api/outreach/templates", json={"name": "too_many", "label": "Too many", "body_preview": "Hi {{3}}", "variables": ["clinic_name"]}).status_code == 422
    assert world.admin.post("/api/outreach/templates", json={"name": "Bad Name", "label": "Bad name", "variables": []}).status_code == 422
    sid = sequence(world, tid)
    assert world.admin.post(f"/api/outreach/templates/{tid}/active", json={"active": False}).status_code == 409       # an active sequence uses it
    world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": False})
    assert world.admin.post(f"/api/outreach/templates/{tid}/active", json={"active": False}).status_code == 200
    assert world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": True}).status_code == 409        # a retired template cannot run


def test_sequence_rules(world):
    tid = template(world)
    ok = {"name": "S1", "kind": "recall", "steps": [{"delay_days": 0, "template_id": tid}]}
    assert world.admin.post("/api/outreach/sequences", json=ok).status_code == 200
    assert world.admin.post("/api/outreach/sequences", json=ok).status_code == 409                           # same name
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S2", "steps": [{"delay_days": 3, "template_id": tid}, {"delay_days": 3, "template_id": tid}]}).status_code == 422
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S3", "steps": [{"delay_days": 0, "template_id": str(uuid.uuid4())}]}).status_code == 422
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S4", "steps": []}).status_code == 422
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S5", "kind": "custom"}).status_code == 422        # custom needs a trigger
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S6", "config": {"months": 0}}).status_code == 422
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S7", "kind": "custom", "trigger": "lapsed", "config": {"months": 12}}).status_code == 200
    assert world.admin.post("/api/outreach/sequences", json={**ok, "name": "S8", "kind": "post_care", "config": {"treatment_ids": [999999]}}).status_code == 422


# ---- the engine --------------------------------------------------------------------------------------------------------------------------
def test_recall_enrols_only_lapsed_consenting_whatsapp_patients_without_a_booking(world):
    sequence(world, template(world))
    want = patient(world, "Asha Rao", "+919000011111", last_visit="2026-02-01")
    patient(world, "Recent Visit", "+919000011112", last_visit="2026-09-01")                                 # seen 8 weeks ago
    patient(world, "Booked Already", "+919000011113", last_visit="2026-02-01", scheduled="2026-11-05")
    patient(world, "No Consent", "+919000011114", last_visit="2026-02-01", consent="unknown")
    patient(world, "Opted Out", "+919000011115", last_visit="2026-02-01", consent="revoked")
    patient(world, "Prefers SMS", "+919000011116", last_visit="2026-02-01", channel="sms")
    patient(world, "Never Visited", "+919000011117", last_visit=None)
    q = queue(world)
    assert [i["patient"]["id"] for i in q["items"]] == [want] and q["items"][0]["blockers"] == []
    assert q["items"][0]["message"] == "Hi Asha, it has been a while since your visit to Smilecraft Dental. Reply to book."


def test_the_queue_is_idempotent(world):
    sequence(world, template(world))
    patient(world)
    first, second = queue(world), queue(world)
    assert [i["run_id"] for i in first["items"]] == [i["run_id"] for i in second["items"]] and len(first["items"]) == 1
    assert world.q("SELECT COUNT(*) FROM sequence_enrolments")[0][0] == 1 and world.q("SELECT COUNT(*) FROM sequence_step_runs")[0][0] == 1


def test_an_inactive_sequence_enrols_nobody(world):
    sequence(world, template(world), active=False)
    patient(world)
    assert queue(world)["items"] == []


def test_a_booking_or_a_visit_after_enrolment_stops_a_recall(world):
    sequence(world, template(world), steps=None)
    pid = patient(world)
    assert len(queue(world)["items"]) == 1
    world.q("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status) SELECT ?, e.organization_id, e.id, '2026-11-20T05:00:00Z', 'scheduled' "
            "FROM treatment_episodes e WHERE e.patient_id = ?", str(uuid.uuid4()), pid)
    assert queue(world)["items"] == []
    assert world.q("SELECT status, stopped_reason FROM sequence_enrolments WHERE patient_id = ?", pid)[0] == ("stopped", "Patient booked or came in")


def test_opting_out_stops_the_sequence_even_with_a_step_waiting(world):
    sequence(world, template(world))
    pid = patient(world)
    assert len(queue(world)["items"]) == 1
    world.q("UPDATE patients SET communication_consent_status = 'revoked' WHERE id = ?", pid)
    assert queue(world)["items"] == [] or all(i["blockers"] for i in queue(world)["items"])
    assert world.q("SELECT status FROM sequence_enrolments WHERE patient_id = ?", pid)[0][0] == "stopped"


def test_steps_come_due_on_their_delay_and_the_sequence_completes(world):
    tid = template(world)
    sequence(world, tid, steps=[{"delay_days": 0, "template_id": tid}, {"delay_days": 14, "template_id": tid}])
    pid = patient(world)
    first = queue(world)["items"]
    assert len(first) == 1 and first[0]["step"] == 1
    assert send(world, first[0]["run_id"]).status_code == 200
    assert queue(world)["items"] == []                                                                       # step 2 is not due yet
    at(world, date(2026, 11, 8))                                                                             # 13 days later
    assert queue(world)["items"] == []
    at(world, date(2026, 11, 9))                                                                             # 14 days after enrolment
    second = queue(world)["items"]
    assert len(second) == 1 and second[0]["step"] == 2 and second[0]["blockers"] == []                       # a week has passed since the first message
    assert send(world, second[0]["run_id"]).status_code == 200
    queue(world)
    assert world.q("SELECT status, steps_done FROM sequence_enrolments WHERE patient_id = ?", pid)[0] == ("completed", 2)


def test_after_visit_sequences_enrol_on_a_recent_completed_visit_of_the_chosen_treatments(world):
    t1 = treatment_id(world)
    other = world.q("SELECT id FROM clinic_treatments WHERE organization_id = ? AND id <> ? ORDER BY id LIMIT 1", world.orgs["smilecraft"], t1)[0][0]
    tid = template(world, "post_care_1", "Check-in", "Hi {{1}}, how are you feeling after your visit?", ("patient_first_name",))
    sequence(world, tid, kind="post_care", steps=[{"delay_days": 1, "template_id": tid}], config={"treatment_ids": [t1]})
    mine = patient(world, "Right Treatment", "+919000022221", last_visit="2026-10-25")
    other_p = patient(world, "Other Treatment", "+919000022222", last_visit="2026-10-25")
    world.q("UPDATE treatment_episodes SET clinic_treatment_id = ? WHERE patient_id = ?", other, other_p)
    patient(world, "Old Visit", "+919000022223", last_visit="2026-10-01")                                    # outside the 3-day look-back
    assert queue(world)["items"] == []                                                                       # step 1 is due the day after enrolment
    at(world, date(2026, 10, 27))
    assert [i["patient"]["id"] for i in queue(world)["items"]] == [mine]


def test_a_visit_is_not_lost_when_nobody_opens_the_queue_for_a_few_days(world):
    """Enrolment only happens when the queue is opened, so opening it late must not drop the visits made in between."""
    sequence(world, template(world), kind="post_care")                                                       # default lookback: 3 days
    want = patient(world, last_visit=TODAY.isoformat())
    at(world, TODAY + timedelta(days=4))                                                                     # first opened 4 days after the visit
    assert [i["patient"]["id"] for i in queue(world)["items"]] == [want]


def test_catching_up_stops_at_two_weeks_and_turning_a_sequence_on_does_not_reach_back(world):
    tid = template(world)
    sid = sequence(world, tid, kind="post_care")
    patient(world, last_visit=TODAY.isoformat())
    at(world, TODAY + timedelta(days=15))
    assert queue(world)["items"] == []                                                                       # too old for a post-care message
    world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": False})
    patient(world, "Seen While Off", "+919000011112", last_visit=(TODAY + timedelta(days=16)).isoformat())
    at(world, TODAY + timedelta(days=21))
    world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": True})
    assert queue(world)["items"] == []


def test_a_full_batch_does_not_move_the_window_past_visits_still_waiting(world, monkeypatch):
    monkeypatch.setattr("retainiq.sequences.engine.ENROL_BATCH", 1)
    sequence(world, template(world), kind="post_care")
    patient(world, "Asha Rao", "+919000011111", last_visit=TODAY.isoformat())
    patient(world, "Bina Shah", "+919000011112", last_visit=TODAY.isoformat())
    at(world, TODAY + timedelta(days=3))
    assert len(queue(world)["items"]) == 1
    at(world, TODAY + timedelta(days=5))
    assert len(queue(world)["items"]) == 2


def rate_low(world, pid):
    world.q("INSERT INTO reviews (id, organization_id, patient_id, rating, status, received_at) VALUES (?, ?, ?, 2, 'received', '2026-10-10T00:00:00Z')", str(uuid.uuid4()), world.orgs["smilecraft"], pid)


def test_review_requests_go_to_patients_whatever_they_rated_and_need_the_link(world):
    """Asking only happier patients for a public review is review gating, so a rating never decides who is asked."""
    tid = template(world, "review_ask", "Review request", "Hi {{1}}, would you review {{2}}? {{3}}", ("patient_first_name", "clinic_name", "review_link"))
    sequence(world, tid, kind="review_request", steps=[{"delay_days": 0, "template_id": tid}])
    happy = patient(world, "Happy Patient", "+919000033331", last_visit="2026-10-25")
    unhappy = patient(world, "Unhappy Patient", "+919000033332", last_visit="2026-10-25")
    rate_low(world, unhappy)
    items = queue(world)["items"]
    assert sorted(i["patient"]["id"] for i in items) == sorted([happy, unhappy]) and "Missing: review link" in items[0]["blockers"][0]
    assert send(world, items[0]["run_id"]).status_code == 409 and not world.fake.templates
    assert world.admin.post("/api/outreach/review-link", json={"url": "http://insecure.example"}).status_code == 422
    assert world.admin.post("/api/outreach/review-link", json={"url": LINK}).status_code == 200
    assert send(world, items[0]["run_id"]).status_code == 200 and world.fake.templates[0]["params"][1:] == ["Smilecraft Dental", LINK]


def test_a_sequence_saved_with_the_old_low_rating_option_no_longer_filters(world):
    """Custom sequences could opt into the same filter; rows saved that way are still in the database."""
    sid = sequence(world, template(world), kind="custom", trigger="after_visit")
    world.q("UPDATE sequences SET config_json = ? WHERE id = ?", json.dumps({"lookback_days": 3, "treatment_ids": [], "skip_if_low_rating": True}), sid)
    unhappy = patient(world, last_visit="2026-10-25")
    rate_low(world, unhappy)
    assert [i["patient"]["id"] for i in queue(world)["items"]] == [unhappy]


# ---- sending -------------------------------------------------------------------------------------------------------------------------------
def test_sending_posts_the_template_records_the_message_and_audits_without_text(world):
    tid = template(world)
    sid = sequence(world, tid)
    pid = patient(world, "Asha Rao")
    run = queue(world)["items"][0]["run_id"]
    assert send(world, run).json() == {"run_id": run, "status": "sent"}
    assert world.fake.templates == [{"to": "919000011111", "name": "recall_6m", "language": "en", "params": ["Asha", "Smilecraft Dental"]}]
    m = world.q("SELECT message_type, direction, delivery_status, provider_message_id, body_text, campaign_id FROM messages WHERE provider_message_id = 'wamid.TPL1'")[0]
    assert m[:4] == ("template", "outbound", "sent", "wamid.TPL1") and m[4].startswith("Hi Asha") and m[5] == str(uuid.uuid5(uuid.UUID(sid), "campaign"))
    assert world.q("SELECT goal, channel, status FROM campaigns WHERE id = ?", m[5])[0] == ("win_back", "whatsapp", "sent")
    assert world.q("SELECT status FROM sequence_step_runs WHERE id = ?", run)[0][0] == "sent"
    audit = json.dumps(world.q("SELECT action, metadata_json FROM audit_logs WHERE entity_type = 'sequence_step_run'"))
    assert "outreach.sent" in audit and "Asha" not in audit and "Smilecraft" not in audit
    thread = world.staff.get(f"/api/conversations/{world.q('SELECT id FROM conversations WHERE patient_id = ?', pid)[0][0]}").json()
    assert thread["messages"][-1]["text"].startswith("Hi Asha")                                              # staff see it in the inbox thread


def test_a_step_is_sent_once_however_many_times_it_is_pressed(world):
    sequence(world, template(world))
    patient(world)
    run = queue(world)["items"][0]["run_id"]
    assert send(world, run).status_code == 200
    again = send(world, run)
    assert again.status_code == 409 and "already sent" in again.json()["detail"]["message"] and len(world.fake.templates) == 1


def test_nothing_is_sent_without_consent_a_connection_or_inside_the_weekly_cap(world):
    tid = template(world)
    sequence(world, tid)
    pid = patient(world)
    run = queue(world)["items"][0]["run_id"]
    world.q("UPDATE patients SET communication_consent_status = 'revoked' WHERE id = ?", pid)
    r = send(world, run)
    assert r.status_code == 409 and "agreed" in r.json()["detail"]["message"] and not world.fake.templates
    world.q("UPDATE patients SET communication_consent_status = 'granted' WHERE id = ?", pid)
    world.admin.post("/api/channels/whatsapp/disable")
    assert "not connected" in send(world, run).json()["detail"]["message"] and not world.fake.templates
    assert world.admin.post("/api/channels/whatsapp", json={"phone_number_id": NUMBER, "business_account_id": "200000000001", "access_token": TOKEN}).json()["ok"]
    assert send(world, run).status_code == 200
    # a second sequence for the same patient, due the same day: held back by the weekly cap
    sequence(world, tid, kind="custom", name="Another", trigger="lapsed", config={"months": 3})
    items = queue(world)["items"]
    assert len(items) == 1 and "At most one message a week" in items[0]["blockers"][-1]
    assert send(world, items[0]["run_id"]).status_code == 409 and len(world.fake.templates) == 1


def test_skip_advances_and_can_remove_the_patient(world):
    tid = template(world)
    sequence(world, tid, steps=[{"delay_days": 0, "template_id": tid}, {"delay_days": 1, "template_id": tid}])
    a = patient(world, "Asha Rao", "+919000011111")
    b = patient(world, "Bina Rao", "+919000011112")
    items = {i["patient"]["id"]: i["run_id"] for i in queue(world)["items"]}
    assert world.staff.post(f"/api/outreach/runs/{items[a]}/skip", json={"reason": "called her instead"}).status_code == 200
    assert world.staff.post(f"/api/outreach/runs/{items[b]}/skip", json={"stop": True}).status_code == 200
    assert world.q("SELECT steps_done, status FROM sequence_enrolments WHERE patient_id = ?", a)[0] == (1, "active")
    assert world.q("SELECT status, stopped_reason FROM sequence_enrolments WHERE patient_id = ?", b)[0] == ("stopped", "Removed by staff")
    assert world.staff.post(f"/api/outreach/runs/{items[a]}/skip", json={}).status_code == 409                   # already decided
    at(world, date(2026, 10, 27))
    assert [i["patient"]["id"] for i in queue(world)["items"]] == [a] and not world.fake.templates


def test_a_provider_failure_is_recorded_and_the_step_can_be_retried(world):
    sequence(world, template(world))
    patient(world)
    run = queue(world)["items"][0]["run_id"]
    world.fake.fail_next = ProviderError("(#132001) Template does not exist", "132001")
    r = send(world, run)
    assert r.status_code == 502 and "132001" not in r.json()["detail"]["message"]
    assert world.q("SELECT status FROM sequence_step_runs WHERE id = ?", run)[0][0] == "failed"
    assert world.q("SELECT delivery_status, error_code FROM messages WHERE campaign_id IS NOT NULL ORDER BY created_at DESC LIMIT 1")[0] == ("failed", "132001")
    item = queue(world)["items"][0]
    assert item["status"] == "failed" and item["blockers"] == [] and world.staff.post(f"/api/outreach/runs/{run}/retry").status_code == 200
    assert send(world, run).status_code == 200 and len(world.fake.templates) == 1
    assert world.staff.post(f"/api/outreach/runs/{run}/retry").status_code == 409                               # only a failed step can be retried


def test_a_send_that_was_interrupted_comes_back_as_failed(world):
    sequence(world, template(world))
    patient(world)
    run = queue(world)["items"][0]["run_id"]
    world.q("UPDATE sequence_step_runs SET status = 'sending', decided_at = '2026-10-20T00:00:00Z' WHERE id = ?", run)
    item = queue(world)["items"][0]
    assert item["status"] == "failed" and "Interrupted" in item["note"]


def test_batch_sends_what_it_can_and_reports_the_rest(world):
    sequence(world, template(world))
    ok = patient(world, "Asha Rao", "+919000011111")
    bad = patient(world, "Bina Rao", "+919000011112")
    ids = {i["patient"]["id"]: i["run_id"] for i in queue(world)["items"]}
    world.q("UPDATE patients SET communication_consent_status = 'revoked' WHERE id = ?", bad)
    r = world.staff.post("/api/outreach/send-batch", json={"ids": [ids[ok], ids[bad], ids[ok]]})
    out = r.json()
    assert (out["sent"], out["blocked"], out["failed"]) == (1, 1, 0) and len(world.fake.templates) == 1
    assert world.staff.post("/api/outreach/send-batch", json={"ids": []}).status_code == 422
    assert world.staff.post("/api/outreach/send-batch", json={"ids": [str(uuid.uuid4())] * 21}).status_code == 422


# ---- isolation and reporting -----------------------------------------------------------------------------------------------------------------
def test_another_clinic_cannot_see_or_act_on_a_step(world):
    sequence(world, template(world))
    patient(world)
    run = queue(world)["items"][0]["run_id"]
    o = world.client("owner@skin.test")
    assert queue(world, o)["items"] == [] or all(i["run_id"] != run for i in queue(world, o)["items"])
    for url in ("send", "retry"):
        assert o.post(f"/api/outreach/runs/{run}/{url}").status_code == 404
    assert o.post(f"/api/outreach/runs/{run}/skip", json={}).status_code == 404
    assert [s["name"] for s in o.get("/api/outreach/sequences").json()] == [] and o.get("/api/outreach/templates").json()["templates"] == []
    assert world.q("SELECT status FROM sequence_step_runs WHERE id = ?", run)[0][0] == "due"


def test_templates_cannot_be_used_across_clinics(world):
    tid = template(world)
    o = world.client("owner@skin.test")
    r = o.post("/api/outreach/sequences", json={"name": "Steal", "kind": "recall", "steps": [{"delay_days": 0, "template_id": tid}]})
    assert r.status_code == 422


def test_sent_messages_are_credited_to_recall_revenue_and_counted_in_the_stats(world):
    sid = sequence(world, template(world))
    pid = patient(world)
    run = queue(world)["items"][0]["run_id"]
    send(world, run)
    org = world.orgs["smilecraft"]
    world.q("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, revenue_amount_paise) SELECT ?, e.organization_id, e.id, ?, 'completed', 150000 "
            "FROM treatment_episodes e WHERE e.patient_id = ?", str(uuid.uuid4()), world.q("SELECT left(sent_at, 10) || 'T23:00:00Z' FROM messages WHERE provider_message_id = 'wamid.TPL1'")[0][0], pid)
    gw = PolicyGateway(world.db, org, as_of="2099-01-01")
    assert gw.execute("SELECT revenue_paise FROM recovered_revenue_v1 WHERE patient_id = ?", [pid]).rows == [(150000,)]
    stats = next(s for s in world.staff.get("/api/outreach/sequences").json() if s["sequence_id"] == sid)["stats"]
    assert stats["steps_sent"] == 1 and stats["active_enrolments"] + stats["completed_enrolments"] + stats["stopped_enrolments"] == 1
    assert not PolicyGateway(world.db, org).execute("SELECT * FROM sequence_enrolments").ok                    # the agent reads the view, never the tables


def test_turning_a_sequence_off_hides_and_blocks_its_waiting_steps(world):
    sid = sequence(world, template(world))
    patient(world)
    run = queue(world)["items"][0]["run_id"]
    world.admin.post(f"/api/outreach/sequences/{sid}/active", json={"active": False})
    assert queue(world)["items"] == []
    r = send(world, run)
    assert r.status_code == 409 and "turned off" in r.json()["detail"]["message"] and not world.fake.templates


def test_the_dashboard_lists_sequences_with_their_counts(world):
    sid = sequence(world, template(world))
    patient(world)
    queue(world)
    seqs = world.staff.get("/api/dashboard").json()["sequences"]
    assert [(s["name"], s["active"], s["active_enrolments"], s["steps_due"]) for s in seqs if s["sequence_id"] == sid] == [("recall seq", True, 1, 1)]


def test_inbox_items_carry_the_campaign_that_last_messaged_the_patient(world):
    sequence(world, template(world))
    pid = patient(world)
    send(world, queue(world)["items"][0]["run_id"])
    item = next(i for i in world.staff.get("/api/inbox").json() if i["party"]["id"] == pid)
    assert item["campaign"] == {"name": "recall seq", "category": "recall"}
    others = [i for i in world.staff.get("/api/inbox").json() if i["party"]["id"] != pid]
    assert others and all(i["campaign"] is None or i["campaign"]["category"] in ("recall", "post_care", "review", "other") for i in others)


def test_patient_search_finds_phone_numbers_within_the_clinic_only(world):
    pid = patient(world, "Phone Findable", "+919876544321")
    other = world.q("SELECT id FROM organizations WHERE id <> ? LIMIT 1", world.orgs["smilecraft"])[0][0]
    world.q("INSERT INTO patients (id, organization_id, phone, name) VALUES (?, ?, '+919876544321', 'Other Clinic Person')", str(uuid.uuid4()), other)
    hits = world.staff.get("/api/patients?q=98765 44321").json()
    assert [h["patient_id"] for h in hits] == [pid] and "phone" in hits[0]["detail"]
    assert world.staff.get("/api/patients?q=44321").json()[0]["patient_id"] == pid
    assert world.staff.get("/api/patients?q=12").json() == []                                                  # too short to be a number or a name


def test_removing_a_step_someone_is_waiting_on_does_not_break_the_queue(world):
    tid = template(world)
    steps = [{"delay_days": 0, "template_id": tid}, {"delay_days": 14, "template_id": tid}]
    sid = sequence(world, tid, steps=steps)
    pid = patient(world)
    assert send(world, queue(world)["items"][0]["run_id"]).status_code == 200
    at(world, TODAY + timedelta(days=14))
    waiting = queue(world)["items"][0]["run_id"]
    assert world.admin.post(f"/api/outreach/sequences/{sid}", json={"name": "recall seq", "kind": "recall", "config": {}, "steps": steps[:1]}).status_code == 200
    assert queue(world)["items"] == []
    assert world.q("SELECT status, reason FROM sequence_step_runs WHERE id = ?", waiting)[0] == ("skipped", "This step was removed from the sequence.")
    assert world.q("SELECT status, steps_done FROM sequence_enrolments WHERE patient_id = ?", pid)[0] == ("completed", 1)
    assert send(world, waiting).status_code in (404, 409)
