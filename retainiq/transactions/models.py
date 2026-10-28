"""Strict commit contracts. Whatever produced the fields (form, LLM draft edited by a human),
these are the only rules that matter: unknown keys are rejected, values are re-validated."""
import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from retainiq.drafting.normalize import norm_phone, norm_time

SOURCES = ("google", "instagram", "referral", "walk_in", "website")


def _uuid(v: str | None) -> str | None:
    if v is None:
        return None
    try:
        return str(uuid.UUID(v))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("must be a patient id")


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _phone(v: str) -> str:
    if (p := norm_phone(v)) is None:
        raise ValueError("must be a 10-digit Indian mobile number")
    return p


def _email(v: str | None) -> str | None:
    if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
        raise ValueError("not a valid email")
    return v or None


class NewPatient(_Fields):
    name: str = Field(min_length=2, max_length=100)
    phone: str
    email: str | None = Field(default=None, max_length=120)
    preferred_channel: Literal["whatsapp", "email", "sms", "phone", "none"] = "whatsapp"
    # Staff attests the patient agreed to be contacted. Default is 'unknown': consent is never assumed.
    consent_granted: bool = False

    _phone = field_validator("phone")(_phone)
    _email = field_validator("email")(_email)


class PatientFields(NewPatient):
    date_of_birth: date | None = None
    notes: str | None = Field(default=None, max_length=500)


class _ForPatient(_Fields):
    """Either an existing patient or a new one registered in the same transaction, never both."""
    patient_id: str | None = None
    new_patient: NewPatient | None = None

    _pid = field_validator("patient_id")(_uuid)

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.patient_id is None) == (self.new_patient is None):
            raise ValueError("choose an existing patient or enter a new patient")
        return self


class _EpisodeChoice(_ForPatient):
    """Which treatment a visit belongs to. The choice is explicit so that a typed treatment is never silently dropped:
      episode_id    -> add to this open treatment of the patient (its treatment is used)
      new_treatment -> start a new treatment named `treatment`
      neither       -> the patient's open treatment if it matches (or none was typed), else the server asks to choose
    """
    treatment_id: int | None = Field(default=None, ge=1)     # the clinic's list entry (what the forms send)
    treatment: str | None = Field(default=None, max_length=80)   # or its name (AI draft, API clients); both must agree
    episode_id: str | None = None
    new_treatment: bool = False

    @field_validator("treatment")
    @classmethod
    def _blank_is_none(cls, v):
        return (v or "").strip() or None

    @field_validator("episode_id")
    @classmethod
    def _episode(cls, v, info: ValidationInfo):
        v = _uuid(v)
        if v is not None and info.data.get("new_patient") is not None:
            raise ValueError("a new patient has no existing treatment")
        return v

    @field_validator("new_treatment")
    @classmethod
    def _new_treatment(cls, v, info: ValidationInfo):
        if v and info.data.get("new_patient") is None and info.data.get("patient_id") is None:
            return v
        if v and info.data.get("treatment_id") is None and len(info.data.get("treatment") or "") < 2:
            raise ValueError("choose the new treatment")
        return v

    @model_validator(mode="after")
    def _one_choice(self):
        if self.episode_id and self.new_treatment:
            raise ValueError("choose an existing treatment or start a new one, not both")
        return self


class AppointmentFields(_EpisodeChoice):
    date: date
    time: str
    notes: str | None = Field(default=None, max_length=500)
    provider_id: str | None = None                                       # who sees the patient (optional: clinics without providers book as before)
    duration_minutes: int | None = Field(default=None, ge=5, le=480)     # omitted = the default slot (30 minutes) once a provider is chosen

    _provider = field_validator("provider_id")(_uuid)     # NOT `_pid`: that name belongs to the parent's patient_id validator and would replace it

    @field_validator("time")
    @classmethod
    def _time(cls, v):
        if (t := norm_time(v)) is None:
            raise ValueError("must be HH:MM")
        return t


