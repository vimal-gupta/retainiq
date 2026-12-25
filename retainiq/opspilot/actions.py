"""What OpsPilot may do about a finding, and doing it once a person approves. Plain code: nothing here is chosen or written by a model.

    proposals = plan(outreach, slug)
    result = execute(outreach, slug, proposals[0].id, actor="user:<id>")

POLICY is the whole list: an action that is not in it cannot be proposed or run, so sending, skipping and changing consent, templates or
records are forbidden by absence. Approval names a proposal by id, a hash of the clinic, action and exact targets; execution diagnoses
again and runs only if that same proposal still comes out, so nobody approves one thing and gets another.
"""
import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel

from retainiq.auth.permissions import role_permissions
from retainiq.channel_gateway.service import ChannelError
from retainiq.opspilot.diagnosis import Code, Finding, diagnose
from retainiq.sequences.service import OutreachService


class Action(StrEnum):
    REFRESH_QUEUE = "refresh_queue"
    RETRY_STEPS = "retry_steps"
    ACTIVATE_SEQUENCE = "activate_sequence"


@dataclass(frozen=True)
class Rule:
    finding: Code
    permission: str          # needed on top of opspilot.use; the same one the button for this action needs


POLICY = {
    Action.REFRESH_QUEUE: Rule(Code.QUEUE_STALE, "outreach.view"),
    Action.RETRY_STEPS: Rule(Code.SEND_FAILED, "outreach.send"),
    Action.ACTIVATE_SEQUENCE: Rule(Code.NO_ACTIVE_SEQUENCE, "outreach.manage"),
}


class Proposal(BaseModel):
    id: str
    action: Action
    targets: list[str] = []          # sequence or step-run ids
    effects: dict[str, int]          # what it would change, e.g. patients enrolled and steps that come due; enrolment stops at the engine's batch


class Result(BaseModel):
    action: Action
    done: dict[str, int]             # what it did change, same keys
    remaining: list[Finding]         # the diagnosis afterwards


class NotAllowed(Exception):
    """Refused: the person may not do this, or the proposal is no longer what the clinic's data calls for."""


def _proposal(org: str, action: Action, targets: list[str], effects: dict[str, int]) -> Proposal:
    digest = hashlib.sha256(json.dumps([org, action, targets, effects], sort_keys=True).encode()).hexdigest()[:16]
    return Proposal(id=digest, action=action, targets=targets, effects=effects)


def _moves(refresh: dict) -> dict[str, int]:
    return {"enrolled": refresh["enrolled"], "due": refresh["due"]}


def plan(outreach: OutreachService, slug: str) -> list[Proposal]:
    """The recoveries the current diagnosis allows. Changes nothing."""
    org = outreach.tenants[slug]
    facts = outreach.dry_run(slug)
    found = {f.code for f in diagnose(facts)}
    out: list[Proposal] = []
    for action, rule in POLICY.items():
        if rule.finding not in found:
            continue
        if action is Action.REFRESH_QUEUE:
            out.append(_proposal(org, action, [], _moves(facts["refresh"])))
        elif action is Action.RETRY_STEPS:
            # only a failure the provider called temporary; an interrupted send may have arrived, so a person checks the thread instead
            runs = sorted(s["run_id"] for s in facts["steps"] if s["status"] == "failed" and not s["interrupted"] and s["retryable"] is True)
            if runs:
                out.append(_proposal(org, action, runs, {"steps": len(runs)}))
        else:
            for seq in facts["sequences"]:
                if seq["runnable"]:
                    after = outreach.dry_run(slug, activate=seq["id"])
                    out.append(_proposal(org, action, [seq["id"]], _moves(after["refresh"])))
    return out


def execute(outreach: OutreachService, slug: str, proposal_id: str, *, actor: str) -> Result:
    """Run one proposal a person approved. Their role is read from the database now, not taken from the caller. No action sends a message."""
    role = outreach.member_role(slug, actor)
    allowed = role_permissions(role) if role else frozenset()
    if "opspilot.use" not in allowed:
        raise NotAllowed("Your role does not allow this.")
    proposal = next((p for p in plan(outreach, slug) if p.id == proposal_id), None)
    if proposal is None:
        raise NotAllowed("This proposal is out of date. Run the diagnosis again.")
    if POLICY[proposal.action].permission not in allowed:
        raise NotAllowed("Your role does not allow this.")

    def record(event: str, **meta) -> None:
        outreach.record(slug, actor, f"opspilot.{event}", "opspilot_proposal", proposal.id,
                        {"action": proposal.action, "targets": proposal.targets, **meta})

    record("approved", effects=proposal.effects)
    try:
        done = _run(outreach, slug, proposal, actor)
    except Exception as e:
        record("failed", error=type(e).__name__)
        raise
    record("executed", done=done)
    return Result(action=proposal.action, done=done, remaining=diagnose(outreach.dry_run(slug)))


def _run(outreach: OutreachService, slug: str, proposal: Proposal, actor: str) -> dict[str, int]:
    if proposal.action is Action.REFRESH_QUEUE:
        return _moves(outreach.queue(slug)["refresh"])
    if proposal.action is Action.ACTIVATE_SEQUENCE:
        outreach.set_sequence_active(slug, actor, proposal.targets[0], True)
        return _moves(outreach.queue(slug)["refresh"])        # turning it on enrols nobody by itself: the next queue run does
    done = 0
    for run_id in proposal.targets:
        try:
            outreach.retry_run(slug, run_id, actor)          # back to 'due': a person still presses Send
            done += 1
        except ChannelError:
            pass                                             # someone else dealt with this one meanwhile
    return {"steps": done}
