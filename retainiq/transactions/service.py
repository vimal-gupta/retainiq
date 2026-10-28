"""Domain commands: the ONLY writer. Separate from the read-only PolicyGateway on purpose.

Trust model
  * tenant is passed by trusted code (resolved from the access code), never read from the payload
  * every referenced row is looked up with organization_id = tenant, so a foreign patient_id is "not found"
  * one write transaction per commit (serialised per clinic by an advisory lock): proposal state, business rows and audit row
    succeed or fail together
  * proposal id is the idempotency key: committing twice returns the first result and writes nothing
"""
import json
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timezone
from typing import Callable

from pydantic import ValidationError

from retainiq.data import db

from retainiq.transactions import catalog
from retainiq.drafting.normalize import clinic_today, clinic_zone, to_local
from retainiq.transactions.models import (KINDS, AppointmentFields, ConsentFields, EpisodeCloseFields, EpisodeStageFields, EpisodeStartFields, FollowUpDoneFields, FollowUpFields, LeadFields, ProviderActiveFields, ProviderAddFields, ProviderHoursFields, TreatmentNameFields,
                                                 NewPatient, PatientFields, VisitFields, VisitOutcomeFields)

DRAFT_TTL_S = 24 * 3600
OPEN_EPISODE = "('enquiry', 'contacted', 'booked', 'active')"
FOLLOWUP_LOCAL_HOUR = 10
DEFAULT_SLOT_MINUTES = 30   # same default the schedule views use (retainiq.data.views.DEFAULT_SLOT_MINUTES)
STAGES_ORDER = ("enquiry", "contacted", "booked", "active")
AUDIT_ACTION = {"consent": "consent.updated", "episode_start": "episode.started", "episode_stage": "episode.stage_changed",
                "treatment_add": "treatment.added", "treatment_retire": "treatment.retired",
                "provider_add": "provider.added", "provider_hours": "provider.hours_changed", "provider_active": "provider.active_changed"}  # default is f"{kind}.created"

def actor_user_id(actor: str | None) -> str | None:
    """'user:<id>' -> the real user's id (audit_logs.user_id, created_by_user_id); labels like 'web:ab12' have none."""
    return actor[5:] if actor and actor.startswith("user:") else None


class DomainError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


@dataclass
class CommitResult:
    proposal_id: str
    kind: str
    entity_type: str
    entity_id: str
    summary: str
    already_committed: bool = False


