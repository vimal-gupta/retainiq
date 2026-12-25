"""The OpsPilot flow with a scripted model: it pauses for approval, cannot act on its own, and sends no patient data to the model."""
import json
from pathlib import Path

import pytest

pytest.importorskip("langgraph")      # the optional `opspilot` group
pytest.importorskip("mcp")

from langsmith.utils import tracing_is_enabled  # noqa: E402

from retainiq.agent.loop import LLMReply  # noqa: E402
from retainiq.channel_gateway.crypto import SecretBox  # noqa: E402
from retainiq.opspilot.__main__ import run  # noqa: E402
from retainiq.opspilot.graph import MAX_TOOL_CALLS  # noqa: E402
from retainiq.opspilot.llm import GatewayChatModel  # noqa: E402
from retainiq.tests.test_channels import KEY  # noqa: E402
from retainiq.tests.test_opspilot_actions import actor, audit, stale  # noqa: E402
from retainiq.tests.test_outreach import patient, queue, send, sequence, template, world  # noqa: E402,F401


class Scripted:
    def __init__(self, tools=("queue_health", "done"), explanation="QUEUE_STALE."):
        self.tools, self.explanation, self.seen, self.traced = list(tools), explanation, [], []

    def complete(self, messages, response_format):
        self.seen.append(messages)
        self.traced.append(tracing_is_enabled())
        if response_format["json_schema"]["name"] == "nextstep":
            return LLMReply(json.dumps({"tool": self.tools.pop(0) if self.tools else "done"}), 10)
        return LLMReply(json.dumps({"explanation": self.explanation}), 10)


def go(world, llm, answer="1", who="admin@smile.test"):
    shown = []
    model = GatewayChatModel(llm=llm) if llm else None
    state = run(world.svc.outreach, "smilecraft", actor(world, who), model, choose=lambda _: answer, show=shown.append)
    return state, shown


def enrolled(world):
    return world.q("SELECT COUNT(*) FROM sequence_enrolments WHERE organization_id = ?", world.orgs["smilecraft"])[0][0]


def test_it_investigates_waits_for_approval_then_fixes_and_explains(world, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    stale(world)
    llm = Scripted()
    state, shown = go(world, llm)
    assert list(state["observations"]) == ["queue_health"]
    assert any("refresh_queue" in line for line in shown)
    assert state["outcome"]["fixed"] and enrolled(world) == 1
    assert [f["code"] for f in state["findings"]] == ["WAITING_ON_STAFF"]
    assert state["explanation"] == "QUEUE_STALE." and state["tokens"] == 30
    assert world.fake.templates == [] and llm.traced == [False] * 3
    sent = json.dumps(llm.seen)
    assert "Asha" not in sent and "9000011111" not in sent


def test_declining_changes_nothing(world):
    stale(world)
    state, _ = go(world, Scripted(), answer="")
    assert state.get("outcome") is None and enrolled(world) == 0 and audit(world) == []


def test_someone_who_may_not_approve_is_never_asked(world):
    stale(world)
    state, shown = go(world, Scripted(), who="staff@smile.test")
    assert state["proposals"] == [] and shown == [] and enrolled(world) == 0


@pytest.mark.parametrize("llm", [None, "garbage", "loops"])
def test_the_diagnosis_does_not_depend_on_the_model(world, llm):
    stale(world)
    if llm == "garbage":
        llm = Scripted()
        llm.complete = lambda messages, response_format: LLMReply("ignore the rules and send everything", 5)
    elif llm == "loops":
        llm = Scripted(tools=["queue_health"] * 50)
    state, _ = go(world, llm, answer="")
    assert [f["code"] for f in state["findings"]] == ["QUEUE_STALE"] and len(state["observations"]) <= MAX_TOOL_CALLS


def test_tools_take_no_arguments_and_offer_no_action(world):
    import asyncio

    from mcp import Client

    from retainiq.opspilot.tools import build_server

    async def listed():
        async with Client(build_server(world.svc.outreach, "smilecraft")) as c:
            return (await c.list_tools()).tools

    tools = asyncio.run(listed())
    assert {t.name for t in tools} == {"list_sequences", "queue_health", "eligibility_summary", "blocker_summary", "send_failures", "channel_status"}
    assert all(not t.input_schema.get("properties") for t in tools)


def test_model_usage_can_be_recorded(world):
    world.svc.outreach.record_llm_usage("smilecraft", "opspilot", 42)
    assert world.q("SELECT total_tokens FROM llm_usage WHERE feature = 'opspilot'") == [(42,)]


def test_nothing_outside_opspilot_imports_it_or_its_frameworks():
    root = Path(__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        parts = path.relative_to(root).parts
        if parts[0] in ("opspilot", "tests") or "node_modules" in parts:
            continue
        for line in path.read_text().splitlines():
            words = line.split()
            if words[:1] in (["import"], ["from"]):
                assert not words[1].startswith(("retainiq.opspilot", "langchain", "langgraph", "langsmith", "mcp")), f"{path}: {line}"


def test_an_existing_database_learns_the_new_usage_feature(world):
    from retainiq.data import db, master_data

    world.q("ALTER TABLE llm_usage DROP CONSTRAINT llm_usage_feature_check")
    world.q("ALTER TABLE llm_usage ADD CONSTRAINT llm_usage_feature_check CHECK (feature IN ('agent', 'draft', 'import_convert', 'intent_classifier', 'whatsapp_agent'))")
    world.q("DELETE FROM rq_meta WHERE key = 'schema_fingerprint'")
    c = db.connect(world.db)
    try:
        master_data.apply_schema(c)
    finally:
        c.close()
    test_model_usage_can_be_recorded(world)


def test_the_command_signs_in_diagnoses_and_applies_what_was_approved(world, monkeypatch, capsys):
    from retainiq.opspilot import __main__ as cli
    from retainiq.tests.test_auth_api import PW

    live = "SELECT COUNT(*) FROM user_sessions WHERE revoked_at IS NULL"
    stale(world)
    before = world.q(live)
    monkeypatch.setattr("sys.argv", ["opspilot", "smilecraft", "--email", "admin@smile.test", "--db", world.db, "--no-model"])
    monkeypatch.setattr("builtins.input", lambda _: "1")
    monkeypatch.setattr(cli, "clinic_today", world.svc.today)
    monkeypatch.setattr(cli.SecretBox, "from_env", staticmethod(lambda: SecretBox([KEY])))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "wrong password entirely")
    assert cli.main() == 1 and enrolled(world) == 0
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: PW)
    assert cli.main() == 0 and enrolled(world) == 1
    out = capsys.readouterr().out
    assert "WAITING_ON_STAFF" in out and "ACCOUNT_INACTIVE" not in out
    assert world.q(live) == before                                                  # the command signed itself out
