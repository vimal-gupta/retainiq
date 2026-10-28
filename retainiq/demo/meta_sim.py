"""A stand-in for Meta's WhatsApp Cloud API, for demos and local testing (no Meta account, no internet).

It plays both roles Meta plays:
  * the Graph API the app calls: POST /<version>/<phone_number_id>/messages (text and template) and GET /<version>/<phone_number_id>
  * the webhook sender: it posts signed inbound messages and delivery statuses (sent -> delivered -> read) to the app

and it serves a small "patient phone" page at / where you type as a patient and watch the clinic's messages arrive with ticks.
It enforces the rules that matter for the demo: free text only inside 24 hours of the patient's last message (Meta error 131047),
templates always allowed, a token starting with "expired" is refused (190), and a template whose name starts with "fail" is refused (132001).

Run (app on :8000, simulator on :9100):
    export WHATSAPP_APP_SECRET=demo-secret WHATSAPP_VERIFY_TOKEN=demo-verify WHATSAPP_API_BASE=http://127.0.0.1:9100
    uv run python -m retainiq.demo.meta_sim --port 9100 --app http://127.0.0.1:8000 --phone-number-id 109876543210
Then connect the clinic in Settings -> WhatsApp with that phone number id and any token (for example demo-token).
"""
import argparse
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Callable

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

WINDOW_S = 24 * 3600


def _digits(s: str) -> str:
    return "".join(ch for ch in str(s) if ch.isdigit())