def _utc(d: date, hhmm: str) -> str:
    h, m = map(int, hhmm.split(":"))
    local = datetime.combine(d, dtime(h, m), tzinfo=clinic_zone())
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CommandService:
    def __init__(self, dsn: str, tenants: dict[str, str], *,
                 today: Callable[[], date] = clinic_today, clock: Callable[[], float] = time.time,
                 master_data: dict | None = None):
        self.dsn, self.tenants, self.today, self.clock = str(dsn), tenants, today, clock
        with self._connect() as c:
            catalog.ensure(c, tenants, master_data)

    def _connect(self) -> db.Conn:
        return db.connect(self.dsn)

    # ---- treatment catalog ----------------------------------------------
    def treatments(self, slug: str) -> dict:
        c = self._connect()
        try:
            return catalog.get(c, self.tenants[slug])
        finally:
            c.close()

    def _resolve_treatment(self, c, org: str, treatment_id: int | None, name: str | None) -> dict | None:
        """The clinic's active list entry for a treatment given as an id (the forms) or a name (AI draft, API clients).
        Both may be given and must then agree. Unknown, retired and other clinics' treatments are all refused."""
        by_id = by_name = None
        if treatment_id is not None:
            by_id = catalog.resolve(c, org, treatment_id=treatment_id)
            if by_id is None:
                raise DomainError(422, "That treatment is not one of this clinic's treatments. Choose one from the list.",
                                  errors={"treatment": "choose a treatment from the list"})
        if (name or "").strip():
            by_name = catalog.resolve(c, org, name=name)
            if by_name is None:
                raise DomainError(422, f"'{name.strip()}' is not one of this clinic's treatments. Choose one from the list.",
                                  errors={"treatment": "choose a treatment from the list"})
        if by_id and by_name and by_id["id"] != by_name["id"]:
            raise DomainError(422, "The treatment name does not match the treatment id.", errors={"treatment": "does not match treatment_id"})
        return by_id or by_name

    def _treatment_add(self, c, org: str, f: TreatmentNameFields, ctx: dict):
        existing = c.execute("SELECT id, name, active FROM clinic_treatments WHERE organization_id = ? AND name = ?", (org, f.name)).fetchone()
        if existing and existing[2]:
            raise DomainError(409, f"'{existing[1]}' is already in this clinic's list.", errors={"name": "already in the list"})
        if existing:
            c.execute("UPDATE clinic_treatments SET active = 1 WHERE id = ?", (existing[0],))
            ctx["audit_extra"] = {"restored": True}
            return "treatment", str(existing[0]), f"'{existing[1]}' is available again."
        new_id = c.execute("INSERT INTO clinic_treatments (organization_id, name, source) VALUES (?, ?, 'custom') RETURNING id",
                           (org, f.name)).fetchone()[0]
        catalog.link_existing(c, org)   # a custom entry that shares a name with a master treatment becomes that treatment
        return "treatment", str(new_id), f"'{f.name}' added to this clinic's treatments."

    def _treatment_retire(self, c, org: str, f: TreatmentNameFields, ctx: dict):
        row = c.execute("SELECT id, name, active FROM clinic_treatments WHERE organization_id = ? AND name = ?", (org, f.name)).fetchone()
        if not row:
            raise DomainError(404, "That treatment is not in this clinic's list.")
        if not row[2]:
            raise DomainError(409, f"'{row[1]}' is already retired.")
        (active,) = c.execute("SELECT COUNT(*) FROM clinic_treatments WHERE organization_id = ? AND active = 1", (org,)).fetchone()
        if active <= 1:
            raise DomainError(409, "A clinic needs at least one active treatment.")
        (open_n,) = c.execute(f"SELECT COUNT(*) FROM treatment_episodes WHERE organization_id = ? AND status IN {OPEN_EPISODE} "
                              "AND clinic_treatment_id = ?", (org, row[0])).fetchone()
        c.execute("UPDATE clinic_treatments SET active = 0 WHERE id = ?", (row[0],))
        ctx["audit_extra"] = {"open_treatments_using_it": open_n}
        # Existing episodes keep the reference; the entry just stops being offered for new bookings.
        return "treatment", str(row[0]), f"'{row[1]}' retired. {open_n} open treatment{'s' if open_n != 1 else ''} keep{'s' if open_n == 1 else ''} it."

    # ---- proposals ------------------------------------------------------
    def create_proposal(self, slug: str, kind: str, draft: dict, actor: str) -> str:
        pid = str(uuid.uuid4())
        with self._connect() as c:
            c.execute("INSERT INTO agent_proposals (id, organization_id, kind, origin, draft_json, actor, created_at) "
                      "VALUES (?, ?, ?, 'llm', ?, ?, ?)",
                      (pid, self.tenants[slug], kind, json.dumps(draft, default=str), actor, self.clock()))
        return pid

    def record_view(self, slug: str, patient_id: str, actor: str) -> None:
        """Contact details were shown to a person: leave a durable trail."""
        with self._connect() as c:
            self._audit(c, self.tenants[slug], "patient.viewed", "patient", patient_id, {"actor": actor})

    # ---- commit ---------------------------------------------------------
    def commit(self, slug: str, proposal_id: str, kind: str, fields: dict, actor: str) -> CommitResult:
        org = self.tenants[slug]
        try:
            proposal_id = str(uuid.UUID(proposal_id))
        except (ValueError, AttributeError, TypeError):
            raise DomainError(422, "proposal_id must be a UUID")
        model = KINDS.get(kind)
        if model is None:
            raise DomainError(422, f"unknown kind '{kind}'")
        try:
            data = model.model_validate(fields)
        except ValidationError as e:
            raise DomainError(422, "Please fix the highlighted fields.",
                              errors={".".join(map(str, x["loc"])): x["msg"].removeprefix("Value error, ") for x in e.errors()})

        c = self._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)             # one writer per clinic: a concurrent commit of the same draft waits, then sees it committed
            row = c.execute("SELECT organization_id, kind, origin, status, result_json, created_at "
                            "FROM agent_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row and row[0] != org:
                raise DomainError(404, "Draft not found.")  # same answer as a missing id: no cross-tenant signal
            if row and row[1] != kind:
                raise DomainError(409, "This draft was created for a different type of entry.")
            if row and row[3] == "committed":
                c.execute("ROLLBACK")
                return CommitResult(**json.loads(row[4]), already_committed=True)
            if row and row[2] == "llm" and self.clock() - row[5] > DRAFT_TTL_S:
                raise DomainError(410, "This draft has expired. Please create it again.")
            if not row:
                c.execute("INSERT INTO agent_proposals (id, organization_id, kind, origin, actor, created_at) "
                          "VALUES (?, ?, ?, 'manual', ?, ?)", (proposal_id, org, kind, actor, self.clock()))

            ctx = {"actor": actor, "proposal_id": proposal_id, "user_id": actor_user_id(actor)}
            entity_type, entity_id, summary = {
                "appointment": self._appointment, "followup": self._followup, "lead": self._lead,
                "patient": self._patient, "consent": self._consent,
                "visit_outcome": self._visit_outcome, "visit": self._visit, "followup_done": self._followup_done,
                "episode_close": self._episode_close,
                "episode_start": self._episode_start, "episode_stage": self._episode_stage,
                "treatment_add": self._treatment_add, "treatment_retire": self._treatment_retire,
                "provider_add": self._provider_add, "provider_hours": self._provider_hours, "provider_active": self._provider_active,
            }[kind](c, org, data, ctx)

            result = CommitResult(proposal_id, kind, entity_type, entity_id, summary)
            now = self.clock()
            c.execute("UPDATE agent_proposals SET status='committed', result_json=?, committed_at=? WHERE id=?",
                      (json.dumps({k: v for k, v in result.__dict__.items() if k != "already_committed"}), now, proposal_id))
            c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (str(uuid.uuid4()), org, ctx["user_id"], ctx.get("audit_action") or AUDIT_ACTION.get(kind, f"{kind}.created"), entity_type, entity_id, json.dumps(
                          {"actor": actor, "proposal_id": proposal_id, "origin": row[2] if row else "manual",
                           "committed_fields": data.model_dump(mode="json"), **ctx.get("audit_extra", {})})))
            c.execute("COMMIT")
            return result
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    # ---- commands (run inside the caller's transaction) -----------------
    def _require_patient(self, c, org: str, patient_id: str) -> str:
        row = c.execute("SELECT name FROM patients WHERE organization_id = ? AND id = ?", (org, patient_id)).fetchone()
        if not row:
            raise DomainError(404, "Patient not found in this clinic.")
        return row[0]

    def _audit(self, c, org: str, action: str, entity_type: str, entity_id: str, meta: dict, user_id: str | None = None) -> None:
        if user_id is None:
            user_id = actor_user_id(meta.get("actor"))
        c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)", (str(uuid.uuid4()), org, user_id, action, entity_type, entity_id, json.dumps(meta)))

    def _create_patient(self, c, org: str, p: NewPatient, ctx: dict, *, dob: date | None = None,
                        notes: str | None = None, audit: bool = True) -> str:
        """Register a patient inside the caller's transaction. Consent defaults to 'unknown'."""
        for pid, name in c.execute(
                "SELECT id, name FROM patients WHERE organization_id = ? AND replace(replace(phone, ' ', ''), '-', '') LIKE ?",
                (org, "%" + p.phone[-10:])).fetchall():
            if (name or "").strip().lower() == p.name.strip().lower():
                raise DomainError(409, f"{name} with this number is already a patient. Search for them instead.",
                                  patient_id=pid)
        if dob and not (self.today().replace(year=self.today().year - 120) <= dob <= self.today()):
            raise DomainError(422, "Date of birth is not plausible.", errors={"date_of_birth": "not a plausible date"})
        pid, now = str(uuid.uuid4()), _now_iso()
        granted = p.consent_granted
        c.execute("INSERT INTO patients (id, organization_id, phone, name, email, date_of_birth, preferred_channel, "
                  "communication_consent_status, communication_consent_at, communication_consent_source, notes) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (pid, org, p.phone, p.name, p.email, dob.isoformat() if dob else None, p.preferred_channel,
                   "granted" if granted else "unknown", now if granted else None, "front_desk" if granted else None, notes))
        if granted:
            c.execute("INSERT INTO consent_events (id, organization_id, patient_id, channel, status, source) "
                      "VALUES (?, ?, ?, 'any', 'granted', 'front_desk')", (str(uuid.uuid4()), org, pid))
        # A lead with this number becomes this patient, so it stops showing up as an open enquiry.
        c.execute("UPDATE leads SET status='converted', converted_patient_id=?, converted_at=?, updated_at=? "
                  "WHERE organization_id = ? AND phone = ? AND status <> 'converted'", (pid, now, now, org, p.phone))
        if audit:  # a standalone registration is audited by commit() itself; inline ones need their own row
            self._audit(c, org, "patient.created", "patient", pid, {**ctx, "consent_attested": granted})
        return pid

    def _patient_for(self, c, org: str, f, ctx: dict) -> tuple[str, str, bool]:
        """(patient_id, name, newly_created) for a command that takes patient_id OR new_patient."""
        if f.new_patient is not None:
            return self._create_patient(c, org, f.new_patient, ctx), f.new_patient.name, True
        return f.patient_id, self._require_patient(c, org, f.patient_id), False

    def _close_episode(self, c, org: str, episode_id: str, outcome: str, reason: str | None) -> tuple[str, str, str, int]:
        """End a treatment (completed / lost) -> (title, patient name, previous status, pending follow-ups left open).
        Refuses while appointments are still scheduled under it; callers run inside a transaction, so a refusal also
        undoes whatever they did before calling this."""
        row = c.execute("SELECT e.status, e.title, e.notes, p.name FROM treatment_episodes e "
                        "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
                        "WHERE e.organization_id = ? AND e.id = ?", (org, episode_id)).fetchone()
        if not row:
            raise DomainError(404, "Treatment not found in this clinic.")
        status, title, old_notes, name = row
        if status in ("completed", "lost"):
            raise DomainError(409, f"This treatment is already closed as {status}.")
        (scheduled,) = c.execute("SELECT COUNT(*) FROM visits WHERE organization_id = ? AND treatment_episode_id = ? "
                                 "AND status = 'scheduled'", (org, episode_id)).fetchone()
        if scheduled:
            raise DomainError(409, f"{scheduled} appointment{'s are' if scheduled > 1 else ' is'} still scheduled under this "
                                   f"treatment. Record the outcome or cancel {'them' if scheduled > 1 else 'it'} first.",
                              scheduled=scheduled)
        (pending,) = c.execute("SELECT COUNT(*) FROM reminders WHERE organization_id = ? AND treatment_episode_id = ? "
                               "AND status = 'pending'", (org, episode_id)).fetchone()
        now, reason = _now_iso(), (reason or "").strip()
        notes = "; ".join(x for x in (old_notes, f"Closed as {outcome}: {reason}" if reason else None) if x) or None
        # closed_at <=> status in (completed, lost) is a table CHECK; the next follow-up of a closed treatment is moot.
        c.execute("UPDATE treatment_episodes SET status = ?, closed_at = ?, next_follow_up_at = NULL, notes = ?, updated_at = ? "
                  "WHERE organization_id = ? AND id = ?", (outcome, now, notes, now, org, episode_id))
        return title, name, status, pending

    def _episode_close(self, c, org: str, f: EpisodeCloseFields, ctx: dict):
        title, name, status, pending = self._close_episode(c, org, f.episode_id, f.outcome, f.reason)
        ctx["audit_action"] = f"episode.{f.outcome}"
        ctx["audit_extra"] = {"from": status, "to": f.outcome, "reason": (f.reason or "").strip() or None,
                              "pending_followups_left_open": pending}
        return "episode", f.episode_id, f"Treatment '{title}' for {name} closed as {f.outcome}."

    def _followup_done(self, c, org: str, f: FollowUpDoneFields, ctx: dict):
        row = c.execute("SELECT r.status, r.reminder_type, p.name, r.treatment_episode_id FROM reminders r "
                        "LEFT JOIN patients p ON p.organization_id = r.organization_id AND p.id = r.patient_id "
                        "WHERE r.organization_id = ? AND r.id = ?", (org, f.reminder_id)).fetchone()
        if not row or row[1] != "follow_up":
            raise DomainError(404, "Follow-up not found in this clinic.")
        status, _, name, episode_id = row
        if status != "pending":
            raise DomainError(409, f"This follow-up is already {status}.")
        now = _now_iso()
        c.execute("UPDATE reminders SET status = ?, completed_at = ?, updated_at = ? WHERE organization_id = ? AND id = ?",
                  (f.outcome, now if f.outcome == "completed" else None, now, org, f.reminder_id))
        self._sync_next_follow_up(c, org, episode_id)
        ctx["audit_action"] = f"followup.{f.outcome}"
        ctx["audit_extra"] = {"from": "pending", "to": f.outcome, "note": (f.note or "").strip() or None}
        who = f" for {name}" if name else ""
        return "reminder", f.reminder_id, f"Follow-up{who} marked {'done' if f.outcome == 'completed' else 'as no longer needed'}."

    def _begin_treatment(self, c, org: str, episode_id: str, status: str, now: str) -> None:
        """A completed visit means treatment is under way."""
        if status in ("enquiry", "contacted", "booked"):
            c.execute("UPDATE treatment_episodes SET status = 'active', updated_at = ? WHERE organization_id = ? AND id = ?",
                      (now, org, episode_id))

    @staticmethod
    def _paise(rupees) -> int | None:
        return None if rupees is None else int((rupees * 100).to_integral_value())

    def _visit_outcome(self, c, org: str, f: VisitOutcomeFields, ctx: dict):
        row = c.execute(
            "SELECT v.status, v.visit_date, v.notes, e.id, e.status, p.name FROM visits v "
            "JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
            "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
            "WHERE v.organization_id = ? AND v.id = ?", (org, f.visit_id)).fetchone()
        if not row:
            raise DomainError(404, "Visit not found in this clinic.")
        status, visit_date, old_notes, episode_id, ep_status, name = row
        if status != "scheduled":
            raise DomainError(409, f"This visit is already marked {status.replace('_', ' ')}.")
        local_date = to_local(visit_date)[0]
        if f.outcome in ("completed", "no_show") and local_date > self.today().isoformat():
            raise DomainError(422, "A visit in the future cannot be marked as having happened.",
                              errors={"outcome": f"the visit is on {local_date}"})
        now, paise = _now_iso(), self._paise(f.revenue)
        notes = "; ".join(x for x in (old_notes, f.notes) if x) or None
        c.execute("UPDATE visits SET status = ?, revenue_amount_paise = ?, notes = ?, updated_at = ? "
                  "WHERE organization_id = ? AND id = ?", (f.outcome, paise, notes, now, org, f.visit_id))
        if f.outcome == "completed":
            self._begin_treatment(c, org, episode_id, ep_status, now)
        ctx["audit_action"] = f"visit.{f.outcome}"
        ctx["audit_extra"] = {"from": "scheduled", "to": f.outcome, "revenue_paise": paise, "visit_date": local_date}
        label = {"completed": "completed", "no_show": "marked as a no-show", "cancelled": "cancelled"}[f.outcome]
        summary = f"{name}: visit on {local_date} {label}."
        if f.complete_treatment:  # the visit is already 'completed' in this transaction, so it no longer blocks the close
            title, _, _, pending = self._close_episode(c, org, episode_id, "completed", None)
            ctx["audit_extra"].update(treatment_completed=episode_id, pending_followups_left_open=pending)
            summary += f" Treatment '{title}' completed."
        return "visit", f.visit_id, summary

    def _visit(self, c, org: str, f: VisitFields, ctx: dict):
        if f.date > self.today():
            raise DomainError(422, "A visit that already happened cannot be in the future. Book an appointment instead.",
                              errors={"date": "must not be in the future"})
        patient_id, name, is_new = self._patient_for(c, org, f, ctx)
        when = _utc(f.date, f.time)
        if c.execute("SELECT 1 FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                     "WHERE v.organization_id = ? AND e.patient_id = ? AND v.visit_date = ? AND v.status != 'cancelled'",
                     (org, patient_id, when)).fetchone():
            raise DomainError(409, f"{name} already has a visit recorded at that time.")
        now, paise = _now_iso(), self._paise(f.revenue)
        episode_id, existing_status = self._episode_for_visit(c, org, patient_id, f, is_new, "active", ctx)
        if existing_status is not None:
            self._begin_treatment(c, org, episode_id, existing_status, now)
        visit_id = str(uuid.uuid4())
        c.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, revenue_amount_paise, notes, created_by_user_id) "
                  "VALUES (?, ?, ?, ?, 'completed', ?, ?, ?)", (visit_id, org, episode_id, when, paise, f.notes, ctx["user_id"]))
        ctx["audit_action"] = "visit.recorded"
        ctx["audit_extra"] = {"revenue_paise": paise}
        who = f"{name} (new patient)" if is_new else name
        summary = f"Visit recorded for {who} on {f.date.isoformat()} at {f.time}."
        if f.complete_treatment:
            title, _, _, pending = self._close_episode(c, org, episode_id, "completed", None)
            ctx["audit_extra"].update(treatment_completed=episode_id, pending_followups_left_open=pending)
            summary += f" Treatment '{title}' completed."
        return "visit", visit_id, summary

    def _consent(self, c, org: str, f: ConsentFields, ctx: dict):
        row = c.execute("SELECT name, communication_consent_status FROM patients WHERE organization_id = ? AND id = ?",
                        (org, f.patient_id)).fetchone()
        if not row:
            raise DomainError(404, "Patient not found in this clinic.")
        name, current = row
        if current == f.status:
            raise DomainError(409, f"{name}'s consent is already '{current}'.")
        if current == "revoked" and f.status == "granted" and len((f.note or "").strip()) < 5:
            # Re-enabling contact after an opt-out is the riskiest change: leave a human-readable reason.
            raise DomainError(422, "Please explain why contact is being re-enabled.",
                              errors={"note": "required when re-enabling after an opt-out (min 5 characters)"})
        now = _now_iso()
        c.execute("UPDATE patients SET communication_consent_status = ?, communication_consent_at = ?, "
                  "communication_consent_source = ?, updated_at = ? WHERE organization_id = ? AND id = ?",
                  (f.status, now, f.source, now, org, f.patient_id))
        c.execute("INSERT INTO consent_events (id, organization_id, patient_id, channel, status, source) VALUES (?, ?, ?, 'any', ?, ?)",
                  (str(uuid.uuid4()), org, f.patient_id, f.status, f.source))
        ctx["audit_extra"] = {"from": current, "to": f.status, "note": (f.note or "").strip() or None}
        verb = "agreed to be contacted" if f.status == "granted" else "opted out of contact"
        return "patient", f.patient_id, f"{name} {verb}."

    def _patient(self, c, org: str, f: PatientFields, ctx: dict):
        pid = self._create_patient(c, org, f, ctx, dob=f.date_of_birth, notes=f.notes, audit=False)
        return "patient", pid, f"Patient registered: {f.name}."

    def _future(self, d: date) -> None:
        if d < self.today():
            raise DomainError(422, "Date is in the past.", errors={"date": "must not be in the past"})

    def _sync_next_follow_up(self, c, org: str, episode_id: str | None) -> None:
        """The episode's next_follow_up_at mirrors its earliest pending follow-up (NULL when none). Reminders are the
        source of truth; analytics views read the episode column, so it must not drift."""
        if not episode_id:
            return
        (due,) = c.execute("SELECT MIN(due_at) FROM reminders WHERE organization_id = ? AND treatment_episode_id = ? "
                           "AND reminder_type = 'follow_up' AND status = 'pending'", (org, episode_id)).fetchone()
        c.execute(f"UPDATE treatment_episodes SET next_follow_up_at = ?, updated_at = ? WHERE organization_id = ? AND id = ? "
                  f"AND status IN {OPEN_EPISODE}", (due, _now_iso(), org, episode_id))

    def _episode_start(self, c, org: str, f: EpisodeStartFields, ctx: dict):
        entry = self._resolve_treatment(c, org, f.treatment_id, f.treatment)
        if entry is None:
            raise DomainError(422, "Choose a treatment.", errors={"treatment": "choose a treatment"})
        patient_id, name, is_new = self._patient_for(c, org, f, ctx)
        if not is_new:
            dup = next((e for e in self._open_episodes(c, org, patient_id) if self._is_treatment(e, entry)), None)
            if dup:
                raise DomainError(409, f"{name} already has an open '{dup['title']}' treatment ({dup['status']}). "
                                       "Use it, or close it first.", errors={"treatment": "already open for this patient"},
                                  episode_id=dup["episode_id"])
        eid = str(uuid.uuid4())
        c.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, treatment_type, clinic_treatment_id, status, source, notes, created_by_user_id) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (eid, org, patient_id, entry["name"], entry["name"], entry["id"], f.stage, f.source, f.notes, ctx["user_id"]))
        ctx["audit_extra"] = {"stage": f.stage, "patient_id": patient_id, "treatment_id": entry["id"]}
        who = f"{name} (new patient)" if is_new else name
        return "episode", eid, f"Treatment '{entry['name']}' started for {who} ({f.stage})."

    def _episode_stage(self, c, org: str, f: EpisodeStageFields, ctx: dict):
        row = c.execute("SELECT e.status, e.title, p.name FROM treatment_episodes e "
                        "JOIN patients p ON p.organization_id = e.organization_id AND p.id = e.patient_id "
                        "WHERE e.organization_id = ? AND e.id = ?", (org, f.episode_id)).fetchone()
        if not row:
            raise DomainError(404, "Treatment not found in this clinic.")
        status, title, name = row
        if status not in STAGES_ORDER:
            raise DomainError(409, f"This treatment is already closed as {status}.")
        if STAGES_ORDER.index(f.stage) <= STAGES_ORDER.index(status):
            raise DomainError(409, f"This treatment is already '{status}'; a stage can only move forward.")
        c.execute("UPDATE treatment_episodes SET status = ?, updated_at = ? WHERE organization_id = ? AND id = ?",
                  (f.stage, _now_iso(), org, f.episode_id))
        ctx["audit_extra"] = {"from": status, "to": f.stage}
        return "episode", f.episode_id, f"Treatment '{title}' for {name} moved from {status} to {f.stage}."

    def _open_episode(self, c, org: str, patient_id: str):
        """Newest open treatment (id, status). Used by follow-ups, which only need something to link to."""
        return c.execute(
            f"SELECT id, status FROM treatment_episodes WHERE organization_id = ? AND patient_id = ? "
            f"AND status IN {OPEN_EPISODE} ORDER BY started_at DESC LIMIT 1", (org, patient_id)).fetchone()

    def _open_episodes(self, c, org: str, patient_id: str) -> list[dict]:
        """Open treatments of a patient. The name shown is the catalog's current one (it follows renames)."""
        return [{"episode_id": i, "status": st, "treatment": tt, "title": ti, "treatment_id": tid, "started": (sa or "")[:10]}
                for i, st, tt, ti, tid, sa in c.execute(
                    f"SELECT e.id, e.status, COALESCE(t.name, e.treatment_type), COALESCE(t.name, e.title), e.clinic_treatment_id, e.started_at "
                    f"FROM treatment_episodes e LEFT JOIN clinic_treatments t ON t.id = e.clinic_treatment_id "
                    f"WHERE e.organization_id = ? AND e.patient_id = ? AND e.status IN {OPEN_EPISODE} ORDER BY e.started_at DESC", (org, patient_id))]

    @staticmethod
    def _is_treatment(ep: dict, entry: dict | None) -> bool:
        """Does this open episode already have that treatment? By id; by name only for episodes that predate ids."""
        if entry is None:
            return False
        if ep["treatment_id"] is not None:
            return ep["treatment_id"] == entry["id"]
        return (ep["treatment"] or ep["title"] or "").strip().lower() == entry["name"].lower()

    def _episode_for_visit(self, c, org: str, patient_id: str, f, is_new_patient: bool, created_status: str, ctx: dict):
        """Which treatment a booked / recorded visit belongs to -> (episode_id, status_if_existing | None).
        A chosen treatment is never silently dropped: it is stored on a new episode, matches the episode it is added
        to, or the request is refused until the person chooses."""
        chosen = self._resolve_treatment(c, org, f.treatment_id, f.treatment)

        def create():
            entry = chosen or catalog.default_entry(c, org)     # no treatment chosen: the clinic's Consultation, if it has one
            if entry is None:
                raise DomainError(422, "Choose a treatment for this visit.", errors={"treatment": "choose a treatment"})
            eid = str(uuid.uuid4())
            c.execute("INSERT INTO treatment_episodes (id, organization_id, patient_id, title, treatment_type, clinic_treatment_id, status, created_by_user_id) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (eid, org, patient_id, entry["name"], entry["name"], entry["id"], created_status, ctx["user_id"]))
            return eid, None

        if is_new_patient:
            return create()
        if f.episode_id:
            ep = next((e for e in self._open_episodes(c, org, patient_id) if e["episode_id"] == f.episode_id), None)
            if ep is None:  # closed, someone else's, or from another clinic: one answer for all
                raise DomainError(422, "That treatment is not open for this patient.", errors={"episode_id": "not an open treatment of this patient"})
            if chosen and not self._is_treatment(ep, chosen):
                raise DomainError(422, f"This visit is added to '{ep['title']}'; its treatment cannot be changed here. "
                                       "Clear the treatment field or start a new treatment.", errors={"treatment": "differs from the selected treatment"})
            return ep["episode_id"], ep["status"]
        if f.new_treatment:
            if chosen is None:
                raise DomainError(422, "Choose the new treatment.", errors={"treatment": "choose a treatment"})
            return create()
        open_eps = self._open_episodes(c, org, patient_id)
        if not open_eps:
            return create()
        latest = open_eps[0]
        if chosen is None or self._is_treatment(latest, chosen):
            return latest["episode_id"], latest["status"]
        raise DomainError(422, f"This patient already has an open treatment ('{latest['title']}'). Choose whether this visit "
                               f"belongs to it or starts a new treatment ('{chosen['name']}').",
                          errors={"episode": "choose a treatment"}, open_episodes=open_eps)

    def _appointment(self, c, org: str, f: AppointmentFields, ctx: dict):
        self._future(f.date)  # validate before registering anyone (the transaction would roll back anyway)
        patient_id, name, is_new = self._patient_for(c, org, f, ctx)
        dup = c.execute(
            "SELECT 1 FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id "
            "AND e.id = v.treatment_episode_id WHERE v.organization_id = ? AND e.patient_id = ? "
            "AND v.status = 'scheduled' AND left(v.visit_date, 10) = ?", (org, patient_id, f.date.isoformat())).fetchone()
        if dup:
            raise DomainError(409, f"{name} already has an appointment on {f.date.isoformat()}.")
        episode_id, existing_status = self._episode_for_visit(c, org, patient_id, f, is_new, "booked", ctx)
        if existing_status in ("enquiry", "contacted"):
            c.execute("UPDATE treatment_episodes SET status='booked', updated_at=? WHERE organization_id=? AND id=?",
                      (_now_iso(), org, episode_id))
        visit_id = str(uuid.uuid4())
        starts = _utc(f.date, f.time)
        minutes = None
        if f.provider_id:
            minutes = f.duration_minutes or DEFAULT_SLOT_MINUTES
            self._check_provider_free(c, org, f.provider_id, starts, minutes)
        elif f.duration_minutes:
            raise DomainError(422, "Choose a provider to set a duration.", errors={"provider_id": "choose a provider"})
        c.execute("INSERT INTO visits (id, organization_id, treatment_episode_id, visit_date, status, notes, created_by_user_id, provider_id, duration_minutes) "
                  "VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?, ?)", (visit_id, org, episode_id, starts, f.notes, ctx["user_id"], f.provider_id, minutes))
        who = f"{name} (new patient)" if is_new else name
        return "visit", visit_id, f"Appointment booked for {who} on {f.date.isoformat()} at {f.time}."

    def _check_provider_free(self, c, org: str, provider_id: str, starts: str, minutes: int) -> None:
        """The provider must exist, be active, and have nothing else (scheduled or completed) overlapping [starts, starts + minutes).
        Runs inside the commit transaction, which is serialised per clinic, so two bookings cannot both pass."""
        row = c.execute("SELECT display_name, active FROM providers WHERE organization_id = ? AND id = ?", (org, provider_id)).fetchone()
        if not row or not row[1]:
            raise DomainError(422, "Choose an active provider from the list.", errors={"provider_id": "choose a provider from the list"})
        clash = c.execute(
            "SELECT 1 FROM visits WHERE organization_id = ? AND provider_id = ? AND status IN ('scheduled', 'completed') "
            "AND visit_date::timestamptz < ?::timestamptz + make_interval(mins => ?) "
            "AND visit_date::timestamptz + make_interval(mins => COALESCE(duration_minutes, ?)) > ?::timestamptz",
            (org, provider_id, starts, minutes, DEFAULT_SLOT_MINUTES, starts)).fetchone()
        if clash:
            raise DomainError(409, f"{row[0]} already has an appointment at that time.", errors={"time": "the provider is busy then"})

    # ---- providers -----------------------------------------------------------
    def providers(self, slug: str, include_inactive: bool = False) -> list[dict]:
        org = self.tenants[slug]
        c = self._connect()
        try:      # close() returns the connection to the pool; a bare `with` does not (psycopg leaves pooled connections open)
            rows = c.execute("SELECT id, display_name, role, active FROM providers WHERE organization_id = ? "
                             + ("" if include_inactive else "AND active = 1 ") + "ORDER BY display_name", (org,)).fetchall()
            hours: dict[str, list] = {}
            for pid, wd, st, en in c.execute("SELECT provider_id, weekday, start_time, end_time FROM provider_hours WHERE organization_id = ? "
                                             "ORDER BY weekday, start_time", (org,)).fetchall():
                hours.setdefault(pid, []).append({"weekday": wd, "start": st, "end": en})
        finally:
            c.close()
        return [{"provider_id": i, "display_name": n, "role": r, "active": bool(a), "hours": hours.get(i, [])} for i, n, r, a in rows]

    def _write_hours(self, c, org: str, provider_id: str, blocks) -> None:
        c.execute("DELETE FROM provider_hours WHERE organization_id = ? AND provider_id = ?", (org, provider_id))
        for b in blocks:
            c.execute("INSERT INTO provider_hours (organization_id, provider_id, weekday, start_time, end_time) VALUES (?, ?, ?, ?, ?)",
                      (org, provider_id, b.weekday, b.start, b.end))

    def _provider_add(self, c, org: str, f: ProviderAddFields, ctx: dict):
        if c.execute("SELECT 1 FROM providers WHERE organization_id = ? AND display_name = ?", (org, f.display_name)).fetchone():
            raise DomainError(409, f"{f.display_name} is already in the list.", errors={"display_name": "already in the list"})
        pid = str(uuid.uuid4())
        c.execute("INSERT INTO providers (id, organization_id, display_name, role) VALUES (?, ?, ?, ?)", (pid, org, f.display_name, f.role))
        self._write_hours(c, org, pid, f.hours)
        return "provider", pid, f"{f.display_name} added."

    def _provider_hours(self, c, org: str, f: ProviderHoursFields, ctx: dict):
        row = c.execute("SELECT display_name FROM providers WHERE organization_id = ? AND id = ?", (org, f.provider_id)).fetchone()
        if not row:
            raise DomainError(404, "That provider is not in this clinic's list.")
        self._write_hours(c, org, f.provider_id, f.hours)
        return "provider", f.provider_id, f"Working hours updated for {row[0]}."

    def _provider_active(self, c, org: str, f: ProviderActiveFields, ctx: dict):
        row = c.execute("SELECT display_name, active FROM providers WHERE organization_id = ? AND id = ?", (org, f.provider_id)).fetchone()
        if not row:
            raise DomainError(404, "That provider is not in this clinic's list.")
        if bool(row[1]) == f.active:
            raise DomainError(409, f"{row[0]} is already {'active' if f.active else 'retired'}.")
        c.execute("UPDATE providers SET active = ? WHERE organization_id = ? AND id = ?", (int(f.active), org, f.provider_id))
        return "provider", f.provider_id, f"{row[0]} {'is available again' if f.active else 'retired; existing appointments keep them'}."

    def _followup(self, c, org: str, f: FollowUpFields, ctx: dict):
        self._future(f.due_date)
        patient_id, name, is_new = self._patient_for(c, org, f, ctx)
        episode_id = None
        if f.episode_id:
            if not any(e["episode_id"] == f.episode_id for e in self._open_episodes(c, org, patient_id)):
                raise DomainError(422, "That treatment is not open for this patient.", errors={"episode_id": "not an open treatment of this patient"})
            episode_id = f.episode_id
        elif not is_new and (ep := self._open_episode(c, org, patient_id)):
            episode_id = ep[0]
        rid = str(uuid.uuid4())
        c.execute("INSERT INTO reminders (id, organization_id, patient_id, treatment_episode_id, reminder_type, title, body, due_at, created_by_user_id) "
                  "VALUES (?, ?, ?, ?, 'follow_up', ?, ?, ?, ?)",
                  (rid, org, patient_id, episode_id, f"Follow up: {f.reason[:60]}", f.reason,
                   _utc(f.due_date, f"{FOLLOWUP_LOCAL_HOUR:02d}:00"), ctx["user_id"]))
        self._sync_next_follow_up(c, org, episode_id)
        return "reminder", rid, f"Follow-up for {name}{' (new patient)' if is_new else ''} set for {f.due_date.isoformat()}."

    def _lead(self, c, org: str, f: LeadFields, ctx: dict):
        if c.execute("SELECT 1 FROM patients WHERE organization_id = ? AND phone = ?", (org, f.phone)).fetchone():
            raise DomainError(409, "This number belongs to an existing patient. Book an appointment instead.")
        if c.execute("SELECT 1 FROM leads WHERE organization_id = ? AND phone = ?", (org, f.phone)).fetchone():
            raise DomainError(409, "A lead with this phone number already exists.")
        lid = str(uuid.uuid4())
        c.execute("INSERT INTO leads (id, organization_id, phone, name, email, source, notes, created_by_user_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (lid, org, f.phone, f.name, f.email, f.source or "unknown",
                   "; ".join(x for x in (f.interest and f"Interested in {f.interest}", f.notes) if x) or None, ctx["user_id"]))
        return "lead", lid, f"Lead created for {f.name}."
