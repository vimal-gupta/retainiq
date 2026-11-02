"""Messaging for clinics: connect a number, receive patient messages, let staff reply, and record what the provider tells us.

Rules this module keeps:
  * Webhooks are authenticated by the provider's signature, then deduplicated (webhook_events). The stored event holds ids only, never
    message text or phone numbers.
  * A message is routed to a clinic only by the number it arrived on, and only when exactly one connected account owns that number.
  * Text from patients is data. It is stored and shown as text; nothing here (or anywhere) treats it as an instruction, and nothing
    infers consent from it.
  * Staff replies are sent only inside the provider's 24-hour window and never to a patient who opted out. Message text is never written
    to the audit log.
  * Credentials are encrypted at rest and never leave this module in a response.
  * The assistant (channel_gateway/agent.py) may answer a thread only while the clinic has it switched on and the thread's handler is 'agent'. Its
    replies are fixed templates, capped per thread and per clinic; a staff reply, an opt-out, anything clinical or unclear moves the thread to a person.
"""
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

from retainiq.channel_gateway import agent
from retainiq.channel_gateway.crypto import ConfigError, SecretBox
from retainiq.channel_gateway.provider import ChannelProvider, InboundMessage, ProviderError, StatusUpdate
from retainiq.data import db
from retainiq.drafting.normalize import norm_phone

REPLY_WINDOW = timedelta(hours=24)
MAX_REPLY_CHARS = 1000
PREVIEW_CHARS = 140
THREAD_LIMIT = 100
INBOX_LIMIT = 60
INSIGHT_DAYS = 90
SCAN_LIMIT = 5000                      # inbound messages read when looking for unanswered questions
SUGGESTION_LIMIT = 15
AGENT_REPLIES_PER_THREAD = 6          # in 24 hours; a thread that needs more than this needs a person
AGENT_REPLIES_PER_CLINIC_HOUR = 100
_RANK = {"received": 0, "queued": 0, "sent": 1, "delivered": 2, "read": 3}


class ChannelError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _phone(digits: str) -> str:
    """Stored phones are +91XXXXXXXXXX for Indian numbers; any other number keeps its international digits."""
    return norm_phone(digits) or "+" + "".join(ch for ch in digits if ch.isdigit())


