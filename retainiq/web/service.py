"""Channel-agnostic entry point: (access code, question) -> answer.

Web (and later Slack) adapters stay thin; identity, tenant binding and abuse
controls live here. The tenant is derived from the access code on the server and
is never read from the request body.
"""
import hashlib
import hmac
import json
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from retainiq.data import db as pg
from retainiq.agent.loop import Agent, AgentResult, LLM
from retainiq.drafting import Drafter, DraftResult, clinic_today
from retainiq.drafting.patients import find_patients
from retainiq.web.dashboard import BUSINESS_DASHBOARD_KEYS, load_dashboard
from retainiq.web.mentions import mentioned_patients
from retainiq.web.profile import load_open_episodes, load_profile
from retainiq.policy_gateway import PolicyGateway
from retainiq.auth.permissions import DEMO, PLATFORM, role_permissions
from retainiq.auth.service import AuthService, Principal
from retainiq.auth.users import UserService
from retainiq.imports import convert
from retainiq.imports.service import ImportService
from retainiq.channel_gateway.crypto import SecretBox
from retainiq.channel_gateway.agent import Concierge
from retainiq.channel_gateway.service import ChannelService
from retainiq.channel_gateway.whatsapp import WhatsAppCloud
from retainiq.ratelimit import SlidingWindowLimiter  # noqa: F401  (re-exported)
from retainiq.reputation.places import Places
from retainiq.reputation.signups import SignupService
from retainiq.sequences.service import OutreachService
from retainiq.transactions import CommandService, CommitResult, DomainError
from retainiq.transactions.platform import PlatformService
from retainiq.transactions.reminders import ReminderService

MAX_QUESTION_CHARS = 500


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def parse_access_codes(raw: str) -> dict[str, str]:
    """'code1:smilecraft,code2:brightsmile' -> {code: clinic_slug}"""
    out = {}
    for pair in filter(None, (p.strip() for p in raw.split(","))):
        code, _, slug = pair.partition(":")
        if not code or not slug:
            raise ValueError("DEMO_ACCESS_CODES entries must look like code:clinic_slug")
        out[code] = slug
    return out


def parse_admin_codes(raw: str) -> dict[str, str]:
    """'code1:alice,code2' -> {code: label}. The label only names the admin in the audit trail."""
    out = {}
    for pair in filter(None, (p.strip() for p in raw.split(","))):
        code, _, label = pair.partition(":")
        if len(code) < 12:
            raise ValueError("PLATFORM_ADMIN_CODES entries must be at least 12 characters (they grant platform-wide access)")
        out[code] = label.strip() or "admin"
    return out


@dataclass
class ChatOutcome:
    request_id: str
    answer: str | None
    stopped_reason: str
    steps: int
    total_tokens: int
    queries: list[dict]
    patients: list[dict]  # patients named in the answer, for profile links


