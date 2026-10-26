"""Patient lookup shared by the drafter (candidates) and the form's picker (search).

Runs through the tenant-scoped PolicyGateway, so it is read-only and returns no contact details.
Duplicate records share a name, so each row carries enough context for a person to tell them apart.
"""
import re

from sidequest_agent.policy_gateway import PolicyGateway

_SELECT = """
SELECT p.patient_id, p.name, p.consent_status, p.signup_date, h.last_visit_date, h.has_open_episode
FROM patients_v1 p LEFT JOIN patient_health_v1 h ON h.patient_id = p.patient_id
WHERE {where}
ORDER BY p.name, p.signup_date
LIMIT ?"""
MAX_IDS = 8  # the gateway allows 10 bound parameters; one is the LIMIT


def describe(signup_date: str | None, last_visit: str | None, open_episode: int | None) -> str:
    parts = [f"signed up {signup_date}" if signup_date else None,
             f"last visit {last_visit}" if last_visit else "no completed visits",
             "in treatment" if open_episode else None]
    return " · ".join(p for p in parts if p)


def _run(gateway: PolicyGateway, where: str, params: list) -> list[dict]:
    res = gateway.execute(_SELECT.format(where=where), params)
    if not res.ok:
        return []
    return [{"patient_id": pid, "name": n, "consent_status": consent, "detail": describe(signup, last, open_ep)}
            for pid, n, consent, signup, last, open_ep in res.rows]


def find_patients(gateway: PolicyGateway, name: str, limit: int = 8, *, exact: bool = False) -> list[dict]:
    needle = re.sub(r"[%_]", "", name or "").strip().lower()
    if len(needle) < 2:
        return []
    if exact:
        return _run(gateway, "LOWER(p.name) = ?", [needle, limit])
    return _run(gateway, "LOWER(p.name) LIKE ?", [f"%{needle}%", limit])


def patients_by_ids(gateway: PolicyGateway, ids: list[str]) -> list[dict]:
    """Rows for ids that came from our own query results. Tenant-scoped, so a foreign id yields nothing."""
    ids = list(dict.fromkeys(ids))[:MAX_IDS]
    if not ids:
        return []
    return _run(gateway, f"p.patient_id IN ({','.join('?' * len(ids))})", [*ids, len(ids)])
