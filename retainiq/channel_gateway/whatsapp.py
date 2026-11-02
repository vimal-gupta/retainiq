"""Meta WhatsApp Cloud API: webhook verification and parsing, sending text, and a health probe.

Webhooks are signed by Meta with the app secret (X-Hub-Signature-256: sha256=<hmac of the raw body>); anything unsigned or wrongly signed
is rejected before it is parsed. Sending uses the clinic's own access token (decrypted by the caller, passed in, never stored here).
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from retainiq.channel_gateway.provider import InboundMessage, ParsedWebhook, ProbeResult, ProviderError, SendResult, StatusUpdate

GRAPH = "https://graph.facebook.com"
KINDS = {"text", "image", "document", "audio", "video", "location", "interactive"}
HTTP_TIMEOUT_S = 8


def _iso(ts: str | int | None) -> str:
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WhatsAppCloud:
    channel = "whatsapp"

    def __init__(self, app_secret: str | None = None, verify_token: str | None = None, api_version: str | None = None, base_url: str | None = None):
        self.app_secret = app_secret if app_secret is not None else os.environ.get("WHATSAPP_APP_SECRET", "")
        self.verify_token = verify_token if verify_token is not None else os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
        self.api_version = api_version or os.environ.get("WHATSAPP_API_VERSION", "v21.0")
        self.base_url = (base_url or os.environ.get("WHATSAPP_API_BASE") or GRAPH).rstrip("/")
        # A different base is for the demo simulator (retainiq.demo.meta_sim). Real tokens must never travel over plain http to anywhere else.
        host = urllib.parse.urlparse(self.base_url)
        if host.scheme not in ("http", "https") or (host.scheme != "https" and host.hostname not in ("127.0.0.1", "localhost", "::1")):
            raise ValueError("WHATSAPP_API_BASE must be https, or a loopback address for the demo simulator.")

    # ---- webhook ------------------------------------------------------------------------------------------------
    def verify_signature(self, body: bytes, signature_header: str | None) -> bool:
        if not self.app_secret or not signature_header or not signature_header.startswith("sha256="):
            return False
        want = hmac.new(self.app_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, signature_header[len("sha256="):])

    def verification_challenge(self, params: dict) -> str | None:
        """Meta's subscribe handshake: echo hub.challenge only when the mode and our verify token match."""
        if params.get("hub.mode") == "subscribe" and self.verify_token and hmac.compare_digest(str(params.get("hub.verify_token", "")), self.verify_token):
            return str(params.get("hub.challenge", ""))
        return None

    def parse_webhook(self, payload: dict) -> ParsedWebhook:
        out = ParsedWebhook()
        if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
            return out
        for entry in payload.get("entry") or []:
            for change in (entry or {}).get("changes") or []:
                value = (change or {}).get("value") or {}
                if (change or {}).get("field") != "messages" or not isinstance(value, dict):
                    continue
                number = str((value.get("metadata") or {}).get("phone_number_id") or "")
                if not number:
                    continue
                names = {str(c.get("wa_id")): (c.get("profile") or {}).get("name") for c in value.get("contacts") or [] if isinstance(c, dict)}
                for m in value.get("messages") or []:
                    if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
                        continue
                    kind = m.get("type") if m.get("type") in KINDS else "unknown"
                    body = (m.get("text") or {}).get("body") if kind == "text" else None
                    ref = (m.get("referral") or {}).get("source_id") if isinstance(m.get("referral"), dict) else None
                    out.inbound.append(InboundMessage(number, str(m["from"]), names.get(str(m["from"])), str(m["id"]), _iso(m.get("timestamp")), kind, body,
                                                      str(ref)[:64] if ref else None))
                for st in value.get("statuses") or []:
                    if not isinstance(st, dict) or not st.get("id") or st.get("status") not in ("sent", "delivered", "read", "failed"):
                        continue
                    err = (st.get("errors") or [{}])[0] if st.get("status") == "failed" else {}
                    out.statuses.append(StatusUpdate(number, str(st["id"]), st["status"], _iso(st.get("timestamp")),
                                                     str(err.get("code")) if err.get("code") is not None else None, (err.get("title") or err.get("message") or "")[:200] or None))
        return out

    # ---- calls to Meta ------------------------------------------------------------------------------------------
    def _call(self, method: str, path: str, token: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"{self.base_url}/{self.api_version}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as r:        # nosec: fixed https host
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}").get("error") or {}
            except ValueError:
                err = {}
            raise ProviderError((err.get("message") or f"HTTP {e.code}")[:200], str(err.get("code") or e.code), retryable=e.code >= 500 or e.code == 429) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError("The messaging provider could not be reached.", None, retryable=True) from e

    def send_text(self, credentials: dict, phone_number_id: str, to: str, text: str) -> SendResult:
        j = self._call("POST", f"{phone_number_id}/messages", credentials["access_token"],
                       {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text, "preview_url": False}})
        ids = [m.get("id") for m in j.get("messages") or [] if isinstance(m, dict) and m.get("id")]
        if not ids:
            raise ProviderError("The provider did not accept the message.", None)
        return SendResult(ids[0])

    def send_template(self, credentials: dict, phone_number_id: str, to: str, name: str, language: str, params: list[str]) -> SendResult:
        """Send an approved template by name. Outside the 24-hour window this is the only kind of message WhatsApp allows."""
        template: dict = {"name": name, "language": {"code": language}}
        if params:
            template["components"] = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
        j = self._call("POST", f"{phone_number_id}/messages", credentials["access_token"], {"messaging_product": "whatsapp", "to": to, "type": "template", "template": template})
        ids = [m.get("id") for m in j.get("messages") or [] if isinstance(m, dict) and m.get("id")]
        if not ids:
            raise ProviderError("The provider did not accept the message.", None)
        return SendResult(ids[0])

    def probe(self, credentials: dict, phone_number_id: str) -> ProbeResult:
        t0 = time.monotonic()
        try:
            self._call("GET", f"{phone_number_id}?fields=display_phone_number", credentials["access_token"])
            return ProbeResult(True, int((time.monotonic() - t0) * 1000))
        except ProviderError as e:
            return ProbeResult(False, int((time.monotonic() - t0) * 1000), str(e)[:200])
