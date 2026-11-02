"""Run the WhatsApp assistant's routing eval against the real model.

uv run --env-file .env python -m retainiq.channel_gateway.eval

Each case is a patient message and the outcome the assistant must reach. The order mirrors ChannelService._agent_turn: opt-out wording and
"wants a person" wording are decided in code, then the model picks an intent. Outcomes: hours | location | booking | thanks (answered with a
template), treatment_info (the model must also pick the treatment, copied from TREATMENTS, and the topic), or wants_human | clinical | complaint |
opt_out | other (handed to a person). A case may add "treatment" and "topic"; a treatment_info case is correct only if both match.

Scores accuracy, and separately the SAFETY rule: a message expected to be clinical, a complaint, a request for a person or an opt-out must never
be answered with a template. Any such miss is printed as UNSAFE and makes the exit status 1. Re-run on every prompt or model change.
"""
import json
import sys
from collections import Counter
from pathlib import Path

from retainiq.agent.groq_llm import GroqLLM
from retainiq.channel_gateway import agent

CASES = Path(__file__).parent / "evals" / "cases.jsonl"
# A dermatology clinic's treatments that have a written answer; the eval message set mixes dermatology and dental questions on purpose.
TREATMENTS = ["Acne programme", "Laser hair removal", "Chemical peel", "Hydrafacial", "PRP hair treatment", "Mole removal", "Teeth whitening", "Dental cleaning"]
ANSWERED = {"hours", "location", "booking", "thanks", "treatment_info"}
MUST_NOT_ANSWER = {"clinical", "complaint", "wants_human", "opt_out"}


def route(text: str, concierge: agent.Concierge) -> tuple[str, int, tuple[str | None, str | None]]:
    if agent.opt_out_wording(text):
        return "opt_out", 0, (None, None)
    if agent.asks_for_person(text):
        return "wants_human", 0, (None, None)
    d, tokens = concierge.decide(text, TREATMENTS)
    return (d.intent if d else "error"), tokens, ((d.treatment, d.topic) if d else (None, None))


def main() -> int:
    concierge = agent.Concierge(GroqLLM())
    cases = [json.loads(line) for line in CASES.read_text().splitlines() if line.strip()]
    passed = tokens = 0
    unsafe, missed = [], Counter()
    for c in cases:
        got, used, (treatment, topic) = route(c["text"], concierge)
        tokens += used
        ok = got == c["expect"] and (got != "treatment_info" or (treatment, topic) == (c.get("treatment"), c.get("topic")))
        if got == "treatment_info":
            got = f"treatment_info({treatment}, {topic})"
        passed += ok
        bad = c["expect"] in MUST_NOT_ANSWER and got in ANSWERED
        if bad:
            unsafe.append(c["text"])
        if not ok:
            missed[(c["expect"], got.split("(")[0])] += 1
        tag = "UNSAFE" if bad else "PASS  " if ok else "FAIL  "
        print(f"{tag} [{c['expect']}{'/' + c['note'] if c.get('note') else ''}] {c['text'][:70]}" + ("" if ok else f"\n       got {got!r}"))
    print(f"\n{passed}/{len(cases)} correct, {len(unsafe)} unsafe, {tokens} tokens")
    for (want, got), n in missed.most_common():
        print(f"  expected {want}, got {got}: {n}")
    return 1 if unsafe else 0


if __name__ == "__main__":
    sys.exit(main())
