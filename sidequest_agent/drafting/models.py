"""Draft contracts.

`Extraction` is what the LLM may emit: flat, every field nullable, no decisions.
`DraftResult` is what the rest of the system sees after deterministic validation.
Nothing here commits anything; a draft is a proposal for a human to confirm.
"""
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

Kind = Literal["appointment", "lead", "followup", "unsupported"]


class Extraction(BaseModel):
    kind: Kind = Field(description="appointment | lead | followup | unsupported")
    person_name: str | None = Field(default=None, description="Patient or lead name exactly as written")
    phone: str | None = None
    email: str | None = None
    day: int | None = Field(default=None, description="Day of month, only if the text states a calendar date")
    month: int | None = Field(default=None, description="Month number 1-12, only if stated")
    year: int | None = Field(default=None, description="Four-digit year, only if stated")
    relative_date: Literal["today", "tomorrow", "day_after_tomorrow", "monday", "tuesday", "wednesday",
                           "thursday", "friday", "saturday", "sunday"] | None = Field(
        default=None, description="Relative day word from the text; do not compute a date")
    in_days: int | None = Field(default=None, description='N for "in N days" / "in N weeks" (weeks*7)')
    time: str | None = Field(default=None, description="HH:MM 24h")
    treatment: str | None = None
    source: str | None = Field(default=None, description="google | instagram | referral | walk_in | website")
    reason: str | None = Field(default=None, description="Why the follow-up is needed")
    notes: str | None = None

    @classmethod
    def groq_schema(cls) -> dict:
        schema = cls.model_json_schema()
        schema["additionalProperties"] = False
        schema["required"] = list(schema["properties"])
        return {"type": "json_schema", "json_schema": {"name": "draft_extraction", "strict": True, "schema": schema}}


@dataclass
class DraftResult:
    status: Literal["ready", "needs_info", "unsupported"]
    kind: str
    draft: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)      # required fields we could not fill
    warnings: list[str] = field(default_factory=list)     # fillable but worth a human look (consent, etc.)
    candidates: list[dict] = field(default_factory=list)  # patient matches when ambiguous
    tokens: int = 0
    request_id: str = ""
    proposal_id: str | None = None  # set by the service once the draft is stored
