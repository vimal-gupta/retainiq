"""Test server for the browser-level UI tests: the real app, a real database, and a scripted stand-in for the LLM.

  python serve.py <dsn> <port>
"""
import json
import sys

import uvicorn

from sidequest_agent.agent.loop import LLMReply
from sidequest_agent.transactions.tenants import TenantRegistry
from sidequest_agent.web.app import create_app
from sidequest_agent.web.service import ChatService


class ScriptedLLM:
    """Notes -> records conversion gets one fixed patient; anything else (the analytics agent) answers 'ok'."""

    def complete(self, messages, response_format):
        if response_format.get("json_schema", {}).get("name") == "clinic_records":
            visit = dict(date="2026-09-10", time="", status="completed", amount="1500", notes="")
            treatment = dict(treatment="Root canal", status="active", start_date="2026-09-10", end_date="", source="", notes="", visits=[visit])
            patient = dict(name="Asha Rao", phone="98765 00001", email="", date_of_birth="", preferred_channel="", notes="",
                           created_date="", treatments=[treatment])
            return LLMReply(json.dumps({"patients": [patient]}), 321)
        return LLMReply(json.dumps({"action": "final_answer", "answer": "ok", "sql": None, "params": None}), 5)


if __name__ == "__main__":
    dsn, port = sys.argv[1], int(sys.argv[2])
    service = ChatService(llm=ScriptedLLM(), dsn=dsn, tenants=TenantRegistry(dsn), access_codes={}, allow_demo_codes=False, scrypt_n=1024)
    uvicorn.run(create_app(service), host="127.0.0.1", port=port, log_level="warning")
