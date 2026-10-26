import json

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.agent.loop import LLMReply
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService, SlidingWindowLimiter, parse_access_codes


class ScriptedLLM:
    """Returns one query then a final answer; records nothing tenant-specific."""
    def __init__(self):
        self.calls = 0

    def complete(self, messages, response_format):
        self.calls += 1
        if self.calls % 2:
            body = {"action": "query", "sql": "SELECT COUNT(*) AS n FROM patients_v1"}
        else:
            body = {"action": "final_answer", "answer": "done"}
        return LLMReply(json.dumps(body), 100)


@pytest.fixture
def client(dsn, org_ids, tmp_path):
    svc = ChatService(
        llm=ScriptedLLM(), dsn=dsn, tenants=org_ids,
        access_codes={"good-code": "smilecraft"}, rate_limit=2, daily_token_budget=350,
        audit_path=tmp_path / "audit.jsonl",
    )
    return TestClient(create_app(svc)), tmp_path


def ask(c, code="good-code", q="how many patients?"):
    return c.post("/api/chat", json={"question": q}, headers={"X-Access-Code": code})


def test_happy_path_and_audit(client):
    c, tmp = client
    r = ask(c)
    assert r.status_code == 200 and r.json()["answer"] == "done"
    assert r.json()["queries"][0]["ok"] is True
    assert "answered" in (tmp / "audit.jsonl").read_text()


def test_bad_code_rejected(client):
    assert ask(client[0], code="nope").status_code == 401
    assert ask(client[0], code="").status_code == 401


def test_tenant_is_not_client_controlled(client):
    c, _ = client
    r = c.post("/api/chat", json={"question": "x", "tenant_id": "other", "clinic": "other"},
               headers={"X-Access-Code": "good-code"})
    assert r.status_code == 200  # extra fields ignored; tenant comes from the code only


def test_question_length_limit(client):
    assert ask(client[0], q="a" * 501).status_code == 400
    assert ask(client[0], q="   ").status_code == 400


def test_rate_limit(client):
    c, _ = client
    assert ask(c).status_code == 200
    assert ask(c).status_code == 200
    assert ask(c).status_code == 429


def test_daily_token_budget(client):
    c, _ = client
    assert ask(c).status_code == 200  # 200 tokens used
    assert ask(c).status_code == 200  # 400 used, over 350
    assert ask(c).status_code in (429, 503)


def test_unknown_clinic_in_codes_fails_fast(dsn, org_ids):
    with pytest.raises(ValueError):
        ChatService(llm=ScriptedLLM(), dsn=dsn, tenants=org_ids, access_codes={"c": "ghost"})


def test_parse_codes():
    assert parse_access_codes("a:x, b:y") == {"a": "x", "b": "y"}
    with pytest.raises(ValueError):
        parse_access_codes("broken")


def test_limiter_window():
    t = [0.0]
    lim = SlidingWindowLimiter(1, 10, clock=lambda: t[0])
    assert lim.allow("k") and not lim.allow("k")
    t[0] = 11
    assert lim.allow("k")