class FollowUpFields(_ForPatient):
    due_date: date
    reason: str = Field(min_length=1, max_length=200)
    # Which treatment the follow-up is about. Omitted = the patient's newest open treatment (if any).
    episode_id: str | None = None

    @field_validator("episode_id")
    @classmethod
    def _episode(cls, v, info: ValidationInfo):
        v = _uuid(v)
        if v is not None and info.data.get("new_patient") is not None:
            raise ValueError("a new patient has no existing treatment")
        return v


class LeadFields(_Fields):
    name: str = Field(min_length=1, max_length=100)
    phone: str
    email: str | None = Field(default=None, max_length=120)
    source: Literal["google", "instagram", "referral", "walk_in", "website"] | None = None
    interest: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=500)

    _phone = field_validator("phone")(_phone)
    _email = field_validator("email")(_email)


CONSENT_SOURCES = ("front_desk", "phone_call", "intake_form", "patient_request")


class ConsentFields(_Fields):
    """Staff recording a patient's communication consent (or opt-out) after the fact."""
    patient_id: str
    status: Literal["granted", "revoked"]
    source: Literal["front_desk", "phone_call", "intake_form", "patient_request"]
    # Granting consent on someone's behalf is an attestation, not a default: it must be explicitly confirmed.
    attested: bool = Field(default=False, validate_default=True)
    note: str | None = Field(default=None, max_length=200)

    _pid = field_validator("patient_id")(_uuid)

    @field_validator("attested")
    @classmethod
    def _attest_grants(cls, v, info: ValidationInfo):
        if info.data.get("status") == "granted" and not v:
            raise ValueError("confirm that the patient agreed to be contacted")
        return v


Rupees = Decimal | None


def _rupees_field():
    return Field(default=None, ge=0, le=Decimal("10000000"), max_digits=11, decimal_places=2)


class VisitOutcomeFields(_Fields):
    """Close out a scheduled appointment."""
    visit_id: str
    outcome: Literal["completed", "no_show", "cancelled"]
    revenue: Decimal | None = _rupees_field()
    notes: str | None = Field(default=None, max_length=500)
    # "This was the final visit": also complete the treatment, in the same transaction.
    complete_treatment: bool = False

    _vid = field_validator("visit_id")(_uuid)

    @model_validator(mode="after")
    def _only_when_completed(self):
        if self.revenue is not None and self.outcome != "completed":
            raise ValueError("revenue can only be recorded for a completed visit")
        if self.complete_treatment and self.outcome != "completed":
            raise ValueError("a treatment can only be completed together with a completed visit")
        return self


class VisitFields(_EpisodeChoice):
    """A visit that already happened and was never booked (walk-in) - recorded as completed."""
    date: date
    time: str
    revenue: Decimal | None = _rupees_field()
    notes: str | None = Field(default=None, max_length=500)
    complete_treatment: bool = False   # "this was the final visit"

    @field_validator("time")
    @classmethod
    def _time(cls, v):
        if (t := norm_time(v)) is None:
            raise ValueError("must be HH:MM")
        return t


class FollowUpDoneFields(_Fields):
    """Close a pending follow-up: it was handled, or it is no longer needed."""
    reminder_id: str
    outcome: Literal["completed", "dismissed"]
    note: str | None = Field(default=None, max_length=200)

    _rid = field_validator("reminder_id")(_uuid)


class EpisodeCloseFields(_Fields):
    """End a treatment episode: the treatment finished, or the patient is lost."""
    episode_id: str
    outcome: Literal["completed", "lost"]
    reason: str | None = Field(default=None, max_length=200, validate_default=True)

    _eid = field_validator("episode_id")(_uuid)

    @field_validator("reason")
    @classmethod
    def _lost_needs_a_reason(cls, v, info: ValidationInfo):
        if info.data.get("outcome") == "lost" and len((v or "").strip()) < 3:
            raise ValueError("say why the patient is considered lost")
        return v


