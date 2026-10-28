"""Test server for the browser-level UI tests: the real app, a real database, and a scripted stand-in for the LLM.

  python retainiq/web/ui/serve.py <dsn> <port>
"""
import json
import sys
import uuid

import uvicorn

from cryptography.fernet import Fernet

from retainiq.agent.loop import LLMReply
from retainiq.channel_gateway.crypto import SecretBox
from retainiq.channel_gateway.provider import ProbeResult, SendResult
from retainiq.channel_gateway.whatsapp import WhatsAppCloud
from retainiq.transactions.tenants import TenantRegistry
from retainiq.web.app import create_app
from retainiq.web.service import ChatService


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


class UiWhatsApp(WhatsAppCloud):
    """Real signature checks and parsing, no calls to Meta."""
    def send_text(self, credentials, phone_number_id, to, text):
        return SendResult("wamid.UI" + uuid.uuid4().hex[:10])

    def send_template(self, credentials, phone_number_id, to, name, language, params):
        return SendResult("wamid.UIT" + uuid.uuid4().hex[:10])

    def probe(self, credentials, phone_number_id):
        return ProbeResult(True, 5)


if __name__ == "__main__":
    dsn, port = sys.argv[1], int(sys.argv[2])
    service = ChatService(llm=ScriptedLLM(), dsn=dsn, tenants=TenantRegistry(dsn), access_codes={}, allow_demo_codes=False, scrypt_n=1024,
                          channel_providers={"whatsapp": UiWhatsApp(app_secret="ui-test-secret", verify_token="ui-verify")},
                          channel_secrets=SecretBox([Fernet.generate_key().decode()]))
    # The suite signs the same accounts in many times within minutes; the real limits (10 per email per 10 minutes) are tested in test_auth_api.
    from retainiq.ratelimit import SlidingWindowLimiter
    service.auth.email_limiter = SlidingWindowLimiter(1000, 600.0)
    service.auth.ip_limiter = SlidingWindowLimiter(1000, 600.0)
    uvicorn.run(create_app(service), host="127.0.0.1", port=port, log_level=__import__("os").environ.get("UI_LOG", "warning"))
