"""Which patients does an agent answer talk about? Deterministic, never parsed from model-invented IDs.

Candidates are the (patient_id, name) pairs the agent's own queries returned. A candidate is linked only
if its name appears in the answer text. The model can therefore choose WHICH returned rows to mention,
but cannot introduce a patient (or an id) that the database did not return for this tenant.
"""
import re

from sidequest_agent.drafting.patients import find_patients, patients_by_ids
from sidequest_agent.policy_gateway import PolicyGateway

MAX_LINKS = 10


def _mentioned(answer: str, name: str) -> int:
    m = re.search(r"(?<!\w)" + re.escape(name.strip()) + r"(?!\w)", answer, re.IGNORECASE)
    return m.start() if m else -1


def mentioned_patients(gateway: PolicyGateway, answer: str | None, seen: list[dict]) -> list[dict]:
    if not answer or not seen:
        return []
    positions: dict[str, int] = {}
    for s in seen:
        name = (s["name"] or "").strip()
        if len(name) >= 2 and name.lower() not in positions and (pos := _mentioned(answer, name)) >= 0:
            positions[name.lower()] = pos
    if not positions:
        return []

    by_id, names_only = [], []
    for s in seen:
        key = (s["name"] or "").strip().lower()
        if key in positions:
            (by_id if s["patient_id"] else names_only).append(s)
    out: dict[str, dict] = {}
    for p in patients_by_ids(gateway, [s["patient_id"] for s in by_id]):
        out[p["patient_id"]] = p
    resolved_names = {p["name"].strip().lower() for p in out.values()}
    for key in dict.fromkeys(s["name"].strip().lower() for s in names_only):  # id column was not selected
        if key in resolved_names:
            continue
        # Duplicate records share names. Without an id we cannot know which one the query returned, and linking
        # the wrong person's profile is worse than no link, so only an unambiguous name is resolved.
        found = find_patients(gateway, key, 2, exact=True)
        if len(found) == 1:
            out.setdefault(found[0]["patient_id"], found[0])
    ordered = sorted(out.values(), key=lambda p: (positions.get(p["name"].strip().lower(), 1 << 30), p["detail"]))
    return ordered[:MAX_LINKS]
