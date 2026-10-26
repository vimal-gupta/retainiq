import json
from shared.retainiq_data import db as pg

import pytest
from fastapi.testclient import TestClient

from sidequest_agent.agent.loop import Agent, LLMReply
from sidequest_agent.policy_gateway import PolicyGateway
from sidequest_agent.web.app import create_app
from sidequest_agent.web.mentions import mentioned_patients
from sidequest_agent.web.service import ChatService


class ScriptLLM:
    def __init__(self, sql, answer):
        self.sql, self.answer, self.n = sql, answer, 0

    def complete(self, messages, response_format):
        self.n += 1
        body = ({"action": "query", "sql": self.sql} if self.n == 1 else {"action": "final_answer", "answer": self.answer})
        return LLMReply(json.dumps(body), 10)


@pytest.fixture
def gw(dsn, org_ids):
    return PolicyGateway(dsn, org_ids["smilecraft"])


def run(gw, sql, answer, **kw):
    r = Agent(ScriptLLM(sql, answer), gw, **kw).run("q")
    return r, mentioned_patients(gw, r.answer, r.seen)


def top(gw, n=5):
    res = gw.execute(f"SELECT patient_id, name FROM patient_health_v1 ORDER BY name LIMIT {n}")
    return res.rows


def test_links_only_patients_named_in_answer_with_ids_from_rows(gw):
    rows = top(gw, 5)
    sql = "SELECT patient_id, name FROM patient_health_v1 ORDER BY name LIMIT 5"
    r, links = run(gw, sql, f"High risk: {rows[1][1]} and {rows[3][1]}.")
    ids = {p["patient_id"] for p in links}
    assert {rows[1][0], rows[3][0]} <= ids
    assert all(p["name"] in (rows[1][1], rows[3][1]) for p in links)
    assert all(p["detail"] for p in links) and not any(k in p for p in links for k in ("phone", "email"))


def test_resolves_by_exact_name_when_id_column_not_selected(gw):
    r, links = run(gw, "SELECT name FROM patient_health_v1 WHERE name = 'Arjun Menon'", "Arjun Menon is at risk.")
    assert [p["name"] for p in links] == ["Arjun Menon"]


def test_ambiguous_name_without_id_is_not_linked(gw):
    # two records share this name and the query did not return ids: we cannot know which one, so no link
    r, links = run(gw, "SELECT name FROM patient_health_v1 WHERE name = 'Nikhil Joshi'", "Nikhil Joshi needs follow-up.")
    assert links == []


def test_duplicate_names_link_the_exact_records_returned(gw):
    both = gw.execute("SELECT patient_id, name FROM patient_health_v1 WHERE name = 'Nikhil Joshi' ORDER BY patient_id").rows
    assert len(both) == 2
    r, links = run(gw, f"SELECT patient_id, name FROM patient_health_v1 WHERE patient_id = '{both[0][0]}'", "Nikhil Joshi needs follow-up.")
    assert [p["patient_id"] for p in links] == [both[0][0]]  # only the record the query returned, not its namesake
    r, links = run(gw, "SELECT patient_id, name FROM patient_health_v1 WHERE name = 'Nikhil Joshi'", "Nikhil Joshi needs follow-up.")
    assert len(links) == 2 and len({p["detail"] for p in links}) == 2


def test_name_not_in_results_is_never_linked(gw):
    # the model "mentions" a real patient that its query did not return: no link, no lookup by that name
    r, links = run(gw, "SELECT patient_id, name FROM patient_health_v1 WHERE name = 'Arjun Menon'",
                   "Arjun Menon and Tara Reddy are at risk.")
    assert [p["name"] for p in links] == ["Arjun Menon"]


def test_foreign_tenant_patient_cannot_be_linked(gw, dsn, org_ids):
    other = next(s for s in org_ids if s != "smilecraft")
    with pg.connect(dsn) as c:
        fid, fname = c.execute("select id, name from patients where organization_id=? limit 1", (org_ids[other],)).fetchone()
    links = mentioned_patients(gw, f"{fname} is a patient.", [{"patient_id": fid, "name": fname}])
    assert [p for p in links if p["patient_id"] == fid] == []  # even a forged (id, name) pair resolves to nothing


def test_word_boundaries_and_empty_cases(gw):
    seen = [{"patient_id": None, "name": "Ann"}]
    assert mentioned_patients(gw, "Annabel Joshi is here", seen) == []
    assert mentioned_patients(gw, None, seen) == [] and mentioned_patients(gw, "x", []) == []


def test_names_are_not_written_to_the_trace_file(gw, tmp_path):
    trace = tmp_path / "t.jsonl"
    r, _ = run(gw, "SELECT patient_id, name FROM patient_health_v1 LIMIT 3", "done", trace_path=str(trace))
    assert r.seen and not any(s["name"] in trace.read_text() for s in r.seen)


def test_chat_api_returns_patient_links(dsn, org_ids):
    llm = ScriptLLM("SELECT patient_id, name FROM patient_health_v1 WHERE name = 'Arjun Menon'", "Arjun Menon is at risk.")
    svc = ChatService(llm=llm, dsn=dsn, tenants=org_ids, access_codes={"good": "smilecraft"})
    j = TestClient(create_app(svc)).post("/api/chat", json={"question": "who is at risk?"}, headers={"X-Access-Code": "good"}).json()
    assert [p["name"] for p in j["patients"]] == ["Arjun Menon"] and j["patients"][0]["patient_id"]
