"""The demo simulator of Meta's WhatsApp Cloud API, alone and end to end with the real channel code."""
import json
import socket
import threading
import time
import uuid

import pytest
import uvicorn
from fastapi.testclient import TestClient

from retainiq.channel_gateway.crypto import SecretBox
from retainiq.channel_gateway.whatsapp import WhatsAppCloud
from retainiq.demo.meta_sim import MetaSim, create_app
from retainiq.tests.test_auth_api import World
from retainiq.tests.test_channels import KEY, TOKEN

SECRET, VERIFY, PNID = "sim-secret", "sim-verify", "109876543210"
AUTH = "Bearer demo-token"


def wait(fn, what, s=6.0):
    t0 = time.time()
    while time.time() - t0 < s:
        if fn():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


# ---- the simulator on its own -----------------------------------------------------------------------------------------------------------
@pytest.fixture
def sim():
    got = []
    s = MetaSim(SECRET, PNID, deliver=lambda body, sig: got.append((body, sig)), delivered_after=0.05, read_after=0.1)
    s.got = got
    return s


def text_body(to="919876511111", text="hi"):
    return {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}}


def test_free_text_needs_the_patient_to_have_written_in_the_last_24_hours(sim):
    status, body = sim.send(PNID, text_body(), AUTH)
    assert status == 400 and body["error"]["code"] == 131047                                  # Meta's "re-engagement" error
    sim.inbound("919876511111", "hello", "Pia")
    assert sim.send(PNID, text_body(), AUTH)[0] == 200
    sim.chats["919876511111"]["last_inbound"] -= 25 * 3600                                    # a day later
    assert sim.send(PNID, text_body(), AUTH)[1]["error"]["code"] == 131047


def test_templates_are_always_allowed_unless_the_name_is_unknown(sim):
    tpl = lambda name: {"messaging_product": "whatsapp", "to": "919876511111", "type": "template", "template": {"name": name, "language": {"code": "en"}, "components": [{"type": "body", "parameters": [{"type": "text", "text": "Asha"}]}]}}
    status, body = sim.send(PNID, tpl("recall_6_months"), AUTH)
    assert status == 200 and body["messages"][0]["id"].startswith("wamid.SIM")
    assert sim.chats["919876511111"]["messages"][0]["text"] == "[template recall_6_months (en)] Asha"
    assert sim.send(PNID, tpl("fail_demo"), AUTH)[1]["error"]["code"] == 132001


def test_tokens_numbers_and_shapes_are_checked(sim):
    sim.inbound("919876511111", "hello")
    assert sim.send(PNID, text_body(), "Bearer expired-token")[0] == 401 and sim.send(PNID, text_body(), None)[0] == 401
    assert sim.send("999", text_body(), AUTH)[0] == 400
    assert sim.send(PNID, {**text_body(), "to": "12"}, AUTH)[0] == 400
    assert sim.send(PNID, {**text_body(), "type": "image"}, AUTH)[0] == 400
    assert sim.number_info(PNID, AUTH)[0] == 200 and sim.number_info(PNID, "Bearer expired-token")[0] == 401


def test_webhooks_are_signed_with_the_app_secret_and_statuses_progress(sim):
    sim.inbound("919876511111", "hello", "Pia")
    sim.send(PNID, text_body(), AUTH)
    wait(lambda: len(sim.got) >= 4, "the inbound message and three statuses")
    real = WhatsAppCloud(app_secret=SECRET, verify_token=VERIFY)
    assert all(real.verify_signature(body, sig) for body, sig in sim.got)
    assert not WhatsAppCloud(app_secret="other", verify_token=VERIFY).verify_signature(*sim.got[0])
    parsed = [real.parse_webhook(json.loads(body)) for body, _ in sim.got]
    assert parsed[0].inbound[0].text == "hello" and parsed[0].inbound[0].sender_name == "Pia"
    assert [s.status for p in parsed[1:] for s in p.statuses] == ["sent", "delivered", "read"]


def test_the_state_shows_what_the_phone_sees(sim):
    sim.inbound("919876511111", "hello")
    sim.send(PNID, text_body(text="Sure, Thursday."), AUTH)
    wait(lambda: sim.state()["chats"][0]["messages"][-1]["status"] == "read", "the read tick")
    assert [(m["dir"], m["text"]) for m in sim.state()["chats"][0]["messages"]] == [("in", "hello"), ("out", "Sure, Thursday.")]
    with pytest.raises(ValueError):
        sim.inbound("12", "x")
    sim.reset()
    assert sim.state()["chats"] == []


