"""The values a template may be filled with. A fixed list on purpose: a clinic cannot map arbitrary patient fields into a message."""
from datetime import date

VARIABLES = {
    "patient_first_name": "The patient's first name (or 'there' when we have none)",
    "clinic_name": "Your clinic's name",
    "last_visit_date": "Date of the patient's most recent completed visit, like 12 Oct 2026",
    "review_link": "Your Google review link (set it under Outreach → Templates)",
}


def first_name(full: str | None) -> str:
    parts = (full or "").split()
    return parts[0][:40] if parts else "there"


def pretty_date(iso: str | None) -> str | None:
    try:
        return date.fromisoformat((iso or "")[:10]).strftime("%-d %b %Y")
    except ValueError:
        return None


def fill(variables: list[str], values: dict[str, str | None]) -> tuple[list[str], list[str]]:
    """(the parameter list in order, the names that have no value). A template with a missing value is never sent."""
    out, missing = [], []
    for name in variables:
        v = values.get(name)
        if v:
            out.append(v)
        else:
            missing.append(name)
    return out, missing


def render(preview: str | None, params: list[str], template_name: str) -> str:
    """What staff see and what the thread records: the clinic's preview text with {{1}}, {{2}}... filled in."""
    if not preview:
        return f"[Template: {template_name}]"
    text = preview
    for i, v in enumerate(params, 1):
        text = text.replace("{{%d}}" % i, v)
    return text
