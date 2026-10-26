"""Row-level validation and normalisation. Each function returns (value, error_message | None)."""
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sidequest_agent.drafting.normalize import norm_time
from sidequest_agent.transactions.reminders import national_number

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
CHANNELS = ("whatsapp", "sms", "email", "phone", "none")
EPISODE_STATUSES = ("enquiry", "contacted", "booked", "active", "completed", "lost")
OPEN_STATUSES = ("enquiry", "contacted", "booked", "active")
VISIT_STATUSES = ("completed", "cancelled", "no_show", "scheduled")
SOURCES = ("google", "instagram", "referral", "walk_in", "website", "unknown")
MAX_AMOUNT = Decimal("10000000")


def text(v: str, *, field: str, min_len: int = 0, max_len: int = 100, required: bool = False):
    v = " ".join((v or "").split())
    if not v:
        return None, f"{field} is required." if required else None
    if len(v) < min_len or len(v) > max_len:
        return None, f"{field} must be {min_len}-{max_len} characters."
    return v, None


def note(v: str, max_len: int = 500):
    v = (v or "").strip()
    return (v or None), (f"Notes are longer than {max_len} characters." if len(v) > max_len else None)


def external_id(v: str, field: str = "external_id"):
    v = (v or "").strip()
    if not v:
        return None, f"{field} is required."
    if len(v) > 64:
        return None, f"{field} must be at most 64 characters."
    return v, None


def phone(v: str):
    num = national_number(v)
    return (f"+91{num}", None) if num else (None, "The phone number is not recognised (expected a 10-digit Indian mobile, with or without +91).")


def email(v: str):
    v = (v or "").strip().lower()
    if not v:
        return None, None
    return (v, None) if EMAIL_RE.match(v) and len(v) <= 254 else (None, "That is not a valid email address.")


def parse_date(v: str, *, field: str = "date", required: bool = False):
    """YYYY-MM-DD, or day-first DD/MM/YYYY and DD-MM-YYYY (the Indian convention; documented in the templates)."""
    v = (v or "").strip()
    if not v:
        return None, f"{field} is required." if required else None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(v[:10] if fmt == "%Y-%m-%d" else v, fmt).date(), None
        except ValueError:
            continue
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", v):                      # an ISO timestamp: the date part
        try:
            return date.fromisoformat(v[:10]), None
        except ValueError:
            pass
    return None, f"{field} '{v}' is not a date (use YYYY-MM-DD or DD/MM/YYYY)."


def date_of_birth(v: str, today: date):
    d, err = parse_date(v, field="date_of_birth")
    if err or d is None:
        return d, err
    if not (today - timedelta(days=366 * 120) <= d <= today):
        return None, "date_of_birth is not plausible."
    return d, None


def channel(v: str):
    v = (v or "").strip().lower()
    if not v:
        return "whatsapp", None
    return (v, None) if v in CHANNELS else (None, f"preferred_channel must be one of {', '.join(CHANNELS)}.")


def amount(v: str):
    v = re.sub(r"[₹,\s]|rs\.?|inr", "", (v or "").strip(), flags=re.I)
    if not v:
        return None, None
    try:
        d = Decimal(v)
    except InvalidOperation:
        return None, "amount is not a number."
    if d < 0 or d > MAX_AMOUNT or d != d.quantize(Decimal("0.01")):
        return None, "amount must be between 0 and 1,00,00,000 with at most 2 decimals."
    return int((d * 100).to_integral_value()), None


def visit_time(v: str):
    v = (v or "").strip()
    if not v:
        return "10:00", None
    t = norm_time(v)
    return (t, None) if t else (None, f"time '{v}' is not a time (use HH:MM).")


def consent_source(v: str):
    v = re.sub(r"[^a-z0-9]+", "_", (v or "").strip().lower()).strip("_")
    return (v[:40] or None), None