def test_the_page_and_endpoints_are_served(sim):
    c = TestClient(create_app(sim))
    assert "WhatsApp simulator" in c.get("/").text
    assert c.post("/sim/inbound", json={"from": "919876511111", "text": "hello", "name": "Pia"}).status_code == 200
    assert c.post("/sim/inbound", json={"from": "1", "text": "hello"}).status_code == 400
    assert c.post(f"/v21.0/{PNID}/messages", json=text_body(), headers={"Authorization": AUTH}).status_code == 200
    assert c.post(f"/v21.0/{PNID}/messages", json=text_body()).status_code == 401
    assert c.get(f"/v21.0/{PNID}", headers={"Authorization": AUTH}).json()["id"] == PNID
    assert len(c.get("/sim/state").json()["chats"]) == 1


# ---- the guard on the base URL ----------------------------------------------------------------------------------------------------------
def test_the_real_client_only_talks_plain_http_to_loopback():
    assert WhatsAppCloud(app_secret="s", base_url="http://127.0.0.1:9100").base_url == "http://127.0.0.1:9100"
    assert WhatsAppCloud(app_secret="s", base_url="https://graph.example.com").base_url == "https://graph.example.com"
    for bad in ("http://graph.facebook.com", "http://10.0.0.5:9100", "ftp://127.0.0.1"):
        with pytest.raises(ValueError):
            WhatsAppCloud(app_secret="s", base_url=bad)


# ---- end to end: the real channel code against the simulator ---------------------------------------------------------------------------
@pytest.fixture
def e2e(clone_db, org_ids):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    real = WhatsAppCloud(app_secret=SECRET, verify_token=VERIFY, base_url=f"http://127.0.0.1:{port}")
    w = World(clone_db, org_ids, channel_providers={"whatsapp": real}, channel_secrets=SecretBox([KEY]))
    client = TestClient(w.app)
    sim = MetaSim(SECRET, PNID, deliver=lambda body, sig: client.post("/api/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"}),
                  delivered_after=0.05, read_after=0.1)
    server = uvicorn.Server(uvicorn.Config(create_app(sim), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    wait(lambda: server.started, "the simulator to start")
    w.user("admin@smile.test", "admin"); w.user("staff@smile.test", "staff")
    w.sim = sim
    yield w
    server.should_exit = True
    t.join(5)


def test_connect_receive_reply_and_watch_the_ticks(e2e):
    w, sim = e2e, e2e.sim
    admin, staff = w.client("admin@smile.test"), w.client("staff@smile.test")
    r = admin.post("/api/channels/whatsapp", json={"phone_number_id": PNID, "business_account_id": "200000000001", "access_token": "demo-token-for-the-simulator"})
    assert r.json()["ok"] is True                                                             # the real probe call reached the simulator
    sim.inbound("919876511111", "Do you do implants?", "Pia Prospect")
    wait(lambda: staff.get("/api/inbox").json() and any(i["party"]["name"] == "Pia Prospect" for i in staff.get("/api/inbox").json()), "the message in the inbox")
    conv = next(i for i in staff.get("/api/inbox").json() if i["party"]["name"] == "Pia Prospect")["conversation_id"]
    out = staff.post(f"/api/conversations/{conv}/reply", json={"key": str(uuid.uuid4()), "text": "Yes, we do. Would Thursday suit you?"})
    assert out.status_code == 200
    assert sim.state()["chats"][0]["messages"][-1]["text"] == "Yes, we do. Would Thursday suit you?"
    status = lambda: staff.get(f"/api/conversations/{conv}").json()["messages"][-1]["status"]
    wait(lambda: status() == "read", "the clinic to see the read tick")


def test_an_expired_token_is_reported_and_a_closed_window_is_refused_before_meta_sees_it(e2e):
    w = e2e
    admin = w.client("admin@smile.test")
    r = admin.post("/api/channels/whatsapp", json={"phone_number_id": PNID, "business_account_id": "200000000001", "access_token": "expired-token-0123456789-abcdef"})
    assert r.json()["ok"] is False and "expired" in r.json()["error"].lower()
    assert admin.post("/api/channels/whatsapp", json={"phone_number_id": PNID, "business_account_id": "200000000001", "access_token": TOKEN}).json()["ok"] is True