class ChannelService:
    def __init__(self, dsn: str, tenants: dict[str, str], providers: dict[str, ChannelProvider] | None = None, secrets: SecretBox | None = None,
                 now: Callable[[], datetime] | None = None, concierge: agent.Concierge | None = None,
                 llm_allowed: Callable[[], bool] | None = None, llm_used: Callable[[str, int], None] | None = None):
        self.dsn, self.tenants = str(dsn), tenants
        self.concierge = concierge                         # None: the assistant cannot run on this server
        self._llm_allowed, self._llm_used = llm_allowed or (lambda: True), llm_used or (lambda slug, tokens: None)
        self.providers = providers or {}
        self.secrets = secrets
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ---- plumbing -------------------------------------------------------------------------------------------------
    def _connect(self) -> db.Conn:
        return db.connect(self.dsn)

    def _org(self, slug: str) -> str:
        org = self.tenants.get(slug)
        if org is None:
            raise ChannelError(403, "Unknown clinic.")
        return org

    def _provider(self, channel: str) -> ChannelProvider:
        p = self.providers.get(channel)
        if p is None:
            raise ChannelError(503, "This channel is not available on this server.")
        return p

    def _box(self) -> SecretBox:
        if self.secrets is None:
            raise ChannelError(503, "Channel credentials cannot be stored on this server: CHANNEL_SECRET_KEY is not set.")
        return self.secrets

    def _audit(self, c, org: str, user_id: str | None, action: str, entity_type: str, entity_id: str, meta: dict | None = None) -> None:
        c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (str(uuid.uuid4()), org, user_id, action, entity_type, entity_id, json.dumps(meta) if meta else None))

    @staticmethod
    def _user(actor: str | None) -> str | None:
        return actor[5:] if actor and actor.startswith("user:") else None

    # ---- accounts (a clinic's own number) ---------------------------------------------------------------------------
    def accounts(self, slug: str) -> list[dict]:
        org = self._org(slug)
        c = self._connect()
        try:
            return [{"channel": ch, "display_name": name, "display_phone": phone, "phone_number_id": pnid, "status": st, "updated_at": upd}
                    for ch, name, phone, pnid, st, upd in c.execute(
                        "SELECT channel, display_name, phone_number, phone_number_id, status, updated_at FROM channel_accounts WHERE organization_id = ? ORDER BY channel",
                        (org,)).fetchall()]          # credentials are never selected
        finally:
            c.close()

    def connect_whatsapp(self, slug: str, actor: str, *, phone_number_id: str, business_account_id: str, display_phone: str, access_token: str) -> dict:
        org = self._org(slug)
        box = self._box()
        if not (phone_number_id.isdigit() and 5 <= len(phone_number_id) <= 30) or not (business_account_id.isdigit() and 5 <= len(business_account_id) <= 30):
            raise ChannelError(422, "Phone number id and business account id are the numeric ids from your Meta dashboard.")
        if not 20 <= len(access_token.strip()) <= 1000:
            raise ChannelError(422, "That does not look like an access token.")
        c = self._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, "channel-accounts")      # numbers are unique across clinics: check and claim atomically
            if c.execute("SELECT 1 FROM channel_accounts WHERE channel = 'whatsapp' AND phone_number_id = ? AND organization_id <> ? AND status <> 'disabled'",
                         (phone_number_id, org)).fetchone():
                raise ChannelError(409, "That WhatsApp number is already connected to another clinic.")
            cipher = box.encrypt({"access_token": access_token.strip()})
            row = c.execute("SELECT id FROM channel_accounts WHERE organization_id = ? AND channel = 'whatsapp'", (org,)).fetchone()
            if row:
                c.execute("UPDATE channel_accounts SET phone_number_id = ?, business_account_id = ?, provider_account_id = ?, phone_number = ?, display_name = ?, "
                          "encrypted_credentials = ?, status = 'pending', updated_at = rq_now() WHERE id = ?",
                          (phone_number_id, business_account_id, business_account_id, display_phone[:30] or None, display_phone[:30] or None, cipher, row[0]))
                aid = row[0]
            else:
                aid = str(uuid.uuid4())
                c.execute("INSERT INTO channel_accounts (id, organization_id, channel, display_name, phone_number, provider_account_id, business_account_id, "
                          "phone_number_id, encrypted_credentials, status) VALUES (?, ?, 'whatsapp', ?, ?, ?, ?, ?, ?, 'pending')",
                          (aid, org, display_phone[:30] or None, display_phone[:30] or None, business_account_id, business_account_id, phone_number_id, cipher))
            self._audit(c, org, self._user(actor), "channel.connected", "channel_account", aid, {"channel": "whatsapp", "phone_number_id": phone_number_id})
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
        return {"status": "pending"}

    def _credentials(self, c, org: str) -> tuple[str, str, dict] | None:
        row = c.execute("SELECT id, phone_number_id, encrypted_credentials FROM channel_accounts WHERE organization_id = ? AND channel = 'whatsapp' "
                        "AND status IN ('pending', 'active', 'error') AND encrypted_credentials IS NOT NULL", (org,)).fetchone()
        if not row:
            return None
        try:
            return row[0], row[1], self._box().decrypt(row[2])
        except ConfigError:
            raise ChannelError(503, "The stored WhatsApp credentials cannot be read with this server's key.") from None

    def active_account(self, c, org: str) -> tuple[str, dict] | None:
        """(phone_number_id, credentials) of the clinic's verified number, or None. For other services that send on the clinic's behalf."""
        if self.secrets is None:
            return None                      # no key configured: an account row cannot be used, and that is "not connected", not an error
        row = c.execute("SELECT phone_number_id, encrypted_credentials FROM channel_accounts WHERE organization_id = ? AND channel = 'whatsapp' AND status = 'active' "
                        "AND encrypted_credentials IS NOT NULL", (org,)).fetchone()
        if not row:
            return None
        try:
            return row[0], self._box().decrypt(row[1])
        except ConfigError:
            return None

    def conversation_for_patient(self, c, org: str, patient_id: str, wa_digits: str) -> str:
        """The WhatsApp conversation with this patient, created when it does not exist yet. Call inside the clinic's lock."""
        row = c.execute("SELECT id, patient_id FROM conversations WHERE organization_id = ? AND channel = 'whatsapp' AND external_conversation_id = ?", (org, wa_digits)).fetchone()
        if row:
            if row[1] is None:
                c.execute("UPDATE conversations SET patient_id = ? WHERE id = ?", (patient_id, row[0]))
            return row[0]
        cid = str(uuid.uuid4())
        c.execute("INSERT INTO conversations (id, organization_id, patient_id, channel, external_conversation_id, status) VALUES (?, ?, ?, 'whatsapp', ?, 'open')",
                  (cid, org, patient_id, wa_digits))
        return cid

    def verify_account(self, slug: str, actor: str) -> dict:
        """Check the connection with the provider; the account becomes active only when the check passes."""
        org = self._org(slug)
        provider = self._provider("whatsapp")
        c = self._connect()
        try:
            found = self._credentials(c, org)
            if not found:
                raise ChannelError(404, "WhatsApp is not connected for this clinic.")
            aid, pnid, creds = found
            result = provider.probe(creds, pnid)
            c.execute("UPDATE channel_accounts SET status = ?, updated_at = rq_now() WHERE id = ?", ("active" if result.ok else "error", aid))
            c.execute("INSERT INTO gateway_probes (id, provider, latency_ms, ok, error) VALUES (?, 'whatsapp', ?, ?, ?)",
                      (str(uuid.uuid4()), result.latency_ms, int(result.ok), result.error))
            self._audit(c, org, self._user(actor), "channel.verified", "channel_account", aid, {"ok": result.ok})
            return {"ok": result.ok, "latency_ms": result.latency_ms, "error": result.error, "status": "active" if result.ok else "error"}
        finally:
            c.close()

    def disable(self, slug: str, actor: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            row = c.execute("SELECT id FROM channel_accounts WHERE organization_id = ? AND channel = 'whatsapp' AND status <> 'disabled'", (org,)).fetchone()
            if not row:
                raise ChannelError(404, "WhatsApp is not connected for this clinic.")
            c.execute("UPDATE channel_accounts SET status = 'disabled', encrypted_credentials = NULL, updated_at = rq_now() WHERE id = ?", (row[0],))   # the token is wiped
            self._audit(c, org, self._user(actor), "channel.disabled", "channel_account", row[0], {"channel": "whatsapp"})
            return {"status": "disabled"}
        finally:
            c.close()

    def probe_all(self) -> dict:
        """One health check per connected number, recorded for the platform panel. Platform-level: it reads credentials only to call the provider."""
        provider = self._provider("whatsapp")
        if self.secrets is None:
            return {"checked": 0, "ok": 0, "failed": 0}
        c = self._connect()
        try:
            accounts = c.execute("SELECT id, phone_number_id, encrypted_credentials FROM channel_accounts WHERE channel = 'whatsapp' AND status = 'active' "
                                 "AND encrypted_credentials IS NOT NULL").fetchall()
            ok = failed = 0
            for aid, pnid, cipher in accounts:
                try:
                    r = provider.probe(self._box().decrypt(cipher), pnid)
                except ConfigError:
                    continue
                c.execute("INSERT INTO gateway_probes (id, provider, latency_ms, ok, error) VALUES (?, 'whatsapp', ?, ?, ?)",
                          (str(uuid.uuid4()), r.latency_ms, int(r.ok), r.error))
                ok, failed = ok + r.ok, failed + (not r.ok)
            return {"checked": ok + failed, "ok": ok, "failed": failed}
        finally:
            c.close()

    # ---- webhooks ------------------------------------------------------------------------------------------------
    def verify_challenge(self, channel: str, params: dict) -> str | None:
        return self._provider(channel).verification_challenge(params)

    def handle_webhook(self, channel: str, body: bytes, signature: str | None, schedule: Callable[[Callable[[], None]], None] | None = None) -> dict:
        """`schedule` runs the assistant's turns after the response (a model call must not hold the provider's request open); without it they run here."""
        provider = self._provider(channel)
        if not provider.verify_signature(body, signature):
            raise ChannelError(403, "Bad signature.")
        try:
            payload = json.loads(body)
        except ValueError:
            raise ChannelError(400, "Not JSON.") from None
        parsed = provider.parse_webhook(payload)
        counts = {"messages": 0, "statuses": 0, "ignored": 0, "duplicates": 0}
        turns: list[tuple[str, str]] = []
        for m in parsed.inbound:
            counts[self._ingest(channel, f"in:{m.message_id}", m.phone_number_id, "message", lambda c, org, m=m: self._store_inbound(c, org, m), turns)] += 1
        for s in parsed.statuses:
            counts[self._ingest(channel, f"st:{s.message_id}:{s.status}", s.phone_number_id, "status", lambda c, org, s=s: self._store_status(c, org, s))] += 1
        if turns and self.concierge is not None:
            run = lambda: self.run_agent_turns(list(dict.fromkeys(turns)))        # one turn per thread, however many messages arrived
            schedule(run) if schedule else run()
        return counts

    def _owner(self, c, channel: str, phone_number_id: str) -> str | None:
        rows = c.execute("SELECT organization_id FROM channel_accounts WHERE channel = ? AND phone_number_id = ? AND status IN ('pending', 'active', 'error')",
                         (channel, phone_number_id)).fetchall()
        return rows[0][0] if len(rows) == 1 else None            # none, or ambiguous: never guess a clinic

    def _ingest(self, channel: str, event_id: str, phone_number_id: str, kind: str, work, turns: list | None = None) -> str:
        """Record the event once, route it to its clinic, run `work` in one transaction. Returns the counter to bump.
        A message's `work` returns its conversation id, which is added to `turns` once the transaction has committed."""
        c = self._connect()
        try:
            org = self._owner(c, channel, phone_number_id)
            meta = json.dumps({"kind": kind})                    # ids only: no text, no phone numbers
            new = c.execute("INSERT INTO webhook_events (id, organization_id, channel, provider_event_id, event_type, payload_json, processing_status, attempts) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, 1) ON CONFLICT (channel, provider_event_id) DO NOTHING RETURNING id",
                            (str(uuid.uuid4()), org, channel, event_id, kind, meta, "processing" if org else "ignored")).fetchone()
            if not new:
                row = c.execute("SELECT id, processing_status FROM webhook_events WHERE channel = ? AND provider_event_id = ?", (channel, event_id)).fetchone()
                if row[1] in ("processed", "ignored", "processing"):
                    return "duplicates"
                c.execute("UPDATE webhook_events SET processing_status = 'processing', attempts = attempts + 1 WHERE id = ?", (row[0],))
                new = (row[0],)
            if org is None:
                c.execute("UPDATE webhook_events SET last_error = 'unknown number', processed_at = rq_now() WHERE id = ?", (new[0],))
                return "ignored"
            try:
                c.execute("BEGIN")
                db.lock(c, org)
                result = work(c, org)
                c.execute("COMMIT")
            except BaseException as e:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                c.execute("UPDATE webhook_events SET processing_status = 'failed', last_error = ? WHERE id = ?", (type(e).__name__, new[0]))
                raise ChannelError(500, "Could not process the event; the provider will retry.") from e
            c.execute("UPDATE webhook_events SET processing_status = 'processed', processed_at = rq_now() WHERE id = ?", (new[0],))
            if turns is not None and kind == "message" and result:
                turns.append((org, result))
            return "messages" if kind == "message" else "statuses"
        finally:
            c.close()

    def _store_inbound(self, c, org: str, m: InboundMessage) -> str:
        phone = _phone(m.sender)
        patient = c.execute("SELECT id FROM patients WHERE organization_id = ? AND phone = ? ORDER BY created_at LIMIT 1", (org, phone)).fetchone()
        conv = c.execute("SELECT id, patient_id FROM conversations WHERE organization_id = ? AND channel = 'whatsapp' AND external_conversation_id = ?", (org, m.sender)).fetchone()
        if conv is None:
            lead_id = None
            if not patient:
                lead = c.execute("SELECT id FROM leads WHERE organization_id = ? AND phone = ?", (org, phone)).fetchone()
                if lead:
                    lead_id = lead[0]
                else:
                    lead_id = str(uuid.uuid4())      # a new enquiry: never lost, and never treated as a patient or as having consented
                    name = " ".join((m.sender_name or "").split())[:100] or None
                    c.execute("INSERT INTO leads (id, organization_id, phone, name, source, source_ref) VALUES (?, ?, ?, ?, ?, ?)",
                              (lead_id, org, phone, name, "ad" if m.referral_id else "whatsapp", m.referral_id))
            conv_id = str(uuid.uuid4())
            on = c.execute("SELECT enabled FROM clinic_agent_settings WHERE organization_id = ?", (org,)).fetchone()
            c.execute("INSERT INTO conversations (id, organization_id, patient_id, lead_id, channel, external_conversation_id, status, last_message_at, handler) "
                      "VALUES (?, ?, ?, ?, 'whatsapp', ?, 'open', ?, ?)",
                      (conv_id, org, patient[0] if patient else None, lead_id, m.sender, m.sent_at, "agent" if on and on[0] else "human"))
        else:
            conv_id = conv[0]
            if conv[1] is None and patient:      # an enquirer has since become a patient
                c.execute("UPDATE conversations SET patient_id = ? WHERE id = ?", (patient[0], conv_id))
        c.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction, message_type, body_text, provider_message_id, delivery_status, sent_at) "
                  "VALUES (?, ?, ?, 'whatsapp', 'inbound', ?, ?, ?, 'received', ?) ON CONFLICT (organization_id, channel, provider_message_id) DO NOTHING",
                  (str(uuid.uuid4()), org, conv_id, m.kind, m.text, m.message_id, m.sent_at))
        c.execute("UPDATE conversations SET last_message_at = GREATEST(COALESCE(last_message_at, ''), ?), status = 'open', updated_at = rq_now() WHERE id = ?", (m.sent_at, conv_id))
        return conv_id

    def _store_status(self, c, org: str, s: StatusUpdate) -> None:
        row = c.execute("SELECT id, delivery_status FROM messages WHERE organization_id = ? AND channel = 'whatsapp' AND provider_message_id = ? AND direction = 'outbound'",
                        (org, s.message_id)).fetchone()
        if not row:
            return                                    # a status for a message we did not send from here: nothing to update
        cur = row[1]
        if s.status == "failed":
            if cur in ("delivered", "read"):
                return
            c.execute("UPDATE messages SET delivery_status = 'failed', error_code = ?, error_message = ? WHERE id = ?", (s.error_code, s.error_message, row[0]))
            return
        if _RANK.get(s.status, -1) <= _RANK.get(cur, -1):
            return                                    # statuses can arrive out of order; never go backwards
        col = {"sent": "sent_at", "delivered": "delivered_at", "read": "read_at"}[s.status]
        c.execute(f"UPDATE messages SET delivery_status = ?, {col} = COALESCE({col}, ?), error_code = NULL, error_message = NULL WHERE id = ?", (s.status, s.at, row[0]))

    # ---- the inbox -------------------------------------------------------------------------------------------------
    def _window(self, last_inbound_at: str | None) -> tuple[bool, str | None]:
        if not last_inbound_at:
            return False, None
        until = _parse(last_inbound_at) + REPLY_WINDOW
        return self._now() < until, _iso(until)

    def inbox(self, slug: str, status: str = "open") -> list[dict]:
        org = self._org(slug)
        if status not in ("open", "closed"):
            raise ChannelError(422, "status is open or closed.")
        c = self._connect()
        try:
            rows = c.execute(
                "SELECT c.id, c.channel, c.patient_id, c.lead_id, COALESCE(p.name, l.name, l.phone), c.staff_read_at, p.communication_consent_status, "
                "lm.direction, lm.message_type, lm.body_text, COALESCE(lm.sent_at, lm.created_at), "
                "(SELECT MAX(COALESCE(i.sent_at, i.created_at)) FROM messages i WHERE i.organization_id = c.organization_id AND i.conversation_id = c.id AND i.direction = 'inbound'), "
                "cm.name, cm.goal, c.handler, c.handoff_reason, c.handoff_at "
                "FROM conversations c "
                "LEFT JOIN LATERAL (SELECT k.name, k.goal FROM messages o JOIN campaigns k ON k.organization_id = o.organization_id AND k.id = o.campaign_id "
                "                   WHERE o.organization_id = c.organization_id AND o.conversation_id = c.id AND o.direction = 'outbound' "
                "                   ORDER BY COALESCE(o.sent_at, o.created_at) DESC LIMIT 1) cm ON TRUE "
                "LEFT JOIN patients p ON p.organization_id = c.organization_id AND p.id = c.patient_id "
                "LEFT JOIN leads l ON l.organization_id = c.organization_id AND l.id = c.lead_id "
                "JOIN LATERAL (SELECT m.direction, m.message_type, m.body_text, m.sent_at, m.created_at FROM messages m WHERE m.organization_id = c.organization_id AND m.conversation_id = c.id "
                "              ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.created_at DESC LIMIT 1) lm ON TRUE "
                "WHERE c.organization_id = ? AND c.status = ? ORDER BY (lm.direction = 'inbound' OR c.handoff_at IS NOT NULL) DESC, COALESCE(lm.sent_at, lm.created_at) DESC LIMIT ?",
                (org, status, INBOX_LIMIT)).fetchall()
        finally:
            c.close()
        out = []
        for cid, ch, pid, lid, name, read_at, consent, direction, mtype, body, at, last_in, camp_name, camp_goal, handler, handoff, handoff_at in rows:
            window_open, until = self._window(last_in)
            attention = direction == "inbound" or handoff_at is not None      # a thread the assistant gave up still needs a person after its holding message
            out.append({"conversation_id": cid, "channel": ch, "party": {"kind": "patient" if pid else "lead", "id": pid or lid, "name": name or "Unknown"},
                        "last": {"direction": direction, "kind": mtype, "text": (body or "")[:PREVIEW_CHARS] if mtype == "text" else None, "at": at},
                        "needs_reply": attention, "unread": attention and (read_at is None or read_at < at),
                        "handler": handler, "handoff_reason": handoff,
                        "window_open": window_open, "window_until": until, "consent_status": consent,
                        "campaign": {"name": camp_name, "category": {"win_back": "recall", "reactivation": "recall", "follow_up": "post_care", "review_request": "review"}.get(camp_goal, "other")} if camp_name else None})
        return out

    def thread(self, slug: str, conversation_id: str, actor: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            conv = self._conversation(c, org, conversation_id)
            msgs = c.execute("SELECT m.id, m.direction, m.message_type, m.body_text, m.delivery_status, COALESCE(m.sent_at, m.created_at), m.error_message, m.sent_by, il.predicted, il.corrected "
                             "FROM messages m LEFT JOIN intent_labels il ON il.message_id = m.id AND il.organization_id = m.organization_id "
                             "WHERE m.organization_id = ? AND m.conversation_id = ? ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.created_at DESC LIMIT ?",
                             (org, conversation_id, THREAD_LIMIT)).fetchall()
            last_in = c.execute("SELECT MAX(COALESCE(sent_at, created_at)) FROM messages WHERE organization_id = ? AND conversation_id = ? AND direction = 'inbound'",
                                (org, conversation_id)).fetchone()[0]
            self._audit(c, org, self._user(actor), "conversation.viewed", "conversation", conversation_id)
        finally:
            c.close()
        window_open, until = self._window(last_in)
        return {**conv, "window_open": window_open, "window_until": until,
                "messages": [{"message_id": i, "direction": d, "kind": k, "text": t, "status": st, "at": at, "error": err, "by": by,
                              "intent": pred, "intent_reviewed": corr} for i, d, k, t, st, at, err, by, pred, corr in reversed(msgs)]}

    def _conversation(self, c, org: str, conversation_id: str) -> dict:
        row = c.execute("SELECT c.id, c.channel, c.status, c.patient_id, c.lead_id, c.external_conversation_id, COALESCE(p.name, l.name, l.phone), p.communication_consent_status, c.handler, c.handoff_reason "
                        "FROM conversations c LEFT JOIN patients p ON p.organization_id = c.organization_id AND p.id = c.patient_id "
                        "LEFT JOIN leads l ON l.organization_id = c.organization_id AND l.id = c.lead_id WHERE c.organization_id = ? AND c.id = ?", (org, conversation_id)).fetchone()
        if not row:
            raise ChannelError(404, "Conversation not found.")
        return {"conversation_id": row[0], "channel": row[1], "status": row[2], "party": {"kind": "patient" if row[3] else "lead", "id": row[3] or row[4], "name": row[6] or "Unknown"},
                "consent_status": row[7], "handler": row[8], "handoff_reason": row[9], "_to": row[5]}

    def mark_read(self, slug: str, conversation_id: str) -> None:
        org = self._org(slug)
        c = self._connect()
        try:
            self._conversation(c, org, conversation_id)
            c.execute("UPDATE conversations SET staff_read_at = ? WHERE organization_id = ? AND id = ?", (_iso(self._now()), org, conversation_id))
        finally:
            c.close()

    def set_closed(self, slug: str, conversation_id: str, closed: bool, actor: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            self._conversation(c, org, conversation_id)
            c.execute("UPDATE conversations SET status = ?, updated_at = rq_now() WHERE organization_id = ? AND id = ?", ("closed" if closed else "open", org, conversation_id))
            self._audit(c, org, self._user(actor), "conversation.closed" if closed else "conversation.reopened", "conversation", conversation_id)
            return {"status": "closed" if closed else "open"}
        finally:
            c.close()

    def waiting_summary(self, slug: str) -> dict:
        """Conversations whose last message is from the other side: how many, the longest wait, and by channel. Counts and a name, no message text."""
        org = self._org(slug)
        c = self._connect()
        try:
            rows = c.execute(
                "SELECT c.channel, COALESCE(p.name, l.name, l.phone), lm.at FROM conversations c "
                "LEFT JOIN patients p ON p.organization_id = c.organization_id AND p.id = c.patient_id "
                "LEFT JOIN leads l ON l.organization_id = c.organization_id AND l.id = c.lead_id "
                "JOIN LATERAL (SELECT m.direction, COALESCE(m.sent_at, m.created_at) AS at FROM messages m WHERE m.organization_id = c.organization_id AND m.conversation_id = c.id "
                "              ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.created_at DESC LIMIT 1) lm ON TRUE "
                "WHERE c.organization_id = ? AND c.status = 'open' AND (lm.direction = 'inbound' OR c.handoff_at IS NOT NULL) ORDER BY lm.at", (org,)).fetchall()
        finally:
            c.close()
        by: dict[str, int] = {}
        for ch, _n, _a in rows:
            by[ch] = by.get(ch, 0) + 1
        return {"count": len(rows), "by_channel": by, "oldest": {"name": rows[0][1] or "Unknown", "at": rows[0][2]} if rows else None}

    def waiting_count(self, slug: str) -> int:
        org = self._org(slug)
        c = self._connect()
        try:
            return c.execute("SELECT COUNT(*) FROM conversations c WHERE c.organization_id = ? AND c.status = 'open' AND ((SELECT m.direction FROM messages m "
                             "WHERE m.organization_id = c.organization_id AND m.conversation_id = c.id ORDER BY COALESCE(m.sent_at, m.created_at) DESC, m.created_at DESC LIMIT 1) = 'inbound' OR c.handoff_at IS NOT NULL)",
                             (org,)).fetchone()[0]
        finally:
            c.close()

    # ---- replying --------------------------------------------------------------------------------------------------
    def reply(self, slug: str, conversation_id: str, text: str, key: str, actor: str) -> dict:
        """Send one text reply. `key` is the message id the client generated: sending the same key twice sends once."""
        org = self._org(slug)
        text = (text or "").strip()
        if not text:
            raise ChannelError(422, "Write a message first.")
        if len(text) > MAX_REPLY_CHARS:
            raise ChannelError(422, f"Messages are limited to {MAX_REPLY_CHARS} characters.")
        try:
            uuid.UUID(key)
        except (ValueError, AttributeError, TypeError):
            raise ChannelError(422, "Missing message key.") from None
        c = self._connect()
        try:
            return self._deliver(c, org, conversation_id, text, key, sent_by="staff", user_id=self._user(actor))
        finally:
            c.close()

    def _deliver(self, c, org: str, conversation_id: str, text: str, key: str, *, sent_by: str, user_id: str | None, meta: dict | None = None) -> dict | None:
        """The one place a message to a patient is written and handed to the provider. A staff send takes the thread from the assistant first.
        An assistant send is written only if the thread is still the assistant's at that instant (one atomic statement); it returns None if not."""
        provider = self._provider("whatsapp")
        conv = self._conversation(c, org, conversation_id)
        existing = c.execute("SELECT delivery_status, provider_message_id, error_message FROM messages WHERE organization_id = ? AND id = ?", (org, key)).fetchone()
        if existing:
            return {"message_id": key, "status": existing[0], "already_sent": True}
        if conv["channel"] != "whatsapp" or not conv["_to"]:
            raise ChannelError(409, "Replies are only supported on WhatsApp.")
        if conv["consent_status"] == "revoked":
            raise ChannelError(409, "This patient has asked not to be contacted.")
        last_in = c.execute("SELECT MAX(COALESCE(sent_at, created_at)) FROM messages WHERE organization_id = ? AND conversation_id = ? AND direction = 'inbound'",
                            (org, conversation_id)).fetchone()[0]
        if not self._window(last_in)[0]:
            raise ChannelError(409, "WhatsApp only allows a reply within 24 hours of the patient's last message. Contact them from your own WhatsApp.")
        found = self._credentials(c, org)
        if not found or c.execute("SELECT status FROM channel_accounts WHERE id = ?", (found[0],)).fetchone()[0] != "active":
            raise ChannelError(409, "WhatsApp is not connected and verified for this clinic.")
        _, pnid, creds = found
        if sent_by == "staff":
            c.execute("UPDATE conversations SET handler = 'human', handoff_reason = NULL, handoff_at = NULL WHERE organization_id = ? AND id = ?", (org, conversation_id))
            c.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction, message_type, body_text, delivery_status, sent_by) "
                      "VALUES (?, ?, ?, 'whatsapp', 'outbound', 'text', ?, 'queued', 'staff')", (key, org, conversation_id, text))
        else:
            guard = "handler = 'agent'" if meta and meta.get("intent") != "holding" else "handler = 'human' AND handoff_at IS NOT NULL"     # the holding message follows a handoff
            if not c.execute("INSERT INTO messages (id, organization_id, conversation_id, channel, direction, message_type, body_text, delivery_status, sent_by) "
                             "SELECT ?, ?, ?, 'whatsapp', 'outbound', 'text', ?, 'queued', 'agent' "
                             f"WHERE EXISTS (SELECT 1 FROM conversations WHERE organization_id = ? AND id = ? AND {guard}) RETURNING id",
                             (key, org, conversation_id, text, org, conversation_id)).fetchone():
                return None
        try:
            sent = provider.send_text(creds, pnid, conv["_to"], text)
        except ProviderError as e:
            c.execute("UPDATE messages SET delivery_status = 'failed', error_code = ?, error_message = ? WHERE id = ?", (e.code, str(e)[:200], key))
            self._audit(c, org, user_id, "message.failed", "message", key, {"code": e.code, "by": sent_by})
            raise ChannelError(502, "WhatsApp could not send this message. Try again, or contact the patient from your own WhatsApp.", code=e.code) from None
        now = _iso(self._now())
        c.execute("UPDATE messages SET delivery_status = 'sent', provider_message_id = ?, sent_at = ? WHERE id = ?", (sent.provider_message_id, now, key))
        c.execute("UPDATE conversations SET last_message_at = GREATEST(COALESCE(last_message_at, ''), ?), staff_read_at = COALESCE(?, staff_read_at), updated_at = rq_now() WHERE id = ?",
                  (now, now if sent_by == "staff" else None, conversation_id))
        self._audit(c, org, user_id, "message.sent", "message", key, {"channel": "whatsapp", "chars": len(text), "by": sent_by, **(meta or {})})       # the length, never the text
        return {"message_id": key, "status": "sent", "already_sent": False}

    # ---- the assistant -----------------------------------------------------------------------------------------------
    def run_agent_turns(self, turns: list[tuple[str, str]]) -> None:
        """Never raises: it runs after the webhook has answered, and a failure here must not look like a failed delivery."""
        for org, conversation_id in turns:
            try:
                self._agent_turn(org, conversation_id)
            except Exception:
                try:
                    self._hand_off(org, conversation_id, "error", send=False)
                except Exception:
                    pass

    def _slug(self, org: str) -> str | None:
        return next((k for k, v in self.tenants.items() if v == org), None)

    def _agent_turn(self, org: str, conversation_id: str) -> None:
        c = self._connect()
        try:
            conv = self._conversation(c, org, conversation_id)
            if conv["handler"] != "agent":
                return
            on = c.execute("SELECT enabled, hours_text, address_text, maps_url, booking_url FROM clinic_agent_settings WHERE organization_id = ?", (org,)).fetchone()
            last = c.execute("SELECT id, direction, message_type, body_text FROM messages WHERE organization_id = ? AND conversation_id = ? "
                             "ORDER BY COALESCE(sent_at, created_at) DESC, created_at DESC LIMIT 1", (org, conversation_id)).fetchone()
            name = c.execute("SELECT name FROM organizations WHERE id = ?", (org,)).fetchone()[0]
        finally:
            c.close()
        if not (on and on[0]) or not last or last[1] != "inbound":
            return                                       # switched off since, or a person (or an earlier turn) already answered the latest message
        mid, _, kind, text = last
        if conv["consent_status"] == "revoked":
            return self._hand_off(org, conversation_id, "opt_out", send=False)
        if kind != "text" or not (text or "").strip():
            return self._hand_off(org, conversation_id, "unsupported")      # a photo may be clinical; the assistant does not look at media
        if agent.opt_out_wording(text):
            return self._hand_off(org, conversation_id, "opt_out", send=False)
        if agent.asks_for_person(text):
            return self._hand_off(org, conversation_id, "wants_human")
        if self._agent_cap_reached(org, conversation_id):
            return self._hand_off(org, conversation_id, "turn_limit")
        slug = self._slug(org)
        if self.concierge is None or slug is None or not self._llm_allowed():
            return self._hand_off(org, conversation_id, "unavailable")
        faq = self._faq_rows(org)
        decision, tokens = self.concierge.decide(text, [n for _, n in self._treatments(org)])          # outside any lock: this is the slow call
        self._llm_used(slug, tokens)
        if decision is None:
            return self._hand_off(org, conversation_id, "error")
        intent = decision.intent
        self._record_prediction(org, mid, intent)
        if intent in agent.HANDOFF_INTENTS:
            return self._hand_off(org, conversation_id, intent if intent in ("wants_human", "clinical", "complaint") else "unsupported")
        if intent == "treatment_info":
            answer = next((a for n, t, a in faq if n == decision.treatment and t == decision.topic), None)
            reply = agent.render_faq(decision.treatment, decision.topic, answer) if answer else None
        else:
            reply = agent.render(intent, agent.Facts(clinic_name=name, hours=on[1], address=on[2], maps_url=on[3], booking_url=on[4]))
        if reply is None:
            return self._hand_off(org, conversation_id, "unsupported")      # this clinic has not told us that fact
        c = self._connect()
        try:
            self._deliver(c, org, conversation_id, reply, str(uuid.uuid5(uuid.UUID(conversation_id), mid)), sent_by="agent", user_id=None, meta={"intent": intent})
        except ChannelError:
            self._hand_off(org, conversation_id, "error", send=False)
        finally:
            c.close()

    def _treatments(self, org: str) -> list[tuple[int, str]]:
        c = self._connect()
        try:
            return [(i, n) for i, n in c.execute("SELECT id, name FROM clinic_treatments WHERE organization_id = ? AND active = 1 ORDER BY name", (org,)).fetchall()]
        finally:
            c.close()

    def _record_prediction(self, org: str, message_id: str, intent: str) -> None:
        """The model's label for an inbound message (labels only, never text), so staff can confirm or correct it. Never allowed to fail the turn."""
        c = self._connect()
        try:
            c.execute("INSERT INTO intent_labels (message_id, organization_id, predicted) VALUES (?, ?, ?) ON CONFLICT (message_id) DO NOTHING", (message_id, org, intent))
        except Exception:
            pass
        finally:
            c.close()

    def review_intent(self, slug: str, conversation_id: str, message_id: str, intent: str, actor: str) -> dict:
        """A person says what the patient's message really was. Same as predicted = confirmed; anything else = a correction."""
        org = self._org(slug)
        if intent not in agent.INTENTS:
            raise ChannelError(422, "Unknown intent.")
        c = self._connect()
        try:
            self._conversation(c, org, conversation_id)
            row = c.execute("SELECT il.predicted FROM messages m JOIN intent_labels il ON il.message_id = m.id AND il.organization_id = m.organization_id "
                            "WHERE m.organization_id = ? AND m.conversation_id = ? AND m.id = ? AND m.direction = 'inbound'", (org, conversation_id, message_id)).fetchone()
            if not row:
                raise ChannelError(404, "The assistant did not read this message.")
            c.execute("UPDATE intent_labels SET corrected = ? WHERE organization_id = ? AND message_id = ?", (intent, org, message_id))
            self._audit(c, org, self._user(actor), "agent.intent_reviewed", "message", message_id, {"predicted": row[0], "corrected": intent})
            return {"predicted": row[0], "corrected": intent}
        finally:
            c.close()

    def agent_insights(self, slug: str) -> dict:
        """How well the assistant is reading this clinic's messages, and which treatment questions patients ask that have no written answer yet.
        Counts and names only: no message text and no phone numbers."""
        org = self._org(slug)
        since = _iso(self._now() - timedelta(days=INSIGHT_DAYS))
        c = self._connect()
        try:
            p, r, ok = c.execute("SELECT COUNT(*), COUNT(corrected), COUNT(*) FILTER (WHERE corrected = predicted) FROM intent_labels WHERE organization_id = ? AND created_at >= ?",
                                 (org, since)).fetchone()
            rows = c.execute("SELECT m.conversation_id, COALESCE(m.sent_at, m.created_at), m.body_text FROM messages m WHERE m.organization_id = ? AND m.direction = 'inbound' "
                             "AND m.message_type = 'text' AND COALESCE(m.sent_at, m.created_at) >= ? ORDER BY COALESCE(m.sent_at, m.created_at) DESC LIMIT ?",
                             (org, since, SCAN_LIMIT)).fetchall()
            answered = {(i, t) for i, t in c.execute("SELECT clinic_treatment_id, topic FROM treatment_faq WHERE organization_id = ?", (org,)).fetchall()}
        finally:
            c.close()
        treatments = self._treatments(org)
        names = dict(treatments)
        asked: dict[tuple[int, str], dict] = {}
        for conv, at, body in rows:
            topics = agent.topics_in(body or "")
            if not topics:
                continue
            for tid in agent.treatments_in(body or "", treatments):
                for topic in topics:
                    if (tid, topic) in answered:
                        continue
                    e = asked.setdefault((tid, topic), {"convs": set(), "last": at})
                    e["convs"].add(conv)                  # people, not messages: one person asking three times is one vote
        gaps = sorted(({"treatment_id": t, "treatment": names[t], "topic": topic, "asked": len(e["convs"]), "last_asked": e["last"][:10]} for (t, topic), e in asked.items()),
                      key=lambda g: (-g["asked"], g["treatment"], g["topic"]))[:SUGGESTION_LIMIT]
        return {"days": INSIGHT_DAYS, "predictions": p, "reviewed": r, "correct": ok, "accuracy": (ok / r) if r else None, "suggestions": gaps}

    def _faq_rows(self, org: str) -> list[tuple[str, str, str]]:
        """(treatment name, topic, answer) for the clinic's active treatments."""
        c = self._connect()
        try:
            return [(n, t, a) for n, t, a in c.execute(
                "SELECT t.name, f.topic, f.answer_text FROM treatment_faq f JOIN clinic_treatments t ON t.id = f.clinic_treatment_id "
                "WHERE f.organization_id = ? AND t.organization_id = f.organization_id AND t.active = 1 ORDER BY t.name, f.topic", (org,)).fetchall()]
        finally:
            c.close()

    def faq_list(self, slug: str) -> list[dict]:
        org = self._org(slug)
        c = self._connect()
        try:
            return [{"treatment_id": i, "treatment": n, "topic": t, "answer": a} for i, n, t, a in c.execute(
                "SELECT t.id, t.name, f.topic, f.answer_text FROM treatment_faq f JOIN clinic_treatments t ON t.id = f.clinic_treatment_id "
                "WHERE f.organization_id = ? ORDER BY t.name, f.topic", (org,)).fetchall()]
        finally:
            c.close()

    def faq_set(self, slug: str, actor: str, treatment_id: int, topic: str, answer: str) -> dict:
        org = self._org(slug)
        answer = " ".join((answer or "").split())
        if topic not in agent.TOPIC_LABEL:
            raise ChannelError(422, "Unknown topic.")
        if not answer or len(answer) > 400:
            raise ChannelError(422, "The answer must be 1 to 400 characters.")
        c = self._connect()
        try:
            if not c.execute("SELECT 1 FROM clinic_treatments WHERE id = ? AND organization_id = ?", (treatment_id, org)).fetchone():
                raise ChannelError(404, "Treatment not found.")
            c.execute("INSERT INTO treatment_faq (organization_id, clinic_treatment_id, topic, answer_text) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT (clinic_treatment_id, topic) DO UPDATE SET answer_text = EXCLUDED.answer_text, updated_at = rq_now()", (org, treatment_id, topic, answer))
            self._audit(c, org, self._user(actor), "agent.faq_set", "clinic_treatment", str(treatment_id), {"topic": topic})
        finally:
            c.close()
        return {"treatment_id": treatment_id, "topic": topic}

    def faq_delete(self, slug: str, actor: str, treatment_id: int, topic: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            c.execute("DELETE FROM treatment_faq WHERE organization_id = ? AND clinic_treatment_id = ? AND topic = ?", (org, treatment_id, topic))
            self._audit(c, org, self._user(actor), "agent.faq_deleted", "clinic_treatment", str(treatment_id), {"topic": topic})
        finally:
            c.close()
        return {"ok": True}

    def _agent_cap_reached(self, org: str, conversation_id: str) -> bool:
        since = _iso(self._now() - timedelta(hours=24))
        hour = _iso(self._now() - timedelta(hours=1))
        c = self._connect()
        try:
            thread = c.execute("SELECT COUNT(*) FROM messages WHERE organization_id = ? AND conversation_id = ? AND sent_by = 'agent' AND created_at >= ?",
                               (org, conversation_id, since)).fetchone()[0]
            clinic = c.execute("SELECT COUNT(*) FROM messages WHERE organization_id = ? AND sent_by = 'agent' AND created_at >= ?", (org, hour)).fetchone()[0]
        finally:
            c.close()
        return thread >= AGENT_REPLIES_PER_THREAD or clinic >= AGENT_REPLIES_PER_CLINIC_HOUR

    def _hand_off(self, org: str, conversation_id: str, reason: str, send: bool = True) -> None:
        """Give the thread to a person (only if it is still the assistant's), then tell the patient a person has been notified."""
        c = self._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)
            moved = c.execute("UPDATE conversations SET handler = 'human', handoff_reason = ?, handoff_at = ?, updated_at = rq_now() "
                              "WHERE organization_id = ? AND id = ? AND handler = 'agent' RETURNING id", (reason, _iso(self._now()), org, conversation_id)).fetchone()
            if moved:
                self._audit(c, org, None, "agent.handoff", "conversation", conversation_id, {"reason": reason})
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            c.close()
            raise
        try:
            text = agent.holding_text(reason)
            if moved and send and text:
                try:
                    self._deliver(c, org, conversation_id, text, str(uuid.uuid4()), sent_by="agent", user_id=None, meta={"intent": "holding"})
                except ChannelError:
                    pass                 # the thread is already with a person and in their queue; the patient just gets no holding message
        finally:
            c.close()

    # ---- clinic switch and facts, and taking a thread over or handing it back ---------------------------------------------
    def agent_settings(self, slug: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            row = c.execute("SELECT enabled, hours_text, address_text, maps_url, booking_url FROM clinic_agent_settings WHERE organization_id = ?", (org,)).fetchone()
        finally:
            c.close()
        e, h, a, m, b = row or (False, None, None, None, None)
        return {"enabled": bool(e), "hours_text": h, "address_text": a, "maps_url": m, "booking_url": b, "available": self.concierge is not None}

    def set_agent_settings(self, slug: str, actor: str, *, enabled: bool, hours_text: str | None, address_text: str | None, maps_url: str | None, booking_url: str | None) -> dict:
        org = self._org(slug)
        raw = {"hours_text": (hours_text, 200), "address_text": (address_text, 300), "maps_url": (maps_url, 300), "booking_url": (booking_url, 300)}
        clean = {}
        for k, (v, limit) in raw.items():
            clean[k] = " ".join((v or "").split()) or None
            if clean[k] and len(clean[k]) > limit:
                raise ChannelError(422, f"{k} is limited to {limit} characters.")
        for k in ("maps_url", "booking_url"):
            if clean[k] and not (clean[k].startswith("https://") and " " not in clean[k]):
                raise ChannelError(422, "Links must start with https://")
        if enabled and self.concierge is None:
            raise ChannelError(503, "The assistant is not available on this server.")
        c = self._connect()
        try:
            c.execute("INSERT INTO clinic_agent_settings (organization_id, enabled, hours_text, address_text, maps_url, booking_url) VALUES (?, ?, ?, ?, ?, ?) "
                      "ON CONFLICT (organization_id) DO UPDATE SET enabled = EXCLUDED.enabled, hours_text = EXCLUDED.hours_text, address_text = EXCLUDED.address_text, "
                      "maps_url = EXCLUDED.maps_url, booking_url = EXCLUDED.booking_url, updated_at = rq_now()",
                      (org, enabled, clean["hours_text"], clean["address_text"], clean["maps_url"], clean["booking_url"]))
            if not enabled:       # off means off for every thread at once; a turn already running re-reads the setting and stops
                c.execute("UPDATE conversations SET handler = 'human' WHERE organization_id = ? AND handler = 'agent'", (org,))
            self._audit(c, org, self._user(actor), "agent.settings", "clinic", org, {"enabled": enabled})
        finally:
            c.close()
        return self.agent_settings(slug)

    def set_handler(self, slug: str, conversation_id: str, handler: str, actor: str) -> dict:
        """A person takes a thread ('human') or hands it back to the assistant ('agent', only while the clinic has the assistant on)."""
        org = self._org(slug)
        if handler not in ("agent", "human"):
            raise ChannelError(422, "handler is agent or human.")
        c = self._connect()
        try:
            conv = self._conversation(c, org, conversation_id)
            if handler == "agent":
                on = c.execute("SELECT enabled FROM clinic_agent_settings WHERE organization_id = ?", (org,)).fetchone()
                if not (on and on[0]):
                    raise ChannelError(409, "The assistant is switched off for this clinic.")
                if conv["consent_status"] == "revoked":
                    raise ChannelError(409, "This patient has asked not to be contacted.")
            c.execute("UPDATE conversations SET handler = ?, handoff_reason = NULL, handoff_at = NULL, updated_at = rq_now() WHERE organization_id = ? AND id = ?", (handler, org, conversation_id))
            self._audit(c, org, self._user(actor), "conversation.handler", "conversation", conversation_id, {"handler": handler})
            return {"handler": handler}
        finally:
            c.close()
