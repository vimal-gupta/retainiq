"""OpsPilot diagnosis: each planted cause is found, the dry run changes nothing, and it stays inside one clinic. No LLM involved."""
import json
from datetime import timedelta

from retainiq.channel_gateway.provider import ProviderError
from retainiq.opspilot.diagnosis import Code, diagnose
from retainiq.tests.test_outreach import TODAY, at, patient, queue, send, sequence, template, world  # noqa: F401

TABLES = ("sequences", "sequence_enrolments", "sequence_step_runs", "messages", "conversations", "audit_logs")


def facts(world, slug="smilecraft"):
    return world.svc.outreach.dry_run(slug)


def found(world):
    return {f.code: f for f in diagnose(facts(world))}


def snapshot(world):
    return {t: sorted(map(repr, world.q(f"SELECT * FROM {t}"))) for t in TABLES}


def waiting_step(world, **kw):
    sid = sequence(world, template(world), **kw)
    patient(world)
    return sid, queue(world)["items"][0]["run_id"]


def test_no_sequence_running(world):
    sequence(world, template(world), active=False)
    f = found(world)
    assert list(f) == [Code.NO_ACTIVE_SEQUENCE] and f[Code.NO_ACTIVE_SEQUENCE].details == {"sequences_off": 1}


def test_stale_queue_is_reported_and_the_dry_run_writes_nothing(world):
    sequence(world, template(world), kind="post_care")
    patient(world, last_visit=TODAY.isoformat())
    at(world, TODAY + timedelta(days=2))
    before = snapshot(world)
    f = found(world)
    assert snapshot(world) == before
    assert list(f) == [Code.QUEUE_STALE] and f[Code.QUEUE_STALE].count == 1
    assert len(queue(world)["items"]) == 1                                  # the real run does what the dry run said


def test_visits_beyond_the_catch_up_are_reported_as_missed(world):
    sequence(world, template(world), kind="post_care")
    patient(world, last_visit=TODAY.isoformat())
    patient(world, "Bina Shah", "+919000011112", last_visit=(TODAY + timedelta(days=18)).isoformat())
    at(world, TODAY + timedelta(days=20))
    f = found(world)
    assert f[Code.VISITS_MISSED].count == 1 and f[Code.QUEUE_STALE].count == 1


def test_nobody_has_consented(world):
    sequence(world, template(world))
    patient(world, consent="revoked")
    f = found(world)
    assert list(f) == [Code.NOBODY_ELIGIBLE] and f[Code.NOBODY_ELIGIBLE].details["no_consent"] >= 1


def test_blocked_step_names_the_blocker(world):
    tid = template(world, "review_ask", "Review request", "Hi {{1}}, would you review {{2}}? {{3}}", ("patient_first_name", "clinic_name", "review_link"))
    sequence(world, tid, kind="review_request")
    patient(world, last_visit=TODAY.isoformat())
    queue(world)
    f = found(world)
    assert list(f) == [Code.BLOCKED] and f[Code.BLOCKED].details["by_blocker"] == {"missing_value": 1}


def test_ready_steps_are_waiting_on_staff_and_a_disconnected_account_is_named(world):
    waiting_step(world)
    assert list(found(world)) == [Code.WAITING_ON_STAFF]
    world.q("UPDATE channel_accounts SET status = 'disabled' WHERE organization_id = ?", world.orgs["smilecraft"])
    assert list(found(world)) == [Code.ACCOUNT_INACTIVE]


def test_failed_sends_say_whether_a_retry_can_help(world):
    _, run_id = waiting_step(world)
    for retryable, expected in ((True, 1), (False, 0)):
        world.fake.fail_next = ProviderError("boom +919000011111", "130429", retryable=retryable)
        assert send(world, run_id).status_code == 502
        d = found(world)[Code.SEND_FAILED].details
        assert d == {"by_error_code": {"130429": 1}, "retryable": expected}


def test_a_send_stuck_mid_way_is_interrupted_not_failed(world):
    _, run_id = waiting_step(world)
    world.q("UPDATE sequence_step_runs SET status = 'sending', decided_at = '2026-01-01T00:00:00Z' WHERE id = ?", run_id)
    assert list(found(world)) == [Code.SEND_INTERRUPTED]
    assert world.q("SELECT status FROM sequence_step_runs WHERE id = ?", run_id)[0][0] == "sending"


def test_nothing_wrong_means_no_findings(world):
    tid = template(world)
    sequence(world, tid, steps=[{"delay_days": 0, "template_id": tid}, {"delay_days": 14, "template_id": tid}])
    patient(world)
    assert send(world, queue(world)["items"][0]["run_id"]).status_code == 200
    assert found(world) == {}


def test_the_result_holds_no_patient_data_and_nothing_from_another_clinic(world):
    waiting_step(world)
    text = json.dumps(facts(world))
    assert "Asha" not in text and "9000011111" not in text
    other = facts(world, "clearskin")
    assert other["sequences"] == [] and other["steps"] == [] and other["active_enrolments"] == 0
    assert [f.code for f in diagnose(other)] == [Code.NO_ACTIVE_SEQUENCE]
