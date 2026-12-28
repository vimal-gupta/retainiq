"""Outreach for a clinic: register approved templates, define sequences, work the 'to send' queue.

Promises: nothing is sent unless a person presses Send; a patient is only messaged with consent granted, on WhatsApp, at most once a week, with
every template value present; the text of a message never goes into the audit log; every action is clinic-scoped and idempotent.
"""
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from retainiq.channel_gateway.provider import ProviderError
from retainiq.channel_gateway.service import ChannelError, ChannelService
from retainiq.data import db
from retainiq.policy_gateway import PolicyGateway
from retainiq.sequences import engine, params, toolkit

MAX_STEPS = 6
BATCH_LIMIT = 20
GOAL = {"recall": "win_back", "post_care": "follow_up", "review_request": "review_request", "custom": "follow_up"}
PRESETS = {      # kind -> (trigger, default config, default step delays)
    "recall": ("lapsed", {"months": 6, "cooldown_days": 90}, [0, 14]),
    "post_care": ("after_visit", {"lookback_days": 3, "treatment_ids": []}, [1, 3, 7]),
    "review_request": ("after_visit", {"lookback_days": 3, "treatment_ids": []}, [3]),
}


class LapsedConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: int = Field(ge=1, le=36)
    cooldown_days: int = Field(default=90, ge=7, le=365)


class AfterVisitConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lookback_days: int = Field(default=3, ge=1, le=14)
    treatment_ids: list[int] = Field(default_factory=list, max_length=50)


class StepIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delay_days: int = Field(ge=0, le=365)
    template_id: str = Field(max_length=64)


class SequenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=80)
    kind: str
    trigger: str | None = None                 # only for custom; the other kinds fix it
    config: dict = Field(default_factory=dict)
    steps: list[StepIn] = Field(min_length=1, max_length=MAX_STEPS)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v):
        if v not in ("recall", "post_care", "review_request", "custom"):
            raise ValueError("unknown kind")
        return v


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(pattern=r"^[a-z0-9_]{1,200}$")
    language: str = Field(default="en", pattern=r"^[a-z]{2}(_[A-Z]{2})?$")
    label: str = Field(min_length=2, max_length=80)
    body_preview: str | None = Field(default=None, max_length=1000)
    variables: list[str] = Field(default_factory=list, max_length=8)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OutreachService:
    def __init__(self, dsn: str, tenants: dict[str, str], channels: ChannelService, today: Callable[[], date], now: Callable[[], datetime] | None = None):
        self.dsn, self.tenants, self.channels, self.today = str(dsn), tenants, channels, today
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ---- plumbing -------------------------------------------------------------------------------------------------
    def _connect(self) -> db.Conn:
        return db.connect(self.dsn)

    def _org(self, slug: str) -> str:
        org = self.tenants.get(slug)
        if org is None:
            raise ChannelError(403, "Unknown clinic.")
        return org

    @staticmethod
    def _user(actor: str | None) -> str | None:
        return actor[5:] if actor and actor.startswith("user:") else None

    def _audit(self, c, org: str, actor: str, action: str, entity_type: str, entity_id: str, meta: dict | None = None) -> None:
        c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (str(uuid.uuid4()), org, self._user(actor), action, entity_type, entity_id, json.dumps(meta) if meta else None))

    def _tx(self, org: str, fn):
        """One transaction under the clinic's lock."""
        c = self._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)
            result = fn(c)
            c.execute("COMMIT")
            return result
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    # ---- templates -----------------------------------------------------------------------------------------------
    def templates(self, slug: str, include_retired: bool = False) -> list[dict]:
        org = self._org(slug)
        c = self._connect()
        try:
            return [{"template_id": i, "name": n, "language": lang, "label": label, "body_preview": prev, "variables": json.loads(v), "active": bool(a)}
                    for i, n, lang, label, prev, v, a in c.execute(
                        "SELECT id, name, language, label, body_preview, variables, active FROM message_templates WHERE organization_id = ? "
                        + ("" if include_retired else "AND active = 1 ") + "ORDER BY label", (org,)).fetchall()]
        finally:
            c.close()

    def add_template(self, slug: str, actor: str, body: dict) -> dict:
        org = self._org(slug)
        try:
            t = TemplateIn(**body)
        except ValidationError as e:
            raise ChannelError(422, "Check the template details.", errors={".".join(map(str, x["loc"])): x["msg"] for x in e.errors()}) from None
        bad = [v for v in t.variables if v not in params.VARIABLES]
        if bad:
            raise ChannelError(422, f"Unknown value: {bad[0]}. Allowed: {', '.join(params.VARIABLES)}.", errors={"variables": "unknown value"})
        if t.body_preview:
            used = {int(n) for n in __import__("re").findall(r"\{\{(\d+)\}\}", t.body_preview)}
            if used and max(used) > len(t.variables):
                raise ChannelError(422, f"The preview uses {{{{{max(used)}}}}} but only {len(t.variables)} value(s) are listed.", errors={"body_preview": "more placeholders than values"})

        def work(c):
            if c.execute("SELECT 1 FROM message_templates WHERE organization_id = ? AND name = ? AND language = ?", (org, t.name, t.language)).fetchone():
                raise ChannelError(409, "That template is already registered.", errors={"name": "already registered"})
            tid = str(uuid.uuid4())
            c.execute("INSERT INTO message_templates (id, organization_id, name, language, label, body_preview, variables) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (tid, org, t.name, t.language, t.label, t.body_preview, json.dumps(t.variables)))
            self._audit(c, org, actor, "template.registered", "message_template", tid, {"name": t.name})
            return {"template_id": tid}
        return self._tx(org, work)

    def set_template_active(self, slug: str, actor: str, template_id: str, active: bool) -> dict:
        org = self._org(slug)

        def work(c):
            if not c.execute("SELECT 1 FROM message_templates WHERE organization_id = ? AND id = ?", (org, template_id)).fetchone():
                raise ChannelError(404, "Template not found.")
            if not active and c.execute("SELECT 1 FROM sequence_steps s JOIN sequences q ON q.organization_id = s.organization_id AND q.id = s.sequence_id "
                                        "WHERE s.organization_id = ? AND s.template_id = ? AND q.active = 1", (org, template_id)).fetchone():
                raise ChannelError(409, "An active sequence uses this template. Turn the sequence off or change its step first.")
            c.execute("UPDATE message_templates SET active = ? WHERE organization_id = ? AND id = ?", (int(active), org, template_id))
            self._audit(c, org, actor, "template.active_changed", "message_template", template_id, {"active": active})
            return {"active": active}
        return self._tx(org, work)

    def review_link(self, slug: str) -> str | None:
        org = self._org(slug)
        c = self._connect()
        try:
            row = c.execute("SELECT review_url FROM clinic_settings WHERE organization_id = ?", (org,)).fetchone()
            return row[0] if row else None
        finally:
            c.close()

    def set_review_link(self, slug: str, actor: str, url: str | None) -> dict:
        org = self._org(slug)
        url = (url or "").strip() or None
        if url and not (url.startswith("https://") and len(url) <= 300 and " " not in url):
            raise ChannelError(422, "Use the full https:// link to your Google review page.", errors={"url": "must start with https://"})

        def work(c):
            c.execute("UPDATE clinic_settings SET review_url = ? WHERE organization_id = ?", (url, org))
            self._audit(c, org, actor, "review_link.changed", "clinic", org, {"set": bool(url)})
            return {"review_url": url}
        return self._tx(org, work)

    # ---- review toolkit -----------------------------------------------------------------------------------------
    def review_toolkit(self, slug: str) -> dict:
        org = self._org(slug)
        c = self._connect()
        try:
            name, url = c.execute("SELECT o.name, s.review_url FROM organizations o LEFT JOIN clinic_settings s ON s.organization_id = o.id WHERE o.id = ?", (org,)).fetchone()
        finally:
            c.close()
        return toolkit.build(name, url)

    def record_toolkit(self, slug: str, actor: str, action: str) -> dict:
        org = self._org(slug)

        def work(c):
            row = c.execute("SELECT review_url FROM clinic_settings WHERE organization_id = ?", (org,)).fetchone()
            if not row or not row[0]:
                raise ChannelError(409, "Add your review link under Templates first.")
            self._audit(c, org, actor, f"review_toolkit.{action}", "clinic", org)
            return {"ok": True}
        return self._tx(org, work)

    # ---- sequences -----------------------------------------------------------------------------------------------
    def sequences(self, slug: str) -> list[dict]:
        org = self._org(slug)
        c = self._connect()
        try:
            seqs = c.execute("SELECT id, name, kind, trigger, config_json, active FROM sequences WHERE organization_id = ? ORDER BY name", (org,)).fetchall()
            steps: dict[str, list] = {}
            for sid, pos, delay, tid, tname in c.execute(
                    "SELECT s.sequence_id, s.position, s.delay_days, s.template_id, t.label FROM sequence_steps s JOIN message_templates t "
                    "ON t.organization_id = s.organization_id AND t.id = s.template_id WHERE s.organization_id = ? ORDER BY s.sequence_id, s.position", (org,)).fetchall():
                steps.setdefault(sid, []).append({"position": pos, "delay_days": delay, "template_id": tid, "template_label": tname})
        finally:
            c.close()
        gw = PolicyGateway(self.dsn, org, row_cap=200, as_of=self.today().isoformat())
        res = gw.execute("SELECT sequence_id, active_enrolments, completed_enrolments, stopped_enrolments, steps_sent, steps_skipped, steps_due, completion_rate FROM sequence_stats_v1")
        stats = {r[0]: dict(zip(("active_enrolments", "completed_enrolments", "stopped_enrolments", "steps_sent", "steps_skipped", "steps_due", "completion_rate"), r[1:])) for r in res.rows} if res.ok else {}
        return [{"sequence_id": i, "name": n, "kind": k, "trigger": t, "config": json.loads(cfg), "active": bool(a), "steps": steps.get(i, []), "stats": stats.get(i, {})}
                for i, n, k, t, cfg, a in seqs]

    def _validated(self, c, org: str, body: dict) -> tuple[SequenceIn, str, dict]:
        try:
            s = SequenceIn(**body)
        except ValidationError as e:
            raise ChannelError(422, "Check the sequence details.", errors={".".join(map(str, x["loc"])): x["msg"] for x in e.errors()}) from None
        if s.kind == "custom":
            if s.trigger not in ("lapsed", "after_visit"):
                raise ChannelError(422, "Choose when patients join: after a visit, or after a gap in visits.", errors={"trigger": "required"})
            trigger = s.trigger
        else:
            trigger = PRESETS[s.kind][0]
        try:
            cfg = (LapsedConfig if trigger == "lapsed" else AfterVisitConfig)(**{**({} if s.config else (PRESETS.get(s.kind, (0, {}, 0))[1])), **s.config}).model_dump()
        except ValidationError as e:
            raise ChannelError(422, "Check the sequence settings.", errors={"config." + ".".join(map(str, x["loc"])): x["msg"] for x in e.errors()}) from None
        delays = [st.delay_days for st in s.steps]
        if delays != sorted(set(delays)):
            raise ChannelError(422, "Each step must come later than the one before it.", errors={"steps": "delays must increase"})
        ids = [st.template_id for st in s.steps]
        found = {r[0] for r in c.execute("SELECT id FROM message_templates WHERE organization_id = ? AND active = 1 AND id IN (" + ", ".join("?" * len(ids)) + ")", (org, *ids)).fetchall()}
        if set(ids) - found:
            raise ChannelError(422, "Choose templates from your registered list.", errors={"steps": "unknown template"})
        if trigger == "after_visit" and cfg["treatment_ids"]:
            ok = {r[0] for r in c.execute("SELECT id FROM clinic_treatments WHERE organization_id = ? AND id IN (" + ", ".join("?" * len(cfg["treatment_ids"])) + ")", (org, *cfg["treatment_ids"])).fetchall()}
            if set(cfg["treatment_ids"]) - ok:
                raise ChannelError(422, "Choose treatments from your list.", errors={"config.treatment_ids": "unknown treatment"})
        return s, trigger, cfg

    def save_sequence(self, slug: str, actor: str, body: dict, sequence_id: str | None = None) -> dict:
        org = self._org(slug)

        def work(c):
            s, trigger, cfg = self._validated(c, org, body)
            if c.execute("SELECT 1 FROM sequences WHERE organization_id = ? AND name = ? AND id <> ?", (org, s.name, sequence_id or "")).fetchone():
                raise ChannelError(409, "A sequence with this name already exists.", errors={"name": "already used"})
            if sequence_id:
                row = c.execute("SELECT kind FROM sequences WHERE organization_id = ? AND id = ?", (org, sequence_id)).fetchone()
                if not row:
                    raise ChannelError(404, "Sequence not found.")
                if row[0] != s.kind:
                    raise ChannelError(422, "The type of a sequence cannot change. Make a new one.")
                c.execute("UPDATE sequences SET name = ?, trigger = ?, config_json = ?, updated_at = rq_now() WHERE organization_id = ? AND id = ?", (s.name, trigger, json.dumps(cfg), org, sequence_id))
                c.execute("DELETE FROM sequence_steps WHERE organization_id = ? AND sequence_id = ?", (org, sequence_id))
                sid = sequence_id
            else:
                sid = str(uuid.uuid4())
                c.execute("INSERT INTO sequences (id, organization_id, name, kind, trigger, config_json) VALUES (?, ?, ?, ?, ?, ?)", (sid, org, s.name, s.kind, trigger, json.dumps(cfg)))
            for pos, st in enumerate(s.steps, 1):
                c.execute("INSERT INTO sequence_steps (organization_id, sequence_id, position, delay_days, template_id) VALUES (?, ?, ?, ?, ?)", (org, sid, pos, st.delay_days, st.template_id))
            self._audit(c, org, actor, "sequence.saved", "sequence", sid, {"kind": s.kind, "steps": len(s.steps)})
            return {"sequence_id": sid}
        return self._tx(org, work)

    def set_sequence_active(self, slug: str, actor: str, sequence_id: str, active: bool) -> dict:
        org = self._org(slug)

        def work(c):
            row = c.execute("SELECT active FROM sequences WHERE organization_id = ? AND id = ?", (org, sequence_id)).fetchone()
            if not row:
                raise ChannelError(404, "Sequence not found.")
            if active:
                bad = c.execute("SELECT 1 FROM sequence_steps s JOIN message_templates t ON t.organization_id = s.organization_id AND t.id = s.template_id "
                                "WHERE s.organization_id = ? AND s.sequence_id = ? AND t.active = 0", (org, sequence_id)).fetchone()
                if bad or not c.execute("SELECT 1 FROM sequence_steps WHERE organization_id = ? AND sequence_id = ?", (org, sequence_id)).fetchone():
                    raise ChannelError(409, "Every step needs an active template before the sequence can run.")
            c.execute("UPDATE sequences SET active = ?, updated_at = rq_now() WHERE organization_id = ? AND id = ?", (int(active), org, sequence_id))
            if active and not row[0]:       # turned on now: catch up from today, not over the time it was off
                c.execute("UPDATE sequences SET last_refreshed_on = ? WHERE organization_id = ? AND id = ?", (self.today().isoformat(), org, sequence_id))
            self._audit(c, org, actor, "sequence.active_changed", "sequence", sequence_id, {"active": active})
            return {"active": active}
        return self._tx(org, work)

    # ---- the queue ---------------------------------------------------------------------------------------------------
    def _values(self, c, org: str, patient_id: str, name: str | None) -> dict:
        clinic = c.execute("SELECT name FROM organizations WHERE id = ?", (org,)).fetchone()[0]
        last = c.execute("SELECT MAX(left(v.visit_date, 10)) FROM visits v JOIN treatment_episodes e ON e.organization_id = v.organization_id AND e.id = v.treatment_episode_id "
                         "WHERE e.organization_id = ? AND e.patient_id = ? AND v.status = 'completed'", (org, patient_id)).fetchone()[0]
        link = c.execute("SELECT review_url FROM clinic_settings WHERE organization_id = ?", (org,)).fetchone()
        return {"patient_first_name": params.first_name(name), "clinic_name": clinic, "last_visit_date": params.pretty_date(last), "review_link": link[0] if link else None}

    def _load_run(self, c, org: str, run_id: str) -> dict:
        row = c.execute(
            "SELECT r.id, r.status, r.step_position, r.due_on, r.enrolment_id, en.sequence_id, en.patient_id, en.steps_done, q.name, q.kind, p.name, p.phone, "
            "p.communication_consent_status, p.preferred_channel, t.id, t.name, t.language, t.label, t.body_preview, t.variables, t.active, q.active "
            "FROM sequence_step_runs r JOIN sequence_enrolments en ON en.organization_id = r.organization_id AND en.id = r.enrolment_id "
            "JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
            "JOIN patients p ON p.organization_id = en.organization_id AND p.id = en.patient_id "
            "JOIN sequence_steps s ON s.organization_id = q.organization_id AND s.sequence_id = q.id AND s.position = r.step_position "
            "JOIN message_templates t ON t.organization_id = s.organization_id AND t.id = s.template_id "
            "WHERE r.organization_id = ? AND r.id = ?", (org, run_id)).fetchone()
        if not row:
            raise ChannelError(404, "That step was not found.")
        keys = ("run_id", "status", "step", "due_on", "enrolment_id", "sequence_id", "patient_id", "steps_done", "sequence", "kind", "patient", "phone", "consent", "channel",
                "template_id", "template", "language", "template_label", "preview", "variables", "template_active", "sequence_active")
        d = dict(zip(keys, row))
        d["variables"] = json.loads(d["variables"])
        return d

    def _prepare(self, c, org: str, run: dict, account_ok: bool, today: date) -> dict:
        """Everything needed to send, or the reasons it cannot be sent now."""
        blockers, codes = [], []

        def block(code: str, message: str) -> None:
            codes.append(code)
            blockers.append(message)

        if run["consent"] != "granted":
            block("no_consent", "The patient has not agreed to be contacted.")
        if run["channel"] != "whatsapp":
            block("other_channel", "The patient prefers another channel.")
        digits = "".join(ch for ch in (run["phone"] or "") if ch.isdigit())
        if len(digits) < 10:
            block("no_phone", "No usable phone number.")
        if not account_ok:
            block("no_account", "WhatsApp is not connected for this clinic.")
        if not run["sequence_active"]:
            block("sequence_off", "This sequence is turned off.")
        if not run["template_active"]:
            block("template_retired", "The template for this step was retired.")
        values = self._values(c, org, run["patient_id"], run["patient"])
        plist, missing = params.fill(run["variables"], values)
        if missing:
            block("missing_value", "Missing: " + ", ".join(m.replace("_", " ") for m in missing) + ("." if "review_link" not in missing else ". Add your review link under Templates."))
        recent = c.execute("SELECT MAX(COALESCE(m.sent_at, m.created_at)) FROM messages m JOIN conversations cv ON cv.organization_id = m.organization_id AND cv.id = m.conversation_id "
                           "WHERE m.organization_id = ? AND cv.patient_id = ? AND m.direction = 'outbound' AND m.campaign_id IS NOT NULL "
                           "AND m.delivery_status <> 'failed'", (org, run["patient_id"])).fetchone()[0]
        if recent and recent[:10] > (today - timedelta(days=engine.FREQ_CAP_DAYS)).isoformat():
            block("weekly_cap", f"Already messaged on {params.pretty_date(recent)}. At most one message a week.")
        return {"blockers": blockers, "codes": codes, "params": plist, "rendered": params.render(run["preview"], plist, run["template"]), "to": digits}

    def queue(self, slug: str) -> dict:
        """Brings enrolments up to date, then lists what is waiting for a person."""
        org = self._org(slug)
        today = self.today()
        summary = self._tx(org, lambda c: engine.refresh(c, org, today))
        c = self._connect()
        try:
            account_ok = self.channels.active_account(c, org) is not None
            ids = [r[0] for r in c.execute(
                "SELECT r.id FROM sequence_step_runs r JOIN sequence_enrolments en ON en.organization_id = r.organization_id AND en.id = r.enrolment_id "
                "JOIN patients p ON p.organization_id = en.organization_id AND p.id = en.patient_id "
                "JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
                "JOIN sequence_steps s ON s.organization_id = q.organization_id AND s.sequence_id = q.id AND s.position = r.step_position "
                "WHERE r.organization_id = ? AND q.active = 1 AND r.status IN ('due', 'failed', 'sending') ORDER BY r.due_on, p.name, r.id LIMIT 200", (org,)).fetchall()]
            items = []
            for rid in ids:
                run = self._load_run(c, org, rid)
                prep = self._prepare(c, org, run, account_ok, today)
                reason = c.execute("SELECT reason FROM sequence_step_runs WHERE id = ?", (rid,)).fetchone()[0]
                items.append({"run_id": rid, "status": run["status"], "due_on": run["due_on"], "patient": {"id": run["patient_id"], "name": run["patient"] or "Unknown"},
                              "sequence": run["sequence"], "kind": run["kind"], "step": run["step"], "template": run["template_label"], "message": prep["rendered"],
                              "blockers": prep["blockers"], "note": reason})
        finally:
            c.close()
        return {"items": items, "account_ok": account_ok, "refresh": summary}

    def dry_run(self, slug: str, *, activate: str | None = None) -> dict:
        """What opening the queue would find, changing nothing: the real engine runs under the clinic's lock and is always rolled back,
        so these rules cannot drift from the queue's. Returns counts, codes and opaque ids only: no patient, phone or message text.
        `activate` also shows what turning that sequence on would do."""
        org = self._org(slug)
        today = self.today()
        c = self._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, org)
            if activate:
                c.execute("UPDATE sequences SET active = 1, last_refreshed_on = ? WHERE organization_id = ? AND id = ? AND active = 0", (today.isoformat(), org, activate))
            # runnable: what set_sequence_active demands, so nobody is asked to approve an activation that would be refused
            sequences = [{"id": i, "kind": k, "trigger": t, "active": bool(a), "runnable": bool(r)} for i, k, t, a, r in c.execute(
                "SELECT q.id, q.kind, q.trigger, q.active, "
                "EXISTS (SELECT 1 FROM sequence_steps s WHERE s.organization_id = q.organization_id AND s.sequence_id = q.id) AND NOT EXISTS ("
                "SELECT 1 FROM sequence_steps s JOIN message_templates t ON t.organization_id = s.organization_id AND t.id = s.template_id "
                "WHERE s.organization_id = q.organization_id AND s.sequence_id = q.id AND t.active = 0) "
                "FROM sequences q WHERE q.organization_id = ? ORDER BY q.id", (org,)).fetchall()]
            waiting = {r[0] for r in c.execute("SELECT id FROM sequence_step_runs WHERE organization_id = ? AND status = 'due'", (org,)).fetchall()}
            missed = engine.missed_visits(c, org, today)
            refresh = engine.refresh(c, org, today)
            account_ok = self.channels.active_account(c, org) is not None
            steps = []
            for rid, status, reason, message_id, sid in c.execute(
                    "SELECT r.id, r.status, r.reason, r.message_id, en.sequence_id FROM sequence_step_runs r "
                    "JOIN sequence_enrolments en ON en.organization_id = r.organization_id AND en.id = r.enrolment_id "
                    "JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
                    "JOIN sequence_steps s ON s.organization_id = q.organization_id AND s.sequence_id = q.id AND s.position = r.step_position "
                    "WHERE r.organization_id = ? AND q.active = 1 AND r.status IN ('due', 'failed', 'sending') ORDER BY r.due_on, r.id", (org,)).fetchall():
                step = {"run_id": rid, "sequence_id": sid, "status": status, "waiting": rid in waiting, "interrupted": reason == engine.INTERRUPTED,
                        "error_code": None, "retryable": None}
                step["blockers"] = self._prepare(c, org, self._load_run(c, org, rid), account_ok, today)["codes"]
                if status == "failed" and not step["interrupted"]:
                    row = c.execute("SELECT error_code FROM messages WHERE organization_id = ? AND id = ?", (org, message_id)).fetchone()
                    step["error_code"] = row[0] if row else None
                    meta = c.execute("SELECT metadata_json FROM audit_logs WHERE organization_id = ? AND entity_type = 'sequence_step_run' AND entity_id = ? "
                                     "AND action = 'outreach.failed' ORDER BY seq DESC LIMIT 1", (org, rid)).fetchone()
                    step["retryable"] = json.loads(meta[0]).get("retryable") if meta and meta[0] else None
                steps.append(step)
            total, no_consent, other_channel, enrolled = c.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE communication_consent_status IS DISTINCT FROM 'granted'), "
                "COUNT(*) FILTER (WHERE communication_consent_status = 'granted' AND preferred_channel IS DISTINCT FROM 'whatsapp'), "
                "(SELECT COUNT(*) FROM sequence_enrolments en JOIN sequences q ON q.organization_id = en.organization_id AND q.id = en.sequence_id "
                " WHERE en.organization_id = ? AND en.status = 'active' AND q.active = 1) FROM patients WHERE organization_id = ?", (org, org)).fetchone()
            return {"as_of": today.isoformat(), "sequences": sequences, "refresh": refresh, "missed_visits": missed, "account_ok": account_ok,
                    "steps": steps, "patients": {"total": total, "no_consent": no_consent, "other_channel": other_channel}, "active_enrolments": enrolled}
        finally:
            if c.in_transaction:
                c.execute("ROLLBACK")
            c.close()

    def record(self, slug: str, actor: str, action: str, entity_type: str, entity_id: str, meta: dict | None = None) -> None:
        """An audit row for something done to this clinic's follow-ups from outside this class. No patient data in `meta`."""
        org = self._org(slug)
        self._tx(org, lambda c: self._audit(c, org, actor, action, entity_type, entity_id, meta))

    def record_llm_usage(self, slug: str, feature: str, tokens: int) -> None:
        """One counts-only row, as the web app writes for its own model calls."""
        c = self._connect()
        try:
            c.execute("INSERT INTO llm_usage (id, organization_id, feature, total_tokens) VALUES (?, ?, ?, ?)", (str(uuid.uuid4()), self._org(slug), feature, int(tokens)))
        finally:
            c.close()

    def member_role(self, slug: str, actor: str) -> str | None:
        """The role this user holds in the clinic right now, or None."""
        org = self._org(slug)
        c = self._connect()
        try:
            row = c.execute("SELECT m.role FROM organization_members m JOIN users u ON u.id = m.user_id "
                            "WHERE m.organization_id = ? AND m.user_id = ? AND m.status = 'active' AND u.status = 'active'", (org, self._user(actor))).fetchone()
            return row[0] if row else None
        finally:
            c.close()

    def _decide(self, c, org: str, run_id: str, status: str, actor: str, reason: str | None, message_id: str | None = None) -> None:
        c.execute("UPDATE sequence_step_runs SET status = ?, reason = ?, message_id = COALESCE(?, message_id), decided_by_user_id = ?, decided_at = ? WHERE organization_id = ? AND id = ?",
                  (status, reason, message_id, self._user(actor), _iso(self._now()), org, run_id))

    def send_run(self, slug: str, run_id: str, actor: str) -> dict:
        org = self._org(slug)
        today = self.today()
        provider = self.channels._provider("whatsapp")

        def claim(c):
            run = self._load_run(c, org, run_id)
            if run["status"] not in ("due", "failed"):
                raise ChannelError(409, {"sent": "This step was already sent.", "sending": "This step is being sent.", "skipped": "This step was skipped."}.get(run["status"], "This step cannot be sent."))
            account = self.channels.active_account(c, org)
            prep = self._prepare(c, org, run, account is not None, today)
            if prep["blockers"]:
                raise ChannelError(409, prep["blockers"][0], blockers=prep["blockers"])
            wa = prep["to"]
            conv = self.channels.conversation_for_patient(c, org, run["patient_id"], wa)
            camp = str(uuid.uuid5(uuid.UUID(run["sequence_id"]), "campaign"))
            now = _iso(self._now())
            c.execute("INSERT INTO campaigns (id, organization_id, name, channel, goal, status, sent_at) VALUES (?, ?, ?, 'whatsapp', ?, 'sent', ?) ON CONFLICT (id) DO NOTHING",
                      (camp, org, run["sequence"], GOAL[run["kind"]], now))
            mid = str(uuid.uuid4())
            c.execute("INSERT INTO messages (id, organization_id, conversation_id, campaign_id, channel, direction, message_type, body_text, delivery_status) "
                      "VALUES (?, ?, ?, ?, 'whatsapp', 'outbound', 'template', ?, 'queued')", (mid, org, conv, camp, prep["rendered"]))
            self._decide(c, org, run_id, "sending", actor, None, mid)
            return run, prep, account, mid, conv

        run, prep, account, mid, conv = self._tx(org, claim)
        pnid, creds = account
        try:
            sent = provider.send_template(creds, pnid, prep["to"], run["template"], run["language"], prep["params"])
        except ProviderError as e:
            def fail(c):
                c.execute("UPDATE messages SET delivery_status = 'failed', error_code = ?, error_message = ? WHERE organization_id = ? AND id = ?", (e.code, str(e)[:200], org, mid))
                self._decide(c, org, run_id, "failed", actor, "WhatsApp could not send this. You can retry or skip it.")
                self._audit(c, org, actor, "outreach.failed", "sequence_step_run", run_id, {"code": e.code, "retryable": e.retryable})
            self._tx(org, fail)
            raise ChannelError(502, "WhatsApp could not send this message. You can retry it, or skip it.", code=e.code) from None

        def done(c):
            now = _iso(self._now())
            c.execute("UPDATE messages SET delivery_status = 'sent', provider_message_id = ?, sent_at = ? WHERE organization_id = ? AND id = ?", (sent.provider_message_id, now, org, mid))
            c.execute("UPDATE conversations SET last_message_at = GREATEST(COALESCE(last_message_at, ''), ?), updated_at = rq_now() WHERE id = ?", (now, conv))
            self._decide(c, org, run_id, "sent", actor, None)
            c.execute("UPDATE sequence_enrolments SET steps_done = steps_done + 1, updated_at = rq_now() WHERE organization_id = ? AND id = ?", (org, run["enrolment_id"]))
            self._audit(c, org, actor, "outreach.sent", "sequence_step_run", run_id, {"template": run["template"], "sequence_kind": run["kind"], "step": run["step"]})
        self._tx(org, done)
        return {"run_id": run_id, "status": "sent"}

    def skip_run(self, slug: str, run_id: str, actor: str, reason: str | None = None, stop: bool = False) -> dict:
        org = self._org(slug)

        def work(c):
            run = self._load_run(c, org, run_id)
            if run["status"] not in ("due", "failed"):
                raise ChannelError(409, "This step can no longer be skipped.")
            self._decide(c, org, run_id, "skipped", actor, (reason or "").strip()[:200] or None)
            if stop:
                c.execute("UPDATE sequence_enrolments SET status = 'stopped', stopped_reason = 'Removed by staff', updated_at = rq_now() WHERE organization_id = ? AND id = ?", (org, run["enrolment_id"]))
            else:
                c.execute("UPDATE sequence_enrolments SET steps_done = steps_done + 1, updated_at = rq_now() WHERE organization_id = ? AND id = ?", (org, run["enrolment_id"]))
            self._audit(c, org, actor, "outreach.skipped", "sequence_step_run", run_id, {"removed": stop})
            return {"run_id": run_id, "status": "skipped"}
        return self._tx(org, work)

    def retry_run(self, slug: str, run_id: str, actor: str) -> dict:
        org = self._org(slug)

        def work(c):
            run = self._load_run(c, org, run_id)
            if run["status"] != "failed":
                raise ChannelError(409, "Only a failed step can be retried.")
            c.execute("UPDATE sequence_step_runs SET status = 'due', reason = NULL WHERE organization_id = ? AND id = ?", (org, run_id))
            return {"run_id": run_id, "status": "due"}
        return self._tx(org, work)

    def send_batch(self, slug: str, run_ids: list[str], actor: str) -> dict:
        """Send several steps the person has reviewed. Each is checked and sent on its own: one problem never stops the rest."""
        if not run_ids or len(run_ids) > BATCH_LIMIT:
            raise ChannelError(422, f"Choose between 1 and {BATCH_LIMIT} messages to send at once.")
        out = {"sent": 0, "blocked": 0, "failed": 0, "results": []}
        for rid in dict.fromkeys(run_ids):
            try:
                self.send_run(slug, rid, actor)
                out["sent"] += 1
                out["results"].append({"run_id": rid, "status": "sent"})
            except ChannelError as e:
                out["failed" if e.status == 502 else "blocked"] += 1
                out["results"].append({"run_id": rid, "status": "failed" if e.status == 502 else "blocked", "message": e.message})
        return out
