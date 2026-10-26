"""Patient reminders for follow-ups: prepare a message, then record that a person sent it.

No messaging provider is involved (zero cost): `prepare` returns a prefilled one-tap link (WhatsApp / SMS / email /
tel) that the staff member opens in their own app, and `record_sent` writes the audit trail. The LLM is not
involved: the message is a fixed template.

Guards, enforced server-side at both steps (consent can be revoked in between):
  * the reminder belongs to this tenant, is a pending follow-up
  * the patient's communication consent is 'granted' and the preferred channel is not 'none'
  * recording a send is idempotent on the client's key
"""
import json
import re
import uuid
from urllib.parse import quote

from shared.retainiq_data import db
from sidequest_agent.transactions.service import CommandService, DomainError

FOLLOWUP_WINDOW_DAYS = 15
CHANNELS = ("whatsapp", "sms", "email", "phone")
MAX_MESSAGE = 1000

_LOOKUP = """
SELECT r.status, r.reminder_type, r.title, r.body, p.id, p.name, p.phone, p.email, p.preferred_channel,
       p.communication_consent_status, o.name
FROM reminders r
JOIN patients p ON p.organization_id = r.organization_id AND p.id = r.patient_id
JOIN organizations o ON o.id = r.organization_id
WHERE r.organization_id = ? AND r.id = ?"""


def national_number(phone: str | None) -> str | None:
    """Last 10 digits (stored numbers are '+91 …', '0…' or bare 10 digits). India-only, like the rest of the app."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else None


def blocked_reason(consent: str, channel: str, phone: str | None, email: str | None) -> str | None:
    """Why a reminder cannot be sent to this patient, or None. Shared by the dashboard list and the send guard."""
    if consent != "granted":
        return "No messaging consent" if consent == "unknown" else "Consent revoked"
    if channel == "none":
        return "Patient opted out of contact"
    if channel == "email":
        return None if email else "No email on file"
    return None if national_number(phone) else "No valid phone number"


def build_message(clinic: str, patient_name: str, title: str, body: str | None) -> str:
    first = (patient_name or "there").split()[0].title()
    topic = (body or title.removeprefix("Follow up:")).strip().rstrip(".")
    return (f"Hi {first}, this is {clinic} reminding you about your follow-up ({topic}). "
            f"Reply here to book a time that suits you. Reply STOP to opt out.")


def build_link(channel: str, phone: str | None, email: str | None, message: str, clinic: str) -> str:
    num = national_number(phone)
    if channel == "whatsapp":
        return f"https://wa.me/91{num}?text={quote(message)}"
    if channel == "sms":
        return f"sms:+91{num}?&body={quote(message)}"
    if channel == "email":
        return f"mailto:{quote(email or '')}?subject={quote('Follow-up reminder from ' + clinic)}&body={quote(message)}"
    return f"tel:+91{num}"


class ReminderService:
    def __init__(self, commands: CommandService):
        self.cmd = commands

    def _load(self, c, org: str, reminder_id: str):
        row = c.execute(_LOOKUP, (org, reminder_id)).fetchone()
        if row is None:
            raise DomainError(404, "Follow-up not found.")
        status, rtype, title, body, pid, pname, phone, email, channel, consent, clinic = row
        if rtype != "follow_up" or status != "pending":
            raise DomainError(409, "This follow-up is no longer pending.")
        if (why := blocked_reason(consent, channel, phone, email)):
            raise DomainError(409, f"Cannot send a reminder: {why.lower()}.")
        return dict(title=title, body=body, patient_id=pid, name=pname, phone=phone, email=email, channel=channel,
                    clinic=clinic)

    def prepare(self, slug: str, reminder_id: str, actor: str) -> dict:
        org = self.cmd.tenants[slug]
        c = self.cmd._connect()
        try:
            r = self._load(c, org, reminder_id)
            message = build_message(r["clinic"], r["name"], r["title"], r["body"])
            # Contact details leave the server here, so leave a trail (like patient.viewed).
            self.cmd._audit(c, org, "reminder.prepared", "reminder", reminder_id, {"actor": actor, "channel": r["channel"]})
        finally:
            c.close()
        url = build_link(r["channel"], r["phone"], r["email"], message, r["clinic"])
        return {"reminder_id": reminder_id, "patient_id": r["patient_id"], "patient_name": r["name"],
                "channel": r["channel"], "message": None if r["channel"] == "phone" else message, "url": url,
                # everything before the message: the UI re-appends the (possibly edited) text, so staff can adjust it
                "url_prefix": url if r["channel"] == "phone" else url[: -len(quote(message))]}

    def record_sent(self, slug: str, reminder_id: str, key: str, channel: str, message: str | None, actor: str) -> dict:
        org = self.cmd.tenants[slug]
        try:
            key = str(uuid.UUID(key))
        except (ValueError, AttributeError, TypeError):
            raise DomainError(422, "key must be a UUID")
        if channel not in CHANNELS:
            raise DomainError(422, "unknown channel")
        message = (message or "")[:MAX_MESSAGE]
        c = self.cmd._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)
            prior = c.execute("SELECT organization_id FROM agent_reminder_sends WHERE id = ?", (key,)).fetchone()
            if prior:
                if prior[0] != org:
                    raise DomainError(404, "Follow-up not found.")
                c.execute("ROLLBACK")
                return {"recorded": True, "already_recorded": True}
            r = self._load(c, org, reminder_id)  # re-checks consent: it may have been revoked since prepare
            c.execute("INSERT INTO agent_reminder_sends (id, organization_id, reminder_id, patient_id, channel, message, actor, created_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key, org, reminder_id, r["patient_id"], channel, message, actor, self.cmd.clock()))
            self.cmd._audit(c, org, "reminder.sent", "reminder", reminder_id, {"actor": actor, "channel": channel, "send_id": key})
            c.execute("COMMIT")
            return {"recorded": True, "already_recorded": False}
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()
