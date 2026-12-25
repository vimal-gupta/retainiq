"""Ask OpsPilot why a clinic's follow-ups are not going out, and approve a recovery.

    uv run --group opspilot python -m retainiq.opspilot <clinic-slug> --email you@clinic.example [--no-model]

Signs in with that user's password; only an admin or owner of the clinic can approve. Uses DATABASE_URL, CHANNEL_SECRET_KEY (without it the
clinic's WhatsApp reads as not connected) and, for the explanation, GROQ_API_KEY. It does not apply schema changes: start the app first.
"""
import argparse
import getpass
import os
import sys

from langsmith import tracing_context
from langgraph.types import Command

from retainiq.auth.service import AuthError, AuthService, hash_token
from retainiq.channel_gateway.crypto import SecretBox
from retainiq.channel_gateway.service import ChannelService
from retainiq.channel_gateway.whatsapp import WhatsAppCloud
from retainiq.data.db import default_dsn
from retainiq.drafting import clinic_today
from retainiq.opspilot.graph import build_graph
from retainiq.opspilot.llm import GatewayChatModel
from retainiq.sequences.service import OutreachService
from retainiq.transactions.tenants import TenantRegistry


def run(outreach: OutreachService, slug: str, actor: str, model: GatewayChatModel | None, choose=None, show=print) -> dict:
    """One investigation, asking `choose` for the approval. Returns the final state."""
    graph = build_graph(outreach, slug, actor, model)
    config = {"configurable": {"thread_id": "cli"}}
    with tracing_context(enabled=False):            # LangSmith switches itself on from environment variables; never for a real clinic
        state = graph.invoke({}, config)
        while "__interrupt__" in state:
            waiting = state["__interrupt__"][0].value
            for f in waiting["findings"]:
                show(f"  {f['code']}: {f['count']} {f['details']}")
            for n, p in enumerate(waiting["proposals"], 1):
                show(f"  [{n}] {p['action']} {p['effects']} {p['targets']}")
            answer = (choose or input)("Approve which number? (Enter for none) ").strip()
            picked = waiting["proposals"][int(answer) - 1]["id"] if answer.isdigit() and 0 < int(answer) <= len(waiting["proposals"]) else ""     # LangGraph ignores a resume of None
            state = graph.invoke(Command(resume=picked), config)
    return state


def main() -> int:
    ap = argparse.ArgumentParser(prog="retainiq.opspilot", description="Why are follow-ups not going out?")
    ap.add_argument("clinic")
    ap.add_argument("--email", required=True)
    ap.add_argument("--db", default=os.environ.get("DATABASE_URL") or default_dsn())
    ap.add_argument("--no-model", action="store_true", help="findings and actions only, no LLM calls")
    args = ap.parse_args()

    tenants = TenantRegistry(args.db)
    if args.clinic not in tenants:
        print("Unknown clinic.", file=sys.stderr)
        return 2
    auth = AuthService(args.db)
    try:
        token, who = auth.login(args.email, getpass.getpass("Password: "))
    except AuthError as e:
        print(e, file=sys.stderr)
        return 1
    try:
        if who.must_change_password:
            print("Change your password in the web app first.", file=sys.stderr)
            return 1
        model = None
        if not args.no_model and os.environ.get("GROQ_API_KEY"):
            from retainiq.agent.groq_llm import GroqLLM  # lazy: needs GROQ_API_KEY
            model = GatewayChatModel(llm=GroqLLM())
        channels = ChannelService(args.db, tenants, {"whatsapp": WhatsAppCloud()}, SecretBox.from_env())
        outreach = OutreachService(args.db, tenants, channels, clinic_today)
        state = run(outreach, args.clinic, who.actor, model)
        if state.get("tokens"):
            outreach.record_llm_usage(args.clinic, "opspilot", state["tokens"])
        for f in state["findings"]:
            print(f"{f['code']}: {f['count']} {f['details']}")
        if not state["findings"]:
            print("Nothing is wrong.")
        if state.get("outcome"):
            print("Action:", state["outcome"])
        if state.get("explanation"):
            print("\nModel's explanation (check it against the findings above):\n" + state["explanation"])
        return 0
    finally:
        auth.logout(hash_token(token))


if __name__ == "__main__":
    sys.exit(main())