STAGES = ("enquiry", "contacted", "booked", "active")


class EpisodeStartFields(_ForPatient):
    """Open a treatment explicitly, at whatever stage it really is (an enquiry is not yet a booking)."""
    treatment_id: int | None = Field(default=None, ge=1)
    treatment: str | None = Field(default=None, max_length=80, validate_default=True)
    stage: Literal["enquiry", "contacted", "booked", "active"] = "enquiry"
    source: Literal["google", "instagram", "referral", "walk_in", "website", "unknown"] = "unknown"
    notes: str | None = Field(default=None, max_length=500)

    @field_validator("treatment")
    @classmethod
    def _strip(cls, v, info: ValidationInfo):
        v = (v or "").strip()
        if not v and info.data.get("treatment_id") is None:
            raise ValueError("choose a treatment")
        if v and len(v) < 2:
            raise ValueError("name the treatment")
        return v or None


class EpisodeStageFields(_Fields):
    """Move an open treatment forward: enquiry -> contacted -> booked -> active. Never backwards; closing is separate."""
    episode_id: str
    stage: Literal["contacted", "booked", "active"]

    _eid = field_validator("episode_id")(_uuid)


class TreatmentNameFields(_Fields):
    """Add a treatment to (or retire one from) the clinic's catalog."""
    name: str = Field(min_length=2, max_length=60)

    @field_validator("name")
    @classmethod
    def _tidy(cls, v):
        v = " ".join(v.split())
        if len(v) < 2:
            raise ValueError("name the treatment")
        return v


class HoursBlock(_Fields):
    weekday: int = Field(ge=0, le=6)          # 0 = Monday
    start: str
    end: str

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, v):
        if (t := norm_time(v)) is None:
            raise ValueError("must be HH:MM")
        return t

    @model_validator(mode="after")
    def _ordered(self):
        if self.start >= self.end:
            raise ValueError("the end must be after the start")
        return self


def _check_blocks(blocks: list[HoursBlock]) -> list[HoursBlock]:
    seen: dict[int, list[HoursBlock]] = {}
    for b in sorted(blocks, key=lambda b: (b.weekday, b.start)):
        prev = seen.setdefault(b.weekday, [])
        if prev and b.start < prev[-1].end:
            raise ValueError("working blocks on the same day must not overlap")
        prev.append(b)
    return blocks


class ProviderAddFields(_Fields):
    display_name: str = Field(min_length=2, max_length=100)
    role: str = Field(default="dentist", min_length=1, max_length=40)
    hours: list[HoursBlock] = Field(default_factory=list, max_length=28)

    @field_validator("display_name", "role")
    @classmethod
    def _tidy(cls, v):
        return " ".join(v.split())

    _blocks = field_validator("hours")(_check_blocks)


class ProviderHoursFields(_Fields):
    """Replace a provider's weekly working blocks."""
    provider_id: str
    hours: list[HoursBlock] = Field(max_length=28)

    _pid = field_validator("provider_id")(_uuid)
    _blocks = field_validator("hours")(_check_blocks)


class ProviderActiveFields(_Fields):
    provider_id: str
    active: bool

    _pid = field_validator("provider_id")(_uuid)


KINDS: dict[str, type[_Fields]] = {"appointment": AppointmentFields, "followup": FollowUpFields,
                                   "lead": LeadFields, "patient": PatientFields, "consent": ConsentFields,
                                   "visit_outcome": VisitOutcomeFields, "visit": VisitFields,
                                   "followup_done": FollowUpDoneFields,
                                   "episode_close": EpisodeCloseFields,
                                   "episode_start": EpisodeStartFields, "episode_stage": EpisodeStageFields,
                                   "treatment_add": TreatmentNameFields, "treatment_retire": TreatmentNameFields,
                                   "provider_add": ProviderAddFields, "provider_hours": ProviderHoursFields,
                                   "provider_active": ProviderActiveFields}