class MetaSim:
    """The simulator's brain, with no web framework in it so tests can drive it directly.

    `deliver(body: bytes, signature: str)` hands a webhook to the app; the default posts it over HTTP to `app_url`.
    """

    def __init__(self, app_secret: str, phone_number_id: str = "109876543210", app_url: str = "http://127.0.0.1:8000",
                 deliver: Callable[[bytes, str], None] | None = None, delivered_after: float = 1.5, read_after: float = 3.0, clock: Callable[[], float] = time.time):
        self.app_secret, self.phone_number_id, self.app_url = app_secret, phone_number_id, app_url.rstrip("/")
        self.deliver = deliver or self._post
        self.delivered_after, self.read_after, self.clock = delivered_after, read_after, clock
        self.lock = threading.Lock()
        self.chats: dict[str, dict] = {}          # patient number -> {"name", "messages": [...]}
        self.log: list[str] = []

    # ---- Graph API side -------------------------------------------------------------------------------------------------
    def _chat(self, number: str) -> dict:
        return self.chats.setdefault(number, {"name": None, "messages": [], "last_inbound": 0.0})

    @staticmethod
    def _error(status: int, code: int, message: str):
        return status, {"error": {"message": message, "type": "OAuthException", "code": code, "fbtrace_id": uuid.uuid4().hex[:12]}}

    def check_token(self, authorization: str | None):
        token = (authorization or "").removeprefix("Bearer ").strip()
        if not token or token.startswith("expired"):
            return self._error(401, 190, "Error validating access token: Session has expired.")
        return None

    def send(self, phone_number_id: str, body: dict, authorization: str | None) -> tuple[int, dict]:
        if (bad := self.check_token(authorization)):
            return bad
        if phone_number_id != self.phone_number_id:
            return self._error(400, 100, f"Unsupported post request. Object with ID '{phone_number_id}' does not exist.")
        to, kind = _digits(body.get("to", "")), body.get("type")
        if body.get("messaging_product") != "whatsapp" or len(to) < 10 or kind not in ("text", "template"):
            return self._error(400, 100, "Invalid parameter")
        with self.lock:
            chat = self._chat(to)
            if kind == "text":
                if not str((body.get("text") or {}).get("body", "")).strip():
                    return self._error(400, 100, "Message body is required")
                if self.clock() - chat["last_inbound"] > WINDOW_S:
                    return self._error(400, 131047, "Re-engagement message: more than 24 hours have passed since the customer last replied. Send a template instead.")
                text = body["text"]["body"]
            else:
                tpl = body.get("template") or {}
                if str(tpl.get("name", "")).startswith("fail"):
                    return self._error(400, 132001, f"Template name does not exist in the translation: {tpl.get('name')}")
                params = [p.get("text", "") for c in tpl.get("components") or [] for p in c.get("parameters") or []]
                text = f"[template {tpl.get('name')} ({(tpl.get('language') or {}).get('code', 'en')})] " + " | ".join(params)
            wamid = "wamid.SIM" + uuid.uuid4().hex[:16]
            chat["messages"].append({"id": wamid, "dir": "out", "text": text, "status": "sent", "at": self.clock(), "kind": kind})
        threading.Thread(target=self._progress, args=(wamid, to), daemon=True).start()
        return 200, {"messaging_product": "whatsapp", "contacts": [{"input": to, "wa_id": to}], "messages": [{"id": wamid}]}

    def number_info(self, phone_number_id: str, authorization: str | None) -> tuple[int, dict]:
        if (bad := self.check_token(authorization)):
            return bad
        if phone_number_id != self.phone_number_id:
            return self._error(400, 100, f"Unsupported get request. Object with ID '{phone_number_id}' does not exist.")
        return 200, {"display_phone_number": "+91 98765 43210", "id": phone_number_id}

    # ---- webhook side -------------------------------------------------------------------------------------------------
    def _post(self, body: bytes, signature: str) -> None:
        req = urllib.request.Request(self.app_url + "/api/webhooks/whatsapp", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature})
        try:
            urllib.request.urlopen(req, timeout=8).read()
        except (urllib.error.URLError, OSError) as e:
            self.log.append(f"webhook to the app failed: {e}")

    def _send_webhook(self, value_extra: dict) -> None:
        value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "919876543210", "phone_number_id": self.phone_number_id}, **value_extra}
        body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "SIM-WABA", "changes": [{"field": "messages", "value": value}]}]}).encode()
        self.deliver(body, "sha256=" + hmac.new(self.app_secret.encode(), body, hashlib.sha256).hexdigest())

    def _status(self, wamid: str, number: str, status: str) -> None:
        with self.lock:
            for m in self._chat(number)["messages"]:
                if m["id"] == wamid:
                    m["status"] = status
        self._send_webhook({"statuses": [{"id": wamid, "status": status, "timestamp": str(int(self.clock())), "recipient_id": number}]})

    def _progress(self, wamid: str, number: str) -> None:
        """sent -> delivered -> read, like a phone that is switched on and reads the message."""
        try:
            self._status(wamid, number, "sent")
            time.sleep(self.delivered_after)
            self._status(wamid, number, "delivered")
            time.sleep(max(0.0, self.read_after - self.delivered_after))
            self._status(wamid, number, "read")
        except Exception as e:      # a demo helper must never take the process down
            self.log.append(f"status webhook failed: {e}")

    def inbound(self, number: str, text: str, name: str | None = None, kind: str = "text") -> None:
        """The patient writes to the clinic."""
        number = _digits(number)
        if len(number) < 10 or (kind == "text" and not text.strip()):
            raise ValueError("a phone number and a message are needed")
        wamid = "wamid.SIMIN" + uuid.uuid4().hex[:16]
        with self.lock:
            chat = self._chat(number)
            chat["name"] = (name or chat["name"] or "").strip() or None
            chat["last_inbound"] = self.clock()
            chat["messages"].append({"id": wamid, "dir": "in", "text": text if kind == "text" else f"[{kind}]", "status": "read", "at": self.clock(), "kind": kind})
        msg = {"from": number, "id": wamid, "timestamp": str(int(self.clock())), "type": kind}
        if kind == "text":
            msg["text"] = {"body": text}
        self._send_webhook({"contacts": [{"wa_id": number, "profile": {"name": chat["name"] or "WhatsApp user"}}], "messages": [msg]})

    def state(self) -> dict:
        with self.lock:
            return {"phone_number_id": self.phone_number_id, "log": self.log[-5:], "window_s": WINDOW_S,
                    "chats": [{"number": n, "name": c["name"], "last_inbound": c["last_inbound"], "messages": list(c["messages"])} for n, c in self.chats.items()]}

    def reset(self) -> None:
        with self.lock:
            self.chats.clear()
            self.log.clear()


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>WhatsApp simulator</title>
<style>
:root{--bg:#e9efe9;--card:#fff;--fg:#14211c;--muted:#5d6f66;--me:#d9fdd3;--line:#cfdad2;--accent:#128c4a}
@media (prefers-color-scheme:dark){:root{--bg:#0d1511;--card:#17221c;--fg:#e6efe9;--muted:#8da396;--me:#1f4d36;--line:#2a3a31;--accent:#4ade80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:10px 16px;background:var(--card);border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap}
header b{color:var(--accent)} .tag{font-size:12px;color:var(--muted)}
main{flex:1;display:grid;grid-template-columns:260px 1fr;min-height:0;max-width:960px;width:100%;margin:0 auto}
aside{border-right:1px solid var(--line);padding:10px;overflow:auto;display:flex;flex-direction:column;gap:8px}
.chat{all:unset;display:block;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:var(--card);cursor:pointer}.chat.on{border-color:var(--accent)}
section{display:flex;flex-direction:column;min-height:0;padding:10px;gap:8px}
#log{flex:1;overflow:auto;display:flex;flex-direction:column;gap:6px}
.b{max-width:75%;padding:6px 10px;border-radius:10px;background:var(--card);border:1px solid var(--line);overflow-wrap:anywhere;white-space:pre-wrap}.b.in{align-self:flex-end;background:var(--me);border-color:transparent}
.m{font-size:11px;color:var(--muted)}
form{display:flex;gap:6px}input{padding:9px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);font:inherit;min-width:0}
button{padding:9px 14px;border:0;border-radius:8px;background:var(--accent);color:#fff;font:inherit;cursor:pointer}button.g{background:none;color:var(--accent);border:1px solid var(--line)}
@media(max-width:720px){main{grid-template-columns:1fr}aside{border:0;border-bottom:1px solid var(--line);max-height:30dvh}}
</style></head><body>
<header><b>WhatsApp simulator</b><span class="tag">Stands in for Meta. Business number id: <span id="pnid"></span></span><span style="flex:1"></span><button class="g" id="reset" type="button">Clear all</button></header>
<main><aside><form id="newchat"><input id="newnum" placeholder="Patient number, e.g. 919876511111" aria-label="Patient number"><button type="submit">Open</button></form><div id="chats"></div></aside>
<section><div id="who" class="tag">Choose or open a chat. You are playing the patient.</div><div id="log"></div>
<form id="send"><input id="name" placeholder="Name (shown to the clinic)" style="width:30%" aria-label="Profile name"><input id="text" placeholder="Write as the patient…" style="flex:1" aria-label="Message" autocomplete="off"><button type="submit">Send</button></form>
<div class="tag" id="note"></div></section></main>
<script>
let cur=null,data={chats:[]};const $=i=>document.getElementById(i);
const tick=s=>s==='read'?'✓✓ read':s==='delivered'?'✓✓':s==='sent'?'✓':s||'';
function render(){$('pnid').textContent=data.phone_number_id;const el=$('chats');el.replaceChildren();
 for(const c of data.chats){const b=document.createElement('button');b.type='button';b.className='chat'+(c.number===cur?' on':'');b.textContent=(c.name?c.name+' · ':'')+c.number;b.onclick=()=>{cur=c.number;$('name').value=c.name||'';render()};el.append(b)}
 const c=data.chats.find(x=>x.number===cur);const log=$('log');log.replaceChildren();
 if(c){$('who').textContent='Chatting as '+c.number;const open=Date.now()/1000-c.last_inbound<data.window_s;$('note').textContent=open?'The clinic can reply freely for 24 hours after your message.':'More than 24 hours since your last message: the clinic can only send a template.';
  for(const m of c.messages){const d=document.createElement('div');d.className='b '+m.dir;d.textContent=m.text;const t=document.createElement('div');t.className='m';t.textContent=new Date(m.at*1000).toLocaleTimeString()+(m.dir==='out'?' · '+tick(m.status):'');d.append(t);log.append(d)}log.scrollTop=log.scrollHeight}}
async function pull(){try{data=await(await fetch('/sim/state')).json();render()}catch(e){}}
$('send').onsubmit=async e=>{e.preventDefault();if(!cur||!$('text').value.trim())return;await fetch('/sim/inbound',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({from:cur,name:$('name').value,text:$('text').value})});$('text').value='';pull()};
$('newchat').onsubmit=async e=>{e.preventDefault();const n=$('newnum').value.replace(/\\D/g,'');if(n.length<10)return;cur=n;$('newnum').value='';if(!data.chats.find(c=>c.number===n)){data.chats.push({number:n,name:null,last_inbound:0,messages:[]})}render()};
$('reset').onclick=async()=>{await fetch('/sim/reset',{method:'POST'});cur=null;pull()};
pull();setInterval(pull,1000);
</script></body></html>"""


def create_app(sim: MetaSim) -> FastAPI:
    app = FastAPI(title="WhatsApp simulator", docs_url=None, redoc_url=None)

    @app.get("/", response_class=HTMLResponse)
    def page():
        return PAGE

    @app.get("/sim/state")
    def sim_state():
        return sim.state()

    @app.post("/sim/inbound")
    async def sim_inbound(request: Request):
        b = await request.json()
        try:
            sim.inbound(str(b.get("from", "")), str(b.get("text", "")), b.get("name"), b.get("kind", "text"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/sim/reset")
    def sim_reset():
        sim.reset()
        return {"ok": True}

    @app.post("/{version}/{phone_number_id}/messages")
    async def graph_send(version: str, phone_number_id: str, request: Request, authorization: str | None = Header(default=None)):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "Not JSON")
        status, payload = sim.send(phone_number_id, body, authorization)
        return JSONResponse(payload, status_code=status)

    @app.get("/{version}/{phone_number_id}")
    def graph_get(version: str, phone_number_id: str, authorization: str | None = Header(default=None)):
        status, payload = sim.number_info(phone_number_id, authorization)
        return JSONResponse(payload, status_code=status)

    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="A stand-in for Meta's WhatsApp Cloud API (demo only).")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 inside a container, so Docker can publish the port")
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument("--app", default="http://127.0.0.1:8000", help="where the RetainIQ app is listening")
    ap.add_argument("--phone-number-id", default="109876543210")
    ap.add_argument("--app-secret", default=os.environ.get("WHATSAPP_APP_SECRET", ""))
    ap.add_argument("--delivered-after", type=float, default=1.5)
    ap.add_argument("--read-after", type=float, default=3.0)
    a = ap.parse_args()
    if not a.app_secret:
        raise SystemExit("Set WHATSAPP_APP_SECRET (the same value the app uses) or pass --app-secret.")
    sim = MetaSim(a.app_secret, a.phone_number_id, a.app, delivered_after=a.delivered_after, read_after=a.read_after)
    print(f"WhatsApp simulator on http://{a.host}:{a.port}  (clinic number id {a.phone_number_id}, app at {a.app})", flush=True)
    uvicorn.run(create_app(sim), host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
