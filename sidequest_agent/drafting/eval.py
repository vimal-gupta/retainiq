"""Run the draft eval set against the real model.

uv run --env-file .env python -m sidequest_agent.drafting.eval [clinic_slug]

Scores kind, status, missing fields and exact field values per case. Re-run on every prompt or model change.
"""
import json
import sys
from datetime import date
from pathlib import Path

from shared.retainiq_data import db
from sidequest_agent.agent.groq_llm import GroqLLM
from sidequest_agent.drafting import Drafter
from sidequest_agent.policy_gateway import PolicyGateway

CASES = Path(__file__).parent / "evals" / "cases.jsonl"


def check(res, expect: dict) -> list[str]:
    fails = []
    if "kind" in expect and res.kind != expect["kind"]:
        fails.append(f"kind {res.kind!r} != {expect['kind']!r}")
    allowed = expect.get("status")
    allowed = [allowed] if isinstance(allowed, str) else allowed
    if allowed and res.status not in allowed:
        fails.append(f"status {res.status!r} not in {allowed}")
    if "missing" in expect and sorted(res.missing) != sorted(expect["missing"]):
        fails.append(f"missing {res.missing} != {expect['missing']}")
    for k, v in expect.get("fields", {}).items():
        if res.draft.get(k) != v:
            fails.append(f"{k} {res.draft.get(k)!r} != {v!r}")
    return fails


def main() -> None:
    slug = sys.argv[1] if len(sys.argv) > 1 else "smilecraft"
    dsn = db.default_dsn()
    tenant = db.query(dsn, "SELECT id FROM organizations WHERE slug = ?", slug)[0][0]
    llm, gw = GroqLLM(), PolicyGateway(dsn, tenant)
    cases = [json.loads(line) for line in CASES.read_text().splitlines() if line.strip()]
    passed = tokens = 0
    for c in cases:
        res = Drafter(llm, gw, lambda c=c: date.fromisoformat(c["today"])).draft(c["text"])
        fails = check(res, c["expect"])
        tokens += res.tokens
        passed += not fails
        print(("PASS " if not fails else "FAIL ") + c["text"][:70] + ("" if not fails else "\n     " + "; ".join(fails)))
    print(f"\n{passed}/{len(cases)} passed, {tokens} tokens")


if __name__ == "__main__":
    main()
