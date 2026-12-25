"""Turns a dry run of a clinic's follow-ups into findings. Plain code: the counting is done here, never by a model.

    findings = diagnose(outreach.dry_run(slug))
"""
from collections import Counter
from enum import StrEnum

from pydantic import BaseModel


class Code(StrEnum):
    NO_ACTIVE_SEQUENCE = "NO_ACTIVE_SEQUENCE"
    QUEUE_STALE = "QUEUE_STALE"
    VISITS_MISSED = "VISITS_MISSED"
    NOBODY_ELIGIBLE = "NOBODY_ELIGIBLE"
    WAITING_ON_STAFF = "WAITING_ON_STAFF"
    ACCOUNT_INACTIVE = "ACCOUNT_INACTIVE"
    BLOCKED = "BLOCKED"
    SEND_FAILED = "SEND_FAILED"
    SEND_INTERRUPTED = "SEND_INTERRUPTED"


class Finding(BaseModel):
    code: Code
    count: int = 0
    details: dict = {}


def diagnose(facts: dict) -> list[Finding]:
    """An empty list means nothing is wrong. Counts stop at the engine's enrolment batch, so large backlogs read low."""
    active = [s for s in facts["sequences"] if s["active"]]
    if not active:
        return [Finding(code=Code.NO_ACTIVE_SEQUENCE, details={"sequences_off": len(facts["sequences"])})]

    out: list[Finding] = []
    refresh, steps = facts["refresh"], facts["steps"]
    if not facts["account_ok"]:
        out.append(Finding(code=Code.ACCOUNT_INACTIVE))
    if refresh["enrolled"] or refresh["due"]:
        out.append(Finding(code=Code.QUEUE_STALE, count=refresh["due"], details={"not_yet_enrolled": refresh["enrolled"]}))
    if facts["missed_visits"]:
        out.append(Finding(code=Code.VISITS_MISSED, count=sum(facts["missed_visits"].values()), details={"by_sequence": facts["missed_visits"]}))

    ready = [s for s in steps if s["status"] == "due" and s["waiting"] and not s["blockers"]]
    if ready:
        out.append(Finding(code=Code.WAITING_ON_STAFF, count=len(ready)))

    # no_account has its own finding; a step held by it alone is not blocked for another reason
    held = [[b for b in s["blockers"] if b != "no_account"] for s in steps if s["status"] == "due"]
    held = [h for h in held if h]
    if held:
        out.append(Finding(code=Code.BLOCKED, count=len(held), details={"by_blocker": dict(Counter(b for h in held for b in h))}))

    interrupted = sum(s["interrupted"] for s in steps)
    if interrupted:
        out.append(Finding(code=Code.SEND_INTERRUPTED, count=interrupted))
    failed = [s for s in steps if s["status"] == "failed" and not s["interrupted"]]
    if failed:
        out.append(Finding(code=Code.SEND_FAILED, count=len(failed), details={
            "by_error_code": dict(Counter(s["error_code"] or "unknown" for s in failed)),
            "retryable": sum(s["retryable"] is True for s in failed)}))

    if not (refresh["enrolled"] or steps or facts["active_enrolments"] or facts["missed_visits"]):
        out.append(Finding(code=Code.NOBODY_ELIGIBLE, details=facts["patients"]))
    return out
