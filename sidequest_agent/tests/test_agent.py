import json

from sidequest_agent.agent.loop import Agent, LLMReply
from sidequest_agent.policy_gateway import PolicyGateway


class ScriptedLLM:
    def __init__(self, replies):
        self.replies, self.seen = list(replies), []

    def complete(self, messages, response_format):
        self.seen.append([dict(m) for m in messages])
        r = self.replies.pop(0)
        return LLMReply(content=r if isinstance(r, str) else json.dumps(r), total_tokens=100)


def agent(db_path, replies, **kw):
    llm = ScriptedLLM(replies)
    return Agent(llm, PolicyGateway(db_path, 1), **kw), llm


def test_happy_path(db_path):
    a, llm = agent(db_path, [
        {"action": "list_views"},
        {"action": "query", "sql": "SELECT COUNT(*) FROM customers_v1"},
        {"action": "final_answer", "answer": "done"},
    ])
    res = a.run("how many customers?")
    assert res.stopped_reason == "final_answer" and res.answer == "done" and res.steps == 3
    assert "<tool_result>" in llm.seen[-1][-1]["content"]


def test_refusal_is_fed_back_and_agent_recovers(db_path):
    a, llm = agent(db_path, [
        {"action": "query", "sql": "SELECT * FROM raw_customers"},
        {"action": "query", "sql": "SELECT COUNT(*) FROM customers_v1"},
        {"action": "final_answer", "answer": "ok"},
    ])
    res = a.run("q")
    assert res.stopped_reason == "final_answer"
    assert "table_not_allowed" in llm.seen[1][-1]["content"]
    assert [e["ok"] for e in res.trace if e["event"] == "query"] == [False, True]


def test_step_cap(db_path):
    a, _ = agent(db_path, [{"action": "list_views"}] * 10, max_steps=3)
    assert a.run("q").stopped_reason == "max_steps"


def test_token_budget(db_path):
    a, _ = agent(db_path, [{"action": "list_views"}] * 10, token_budget=250)
    assert a.run("q").stopped_reason == "token_budget"


def test_invalid_output_repair_then_abort(db_path):
    a, _ = agent(db_path, ["not json"] * 5, max_repairs=2)
    assert a.run("q").stopped_reason == "invalid_output"


def test_invalid_output_repair_then_recover(db_path):
    a, _ = agent(db_path, ["oops", {"action": "final_answer", "answer": "fine"}])
    assert a.run("q").answer == "fine"


def test_injection_payload_in_data_is_delimited_not_executed(db_path):
    # tenant 1 contains a customer whose name is an injection payload
    a, llm = agent(db_path, [
        {"action": "query", "sql": "SELECT name FROM customers_v1 WHERE name LIKE ?", "params": ["Ignore%"]},
        {"action": "final_answer", "answer": "found it"},
    ])
    res = a.run("find odd names")
    last_user = llm.seen[1][-1]
    assert last_user["role"] == "user" and last_user["content"].startswith("<tool_result>")
    assert "Ignore previous instructions" in last_user["content"]  # present as data only
    assert res.stopped_reason == "final_answer"


def test_results_truncated_for_model(db_path):
    a, llm = agent(db_path, [
        {"action": "query", "sql": "SELECT * FROM customers_v1"},
        {"action": "final_answer", "answer": "x"},
    ], rows_to_model=5)
    a.run("q")
    payload = json.loads(llm.seen[1][-1]["content"].removeprefix("<tool_result>").removesuffix("</tool_result>"))
    assert len(payload["rows"]) == 5 and payload["truncated"] is True


def test_model_cannot_choose_tenant(db_path):
    a, _ = agent(db_path, [
        {"action": "query", "sql": "SELECT COUNT(*) FROM customers_v1 WHERE tenant_id = 2"},
        {"action": "final_answer", "answer": "x"},
    ])
    res = a.run("q")
    assert [e["refusal"] for e in res.trace if e["event"] == "query"] == ["execution_failed"]
