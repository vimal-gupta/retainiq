"""Who may do what. One table, so the policy can be read, reviewed and changed in one place.

Roles (organization_members.role): staff < clinician < admin < owner, plus the separate platform administrator, who
manages master data and has NO clinic access. The server is the authority; the UI only hides what a role cannot do.
"""
ROLES = ("staff", "clinician", "admin", "owner")
PLATFORM = "platform_admin"
DEMO = "demo"            # a shared access code (off by default): clinic-wide admin powers, but no user management

# permission -> the lowest role that has it (roles are cumulative)
MIN_ROLE = {
    "dashboard.view": "staff",         # the operational dashboard: today's work, schedule, follow-ups, messages
    "dashboard.business": "admin",     # revenue, retention, lapse by value, feedback scores and the lead funnel
    "patients.view": "staff",
    "treatments.list": "staff",        # the treatment dropdowns
    "entry.create": "staff",           # bookings, leads, registrations, follow-ups, walk-in visits, AI drafts
    "visit.outcome": "staff",
    "followup.manage": "staff",
    "reminders.send": "staff",
    "consent.update": "staff",
    "treatment.manage": "clinician",   # start / stage / complete / close a treatment
    "agent.ask": "clinician",
    "inbox.view": "staff",             # patient messages (WhatsApp) and their threads
    "messages.reply": "staff",         # reply in a thread, close or reopen it
    "channels.manage": "admin",        # connect, verify and disconnect the clinic's WhatsApp number
    "outreach.view": "staff",          # the 'to send' queue and the sequence list
    "outreach.send": "staff",          # send, skip or retry a due step (a person always presses Send)
    "outreach.manage": "admin",        # templates, sequences, the review link
    "opspilot.use": "admin",           # approve an OpsPilot recovery (each action also needs its own permission)
    "providers.list": "staff",         # the provider dropdown on a booking
    "providers.manage": "admin",       # add providers, set their hours, retire them
    "clinic.catalog": "admin",         # the clinic's treatment list
    "users.manage": "admin",
    "import.run": "admin",             # bulk-load patients, treatments and visits from CSV, and undo it
}
PLATFORM_PERMISSIONS = frozenset({"platform.admin"})


def role_permissions(role: str) -> frozenset:
    if role == PLATFORM:
        return PLATFORM_PERMISSIONS
    if role == DEMO:
        return frozenset(p for p in MIN_ROLE if p not in ("users.manage", "import.run", "opspilot.use"))   # demo codes: no accounts, no bulk import, no approvals
    if role not in ROLES:
        return frozenset()
    rank = ROLES.index(role)
    return frozenset(p for p, lowest in MIN_ROLE.items() if rank >= ROLES.index(lowest))


# what each write command needs
KIND_PERMISSION = {
    "appointment": "entry.create", "lead": "entry.create", "patient": "entry.create", "followup": "entry.create", "visit": "entry.create",
    "visit_outcome": "visit.outcome", "followup_done": "followup.manage", "consent": "consent.update",
    "episode_start": "treatment.manage", "episode_stage": "treatment.manage", "episode_close": "treatment.manage",
    "treatment_add": "clinic.catalog", "treatment_retire": "clinic.catalog",
    "provider_add": "providers.manage", "provider_hours": "providers.manage", "provider_active": "providers.manage",
}


def commit_permissions(kind: str, fields: dict) -> set[str] | None:
    """Permissions a commit needs, or None for an unknown kind. 'Final visit' also completes a treatment."""
    base = KIND_PERMISSION.get(kind)
    if base is None:
        return None
    need = {base}
    if kind in ("visit", "visit_outcome") and (fields or {}).get("complete_treatment"):
        need.add("treatment.manage")
    return need


def manageable_roles(actor_role: str) -> set[str]:
    """Roles a user manager may assign to / change in others. An admin cannot touch owners."""
    if actor_role == "owner":
        return set(ROLES)
    if actor_role == "admin":
        return {"staff", "clinician", "admin"}
    return set()
