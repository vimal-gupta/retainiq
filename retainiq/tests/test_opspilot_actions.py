"""OpsPilot actions: only what the policy lists, only after an approval by someone allowed, only on the clinic's own data, never a send."""
import json

import pytest

from retainiq.auth.permissions import role_permissions
from retainiq.channel_gateway.provider import ProviderError
from retainiq.opspilot.actions import Action, NotAllowed, execute, plan
from retainiq.tests.test_outreach import TODAY, patient, queue, send, sequence, template, world  # noqa: F401


def actor(world, email):
    return "user:" + world.q("SELECT id FROM users WHERE email = ?", email)[0][0]


def proposals(world, slug="smilecraft"):
    return plan(world.svc.outreach, slug)


def run(world, proposal_id, who="admin@smile.test", slug="smilecraft"):
    return execute(world.svc.outreach, slug, proposal_id, actor=actor(world, who))


def audit(world):
    return world.q("SELECT action, metadata_json FROM audit_logs WHERE action LIKE 'opspilot.%' ORDER BY seq")


def stale(world):
    sequence(world, template(world), kind="post_care")
    patient(world, last_visit=TODAY.isoformat())


def failed(world, retryable):
    sequence(world, template(world))
    patient(world)
    run_id = queue(world)["items"][0]["run_id"]
    world.fake.fail_next = ProviderError("boom", "130429", retryable=retryable)
    assert send(world, run_id).status_code == 502
    return run_id


def test_only_admins_and_owners_get_the_permission():
    assert {r for r in ("staff", "clinician", "admin", "owner", "demo") if "opspilot.use" in role_permissions(r)} == {"admin", "owner"}


def test_refreshing_runs_after_approval_and_is_audited(world):
    stale(world)
    [p] = proposals(world)
    assert (p.action, p.effects) == (Action.REFRESH_QUEUE, {"enrolled": 1, "due": 1})
    assert not world.q("SELECT 1 FROM sequence_enrolments WHERE organization_id = ?", world.orgs["smilecraft"])      # planning changes nothing
    r = run(world, p.id)
    assert r.done == p.effects and [f.code for f in r.remaining] == ["WAITING_ON_STAFF"]
    assert [a for a, _ in audit(world)] == ["opspilot.approved", "opspilot.executed"]
    assert world.fake.templates == []


def test_a_temporary_failure_can_be_retried_and_nothing_is_sent(world):
    run_id = failed(world, retryable=True)
    [p] = proposals(world)
    assert (p.action, p.targets) == (Action.RETRY_STEPS, [run_id])
    assert run(world, p.id).done == {"steps": 1}
    assert world.q("SELECT status FROM sequence_step_runs WHERE id = ?", run_id)[0][0] == "due" and world.fake.templates == []


def test_no_retry_is_offered_for_a_permanent_failure_or_an_interrupted_send(world):
    run_id = failed(world, retryable=False)
    assert proposals(world) == []
    world.q("UPDATE sequence_step_runs SET status = 'sending', reason = NULL, decided_at = '2026-01-01T00:00:00Z' WHERE id = ?", run_id)
    assert proposals(world) == []


def test_activation_says_how_many_would_be_enrolled_and_skips_sequences_that_cannot_run(world):
    sid = sequence(world, template(world), active=False)
    retired = template(world, "old_one", "Old")
    sequence(world, retired, name="broken", active=False)
    world.q("UPDATE message_templates SET active = 0 WHERE id = ?", retired)
    patient(world)
    [p] = proposals(world)
    assert (p.action, p.targets, p.effects) == (Action.ACTIVATE_SEQUENCE, [sid], {"enrolled": 1, "due": 1})
    assert world.q("SELECT active FROM sequences WHERE id = ?", sid)[0][0] == 0
    assert run(world, p.id).done == p.effects
    assert world.q("SELECT active FROM sequences WHERE id = ?", sid)[0][0] == 1


def test_people_without_the_permission_are_refused_and_nothing_changes(world):
    stale(world)
    [p] = proposals(world)
    for who in ("staff@smile.test", "owner@skin.test"):                  # too junior; an owner, but of another clinic
        with pytest.raises(NotAllowed):
            run(world, p.id, who)
    for who in ("", "demo:front-desk"):
        with pytest.raises(NotAllowed):
            execute(world.svc.outreach, "smilecraft", p.id, actor=who)
    assert audit(world) == [] and not world.q("SELECT 1 FROM sequence_enrolments WHERE organization_id = ?", world.orgs["smilecraft"])


def test_a_proposal_that_no_longer_matches_is_refused(world):
    stale(world)
    [p] = proposals(world)
    patient(world, "Bina Shah", "+919000011112", last_visit=TODAY.isoformat())                  # now two, not the one approved
    with pytest.raises(NotAllowed, match="out of date"):
        run(world, p.id)
    assert audit(world) == []


def test_another_clinic_cannot_use_a_proposal(world):
    stale(world)
    [p] = proposals(world)
    assert p.id not in {x.id for x in proposals(world, "clearskin")}
    with pytest.raises(NotAllowed, match="out of date"):
        run(world, p.id, "owner@skin.test", slug="clearskin")


def test_a_failing_action_is_recorded_without_detail(world, monkeypatch):
    stale(world)
    [p] = proposals(world)

    def boom(slug):
        raise RuntimeError("secret patient text")

    monkeypatch.setattr(world.svc.outreach, "queue", boom)
    with pytest.raises(RuntimeError):
        run(world, p.id)
    assert [a for a, _ in audit(world)] == ["opspilot.approved", "opspilot.failed"]
    assert "secret" not in json.dumps(audit(world))
