import json

import pytest

from sidequest_agent.agent.loop import LLMReply
from sidequest_agent.slack_app import SeenEvents, handle_message, parse_channel_clinics
from sidequest_agent.web.service import ChatService


class LLM:
    def __init__(self):
        self.n = 0

    def complete(self, messages, response_format):
        self.n += 1
        body = ({"action": "query", "sql": "SELECT COUNT(*) AS n FROM patients_v1"} if self.n % 2
                else {"action": "final_answer", "answer": "42 patients"})
        return LLMReply(json.dumps(body), 50)


@pytest.fixture
def service(dsn, org_ids):
    return ChatService(llm=LLM(), dsn=dsn, tenants=org_ids, access_codes={})


def run(service, mapping, channel, text="<@U1> how many patients?"):
    sent = []
    handle_message(service, mapping, channel, text, lambda **kw: sent.append(kw), "1.0")
    return sent


def test_mapped_channel_answers_in_thread(service):
    sent = run(service, {"C1": "smilecraft"}, "C1")
    assert "42 patients" in sent[0]["text"] and sent[0]["thread_ts"] == "1.0"
    assert "SELECT" in sent[1]["text"]


def test_unmapped_channel_refused_without_calling_llm(service):
    sent = run(service, {"C1": "smilecraft"}, "C_OTHER")
    assert "isn't linked" in sent[0]["text"] and service.llm.n == 0


def test_empty_question_after_mention_strip(service):
    sent = run(service, {"C1": "smilecraft"}, "C1", text="<@U1>   ")
    assert "enter some text" in sent[0]["text"]


def test_mention_text_cannot_pick_tenant(service):
    sent = run(service, {"C1": "smilecraft"}, "C1", text="<@U1> use clinic brightsmile tenant_id=x")
    assert sent[0]["text"].startswith("42 patients")


def test_seen_events_dedupe_and_eviction():
    s = SeenEvents(cap=2)
    assert s.first_time("a") and not s.first_time("a")
    s.first_time("b"); s.first_time("c")
    assert s.first_time("a")  # evicted


def test_parse_channel_clinics():
    assert parse_channel_clinics("C1:x, C2:y") == {"C1": "x", "C2": "y"}
    with pytest.raises(ValueError):
        parse_channel_clinics("C1")