class ChatService:
    def __init__(
        self, *, llm: LLM, dsn: str, tenants: dict[str, str], access_codes: dict[str, str],
        rate_limit: int = 5, rate_window_s: float = 60.0, daily_token_budget: int = 200_000,
        max_concurrent: int = 2, audit_path: Path | str | None = None,
        clock: Callable[[], float] = time.time, today: Callable[[], date] | None = None, master_data: dict | None = None,
        admin_codes: dict[str, str] | None = None, snapshot: str | None = None, allow_demo_codes: bool | None = None, scrypt_n: int | None = None,
        channel_providers: dict | None = None, channel_secrets=None,
    ):
        unknown = set(access_codes.values()) - set(tenants)
        if unknown:
            raise ValueError(f"access codes reference unknown clinics: {sorted(unknown)}")
        self.admin_codes = admin_codes or {}
        # Shared access codes are a demo convenience. Off unless explicitly enabled; when codes are supplied directly
        # (tests, scripts) they are assumed wanted.
        self.allow_demo_codes = bool(access_codes or admin_codes) if allow_demo_codes is None else allow_demo_codes
        if overlap := set(self.admin_codes) & set(access_codes):
            raise ValueError("a code cannot be both a clinic access code and a platform admin code")
        self.llm, self.dsn, self.tenants, self.access_codes = llm, dsn, tenants, access_codes
        if snapshot:
            date.fromisoformat(snapshot)      # fail at startup on a bad value
        self.snapshot = snapshot      # pins the as-of date (demo data only); None = measure as of the clinic's today
        self.limiter = SlidingWindowLimiter(rate_limit, rate_window_s)
        self.daily_token_budget, self._clock = daily_token_budget, clock
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._audit_path = audit_path
        self.today = today or clinic_today
        self.commands = CommandService(dsn, tenants, today=self.today, master_data=master_data)
        self.write_limiter = SlidingWindowLimiter(20, 60.0)
        # Messaging channels. Defaults read the environment (WHATSAPP_APP_SECRET, WHATSAPP_VERIFY_TOKEN, CHANNEL_SECRET_KEY); with no secrets
        # configured every webhook is refused and no credential can be stored. Tests pass fakes.
        self.channels = ChannelService(dsn, tenants, channel_providers if channel_providers is not None else {"whatsapp": WhatsAppCloud()},
                                       channel_secrets if channel_secrets is not None else SecretBox.from_env(),
                                       concierge=Concierge(llm), llm_allowed=self._budget_left, llm_used=self._count_llm_tokens)
        self.outreach = OutreachService(dsn, tenants, self.channels, lambda: self.today())
        self.outreach_limiter = SlidingWindowLimiter(120, 60.0)
        self.webhook_limiter = SlidingWindowLimiter(600, 60.0)
        self.reply_limiter = SlidingWindowLimiter(60, 60.0)
        self.inbox_limiter = SlidingWindowLimiter(120, 60.0)
        self.reminders = ReminderService(self.commands)
        self.auth = AuthService(dsn, scrypt_n=scrypt_n)
        self.users = UserService(self.auth)
        self.platform = PlatformService(self.commands, self.users)
        self.imports = ImportService(self.commands, lambda: self.today())
        self.admin_limiter = SlidingWindowLimiter(60, 60.0)
        # the anonymous Reputation pages: each lookup costs money, so one visitor and the whole day are both capped
        self.places = Places.from_env()
        self.signups = SignupService(dsn, self.platform)
        self.audit_ip_limiter = SlidingWindowLimiter(10, 3600.0)
        self.audit_daily_limiter = SlidingWindowLimiter(int(os.environ.get("AUDIT_DAILY_LIMIT") or 100), 86400.0)
        self.signup_ip_limiter = SlidingWindowLimiter(5, 3600.0)
        self.search_limiter = SlidingWindowLimiter(60, 60.0)
        self.profile_limiter = SlidingWindowLimiter(60, 60.0)
        self.dashboard_limiter = SlidingWindowLimiter(30, 60.0)
        self._lock = threading.Lock()
        self._day, self._tokens_today = self._today(), 0

    def _today(self) -> int:
        return int(self._clock() // 86_400)

    def _resolve_slug(self, code: str) -> str | None:
        # Constant-time compare against every code; no early exit on match.
        found = None
        for known, slug in self.access_codes.items():
            if hmac.compare_digest(known.encode(), code.encode()):
                found = slug
        return found

    def gateway(self, slug: str) -> PolicyGateway:
        """A fresh tenant-scoped gateway, measuring time-dependent metrics as of the clinic's current date."""
        return PolicyGateway(self.dsn, self.tenants[slug], as_of=self.snapshot or self.today().isoformat())

    def _budget_left(self) -> bool:
        with self._lock:
            if self._today() != self._day:
                self._day, self._tokens_today = self._today(), 0
            return self._tokens_today < self.daily_token_budget

    def _audit(self, **ev) -> None:
        if not self._audit_path:
            return
        ev["ts"] = round(self._clock(), 3)
        with self._lock, open(self._audit_path, "a") as f:
            f.write(json.dumps(ev, default=str) + "\n")

    def resolve_code(self, access_code: str) -> str:
        slug = self._resolve_slug(access_code or "")
        if slug is None:
            self._audit(event="auth_failed")
            raise ServiceError(401, "Invalid access code.")
        return slug

    def _record_llm_usage(self, slug: str, feature: str, tokens: int) -> None:
        """One counts-only row per LLM-backed request, for the platform panel. Never the text, and never allowed to fail the request."""
        try:
            c = self.commands._connect()
            try:
                c.execute("INSERT INTO llm_usage (id, organization_id, feature, total_tokens) VALUES (?, ?, ?, ?)",
                          (str(uuid.uuid4()), self.tenants.get(slug), feature, int(tokens)))
            finally:
                c.close()
        except Exception:
            pass

    def _count_llm_tokens(self, slug: str, tokens: int) -> None:
        """The WhatsApp assistant's model calls draw on the same daily budget as the rest."""
        with self._lock:
            self._tokens_today += tokens
        self._record_llm_usage(slug, "whatsapp_agent", tokens)

    def ask(self, access_code: str, question: str) -> ChatOutcome:
        return self.ask_for_clinic(self.resolve_code(access_code), question)

    def _guarded(self, slug: str, text: str, rid: str, fn, feature: str = "agent"):
        """Shared admission control for every LLM-backed operation: validation, rate limit,
        daily token budget, concurrency cap, error mapping. `fn(gateway)` returns (result, tokens)."""
        if slug not in self.tenants:
            raise ServiceError(403, "This channel is not linked to a clinic.")
        text = (text or "").strip()
        if not text:
            raise ServiceError(400, "Please enter some text.")
        if len(text) > MAX_QUESTION_CHARS:
            raise ServiceError(400, f"Input is limited to {MAX_QUESTION_CHARS} characters.")
        if not self.limiter.allow(slug):
            self._audit(rid=rid, event="rate_limited", clinic=slug)
            raise ServiceError(429, "Too many requests. Please wait a minute and try again.")
        if not self._budget_left():
            self._audit(rid=rid, event="daily_budget_exhausted", clinic=slug)
            raise ServiceError(503, "Today's demo quota has been reached. Please try again tomorrow.")
        if not self._slots.acquire(blocking=False):
            raise ServiceError(503, "The assistant is busy. Please try again in a moment.")
        try:
            # Fresh gateway per request: no state shared across tenants.
            try:
                result, tokens = fn(self.gateway(slug), text)
            except Exception:
                self._audit(rid=rid, event="agent_error", clinic=slug)
                raise ServiceError(502, "The assistant hit an error. Please try again.")
        finally:
            self._slots.release()
        with self._lock:
            self._tokens_today += tokens
        self._record_llm_usage(slug, feature, tokens)
        return result

    def ask_for_clinic(self, slug: str, question: str, *, rid: str | None = None) -> ChatOutcome:
        """For adapters that authenticate the caller themselves (e.g. Slack channel binding).
        `slug` must come from trusted server-side config, never from user input."""
        rid = rid or uuid.uuid4().hex[:12]

        def work(gateway, text):
            r = Agent(self.llm, gateway).run(text)
            return (r, mentioned_patients(gateway, r.answer, r.seen)), r.total_tokens

        result, patients = self._guarded(slug, question, rid, work)
        queries = [
            {"sql": e["sql"], "ok": e["ok"], "refusal": e["refusal"], "rows": e["rows"]}
            for e in result.trace if e.get("event") == "query"
        ]
        self._audit(rid=rid, event="answered", clinic=slug, question=question.strip(),
                    stopped_reason=result.stopped_reason, steps=result.steps,
                    tokens=result.total_tokens, refusals=[q["refusal"] for q in queries if q["refusal"]])
        return ChatOutcome(rid, result.answer, result.stopped_reason, result.steps, result.total_tokens, queries, patients)

    def actor_for(self, access_code: str) -> str:
        """Stable, non-reversible label for audit: which credential acted. Not a user identity."""
        return "web:" + hashlib.sha256(access_code.encode()).hexdigest()[:8]

    def draft_for_clinic(self, slug: str, text: str, *, rid: str | None = None, actor: str = "unknown") -> DraftResult:
        """Free text -> validated, NON-committed draft of an appointment / lead / follow-up."""
        rid = rid or uuid.uuid4().hex[:12]
        names = [{"id": t["id"], "name": t["name"]} for t in self.commands.treatments(slug)["treatments"] if t["active"]] if slug in self.tenants else None
        result: DraftResult = self._guarded(
            slug, text, rid, lambda gw, t: (lambda r: (r, r.tokens))(Drafter(self.llm, gw, self.today, treatments=names).draft(t)), feature="draft")
        self._audit(rid=rid, event="drafted", clinic=slug, text=text.strip(), kind=result.kind,
                    status=result.status, missing=result.missing, tokens=result.tokens)
        result.request_id = rid
        if result.status != "unsupported":
            result.proposal_id = self.commands.create_proposal(slug, result.kind, result.draft, actor)
        return result

    def import_convert(self, slug: str, text: str, *, actor: str, acknowledged: bool) -> dict:
        """Unstructured notes -> three CSVs for the import preview. Nothing is saved. The text goes to the LLM provider, so the
        caller must acknowledge that; the audit row records sizes and counts, never the text or the generated rows."""
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        if not acknowledged:
            raise ServiceError(400, "Confirm that the text may be sent to the AI provider.")
        text = (text or "").strip()
        if not text:
            raise ServiceError(400, "Paste or choose some text first.")
        if len(text) > convert.MAX_CHARS:
            raise ServiceError(413, f"Text is limited to {convert.MAX_CHARS:,} characters at a time; split it and convert in parts.")
        rid = uuid.uuid4().hex[:12]
        if not self.limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a minute and try again.")
        if not self._budget_left():
            raise ServiceError(503, "Today's AI quota has been reached. Please try again tomorrow.")
        if not self._slots.acquire(blocking=False):
            raise ServiceError(503, "The assistant is busy. Please try again in a moment.")
        try:
            try:
                names = [t["name"] for t in self.commands.treatments(slug)["treatments"] if t["active"]]
                out = convert.Converter(self.llm).convert(text, names)
            except Exception:
                self._audit(rid=rid, event="import_convert_error", clinic=slug, actor=actor)
                raise ServiceError(502, "The assistant hit an error. Please try again.")
        finally:
            self._slots.release()
        with self._lock:
            self._tokens_today += out.tokens
        self._record_llm_usage(slug, "import_convert", out.tokens)
        self._audit(rid=rid, event="import_converted", clinic=slug, actor=actor, chars=len(text), chunks=out.chunks,
                    counts=out.counts, tokens=out.tokens)
        return {"csvs": out.csvs, "counts": out.counts, "warnings": out.warnings, "tokens": out.tokens}

    def commit(self, slug: str, proposal_id: str, kind: str, fields: dict, actor: str) -> CommitResult:
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        if not self.write_limiter.allow(slug):
            raise ServiceError(429, "Too many saves. Please wait a minute and try again.")
        try:
            result = self.commands.commit(slug, proposal_id, kind, fields, actor)
        except DomainError as e:
            self._audit(event="commit_rejected", clinic=slug, kind=kind, status=e.status, reason=e.message)
            raise
        self._audit(event="committed", clinic=slug, kind=kind, entity=result.entity_id,
                    already=result.already_committed, actor=actor)
        return result

    def search_patients(self, slug: str, q: str) -> list[dict]:
        """Name search for the form's patient picker. Tenant-scoped via the read gateway; no contact details."""
        if len((q or "").strip()) < 2 or slug not in self.tenants:
            return []
        if not self.search_limiter.allow(slug):
            raise ServiceError(429, "Searching too fast.")
        found = find_patients(self.gateway(slug), q, 8)
        digits = "".join(ch for ch in q if ch.isdigit())
        if len(digits) >= 4:        # a phone number (or part of one): contact details are staff-visible here, so this reads the table directly, tenant-filtered
            with pg.read(self.dsn) as conn:
                rows = conn.execute(
                    "SELECT id, name, phone, communication_consent_status FROM patients WHERE organization_id = ? "
                    "AND regexp_replace(phone, '[^0-9]', '', 'g') LIKE ? ORDER BY name LIMIT 8", (self.tenants[slug], "%" + digits + "%")).fetchall()
            seen = {f["patient_id"] for f in found}
            found += [{"patient_id": i, "name": n or "(no name)", "detail": f"phone {ph}", "consent_status": cs} for i, n, ph, cs in rows if i not in seen]
        return found[:8]

    def patient_profile(self, slug: str, patient_id: str, actor: str) -> dict:
        """Human-facing read model (includes contact details). No LLM, tenant-scoped, every view audited."""
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        try:
            patient_id = str(uuid.UUID(patient_id))
        except ValueError:
            raise ServiceError(404, "Patient not found.")
        if not self.profile_limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a moment.")
        profile = load_profile(self.dsn, self.tenants[slug], patient_id, self.today(), self.snapshot)
        if profile is None:
            raise ServiceError(404, "Patient not found.")
        self.commands.record_view(slug, patient_id, actor)
        return profile

    def dashboard(self, slug: str, business: bool = True) -> dict:
        """Clinic dashboard (human-facing, no LLM). Tenant comes from the credential, never the request.
        Without `business` the revenue and performance figures are removed here, not just hidden by the UI."""
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        if not self.dashboard_limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a moment.")
        d = load_dashboard(self.dsn, self.tenants[slug], self.today(), self.snapshot)
        waiting = self.channels.waiting_summary(slug)
        d["waiting_replies"] = waiting["count"]                         # open conversations whose last message is from the other side
        d["waiting"] = waiting
        d["sequences"] = [{"sequence_id": q["sequence_id"], "name": q["name"], "kind": q["kind"], "active": q["active"], **q["stats"]} for q in self.outreach.sequences(slug)]
        d["business"] = business
        if not business:
            for key in BUSINESS_DASHBOARD_KEYS:
                d.pop(key, None)
            d["kpis"] = {k: d["kpis"][k] for k in ("upcoming_7d", "overdue_followups")}
        return d

    def prepare_reminder(self, slug: str, reminder_id: str, actor: str) -> dict:
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        if not self.write_limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a minute and try again.")
        return self.reminders.prepare(slug, reminder_id, actor)

    def record_reminder_sent(self, slug: str, reminder_id: str, key: str, channel: str, message: str | None, actor: str) -> dict:
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        if not self.write_limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a minute and try again.")
        out = self.reminders.record_sent(slug, reminder_id, key, channel, message, actor)
        self._audit(event="reminder_sent", clinic=slug, reminder=reminder_id, channel=channel, already=out["already_recorded"])
        return out

    def open_episodes(self, slug: str, patient_id: str) -> list[dict]:
        """Open treatments of a patient (booking form). Tenant-scoped, no contact details, no LLM."""
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        try:
            patient_id = str(uuid.UUID(patient_id))
        except ValueError:
            raise ServiceError(404, "Patient not found.")
        if not self.search_limiter.allow(slug):
            raise ServiceError(429, "Too many requests. Please wait a moment.")
        eps = load_open_episodes(self.dsn, self.tenants[slug], patient_id)
        if eps is None:
            raise ServiceError(404, "Patient not found.")
        return eps

    def treatment_catalog(self, slug: str, include_retired: bool = False) -> dict:
        """The clinic's category and treatment list (forms offer the active ones). Tenant-scoped, no LLM."""
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        cat = self.commands.treatments(slug)
        if not include_retired:
            cat["treatments"] = [t for t in cat["treatments"] if t["active"]]
        return cat

    def provider_list(self, slug: str, include_inactive: bool = False) -> list[dict]:
        if slug not in self.tenants:
            raise ServiceError(403, "Unknown clinic.")
        return self.commands.providers(slug, include_inactive)

    # ---- demo access codes (off by default): a code is EITHER a clinic credential OR a platform-admin credential ------
    def _admin_label(self, code: str) -> str | None:
        found = None
        for known, label in self.admin_codes.items():
            if hmac.compare_digest(known.encode(), (code or "").encode()):
                found = label
        return found

    def demo_principal(self, access_code: str) -> Principal | None:
        """A principal for a shared demo code, or None (also when demo codes are switched off)."""
        if not self.allow_demo_codes or not access_code:
            return None
        if (label := self._admin_label(access_code)) is not None:
            return Principal(role=PLATFORM, permissions=role_permissions(PLATFORM), via="demo_code", label=label)
        slug = self._resolve_slug(access_code)
        if slug is None:
            return None
        name = pg.query(self.dsn, "SELECT name FROM organizations WHERE id = ?", self.tenants[slug])[0][0]
        return Principal(role=DEMO, permissions=role_permissions(DEMO), org_id=self.tenants[slug], slug=slug, clinic_name=name,
                         via="demo_code", label=hashlib.sha256(access_code.encode()).hexdigest()[:8])
