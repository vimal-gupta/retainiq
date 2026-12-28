"""Requests to join. A request creates nothing but a row of business contact details; a platform admin approves it (which creates
the clinic and its first owner in the same transaction) or rejects it (which deletes it)."""
import re
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from retainiq.data import db
from retainiq.transactions.platform import PlatformService
from retainiq.transactions.service import DomainError

MAX_PENDING = 200           # a flood stops here instead of filling the table
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$")


class SignupIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")
    clinic: str = Field(min_length=2, max_length=120)
    city: str = Field(min_length=2, max_length=80)
    contact: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=254)
    phone: str = Field(default="", max_length=30)
    place_id: str = Field(default="", max_length=300, pattern=r"^[A-Za-z0-9_-]*$")

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if not EMAIL_RE.match(v):
            raise ValueError("not an email address")
        return v.lower()


class SignupService:
    def __init__(self, dsn: str, platform: PlatformService):
        self.dsn, self.platform = str(dsn), platform

    def submit(self, s: SignupIn) -> None:
        """Says nothing back either way: a repeat, or an email we already know, looks the same as a first request."""
        c = db.connect(self.dsn)
        try:
            c.execute("BEGIN")
            db.lock(c, "signups")
            if c.execute("SELECT count(*) FROM signup_requests WHERE status = 'pending'").fetchone()[0] >= MAX_PENDING:
                c.execute("ROLLBACK")
                raise DomainError(503, "We cannot take new requests at the moment. Please try again later.")
            c.execute("INSERT INTO signup_requests (id, clinic_name, city, contact_name, email, phone, place_id) VALUES (?, ?, ?, ?, ?, ?, ?) "
                      "ON CONFLICT DO NOTHING", (str(uuid.uuid4()), s.clinic, s.city, s.contact, s.email, s.phone or None, s.place_id or None))
            c.execute("COMMIT")
        finally:
            c.close()

    def pending(self) -> list[dict]:
        c = db.connect(self.dsn)
        try:
            rows = c.execute("SELECT r.id, r.clinic_name, r.city, r.contact_name, r.email, r.phone, r.place_id, r.created_at, "
                             "EXISTS (SELECT 1 FROM users u WHERE u.email = r.email) FROM signup_requests r WHERE r.status = 'pending' "
                             "ORDER BY r.created_at, r.id").fetchall()
        finally:
            c.close()
        keys = ("id", "clinic_name", "city", "contact_name", "email", "phone", "place_id", "created_at", "account_exists")
        return [{**dict(zip(keys, r)), "account_exists": bool(r[-1])} for r in rows]

    def approve(self, actor: str, request_id: str, slug: str, category: str) -> dict:
        row = next((r for r in self.pending() if r["id"] == request_id), None)
        if row is None:
            raise DomainError(422, "That request is no longer waiting.")

        def claim(c, org: str) -> None:
            if not c.execute("UPDATE signup_requests SET status = 'approved', organization_id = ?, decided_at = rq_now(), decided_by = ? "
                             "WHERE id = ? AND status = 'pending' RETURNING id", (org, actor, request_id)).fetchone():
                raise ValueError("That request is no longer waiting.")      # decided meanwhile: the clinic is rolled back with it
        return self.platform.create_clinic(actor, slug, row["clinic_name"], category, row["email"], row["contact_name"], then=claim)

    def reject(self, actor: str, request_id: str) -> dict:
        def op(c):
            if not c.execute("DELETE FROM signup_requests WHERE id = ? AND status = 'pending' RETURNING id", (request_id,)).fetchone():
                raise ValueError("That request is no longer waiting.")
            return {}
        return self.platform._run(actor, "signup.rejected", request_id, op)
