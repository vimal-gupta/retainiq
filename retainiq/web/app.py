"""uv run uvicorn retainiq.web.app:app --port 8000

Sign-in is email + password (see retainiq/auth). Create the first accounts with:
  uv run python -m retainiq.admin create-user --clinic smilecraft --email you@example.com --name "You" --role owner
  uv run python -m retainiq.admin create-platform-admin --email root@example.com --name "Root"

Env: DATABASE_URL (PostgreSQL), SEED_DEMO_DATA=1 (fill an EMPTY database with synthetic demo clinics), GROQ_API_KEY, DEMO_DAILY_TOKEN_BUDGET, COOKIE_SECURE=1 (force the Secure cookie flag; it is also set on https),
     TRUST_PROXY=1 (use X-Forwarded-For / CF-Connecting-IP for the client address behind a tunnel or proxy),
     ALLOW_DEMO_CODES=1 + DEMO_ACCESS_CODES="code:clinic_slug,..." + PLATFORM_ADMIN_CODES="code[:label],..."  (demo only, off by default)
"""
import hmac
import os
from pathlib import Path
from urllib.parse import parse_qs
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from retainiq.reputation.places import PlacesError
from retainiq.reputation.signups import SignupIn
from retainiq.web import public
from retainiq.data import db as pg
from retainiq.data import master_data
from retainiq.data.generate import generate
from retainiq.auth.permissions import PLATFORM, commit_permissions
from retainiq.auth.service import SESSION_TTL, AuthError, Principal
from retainiq.transactions import DomainError
from retainiq.transactions.tenants import TenantRegistry
from retainiq.channel_gateway.service import ChannelError
from retainiq.web.service import (MAX_QUESTION_CHARS, ChatService, ServiceError, parse_access_codes,
                                         parse_admin_codes)

STATIC = Path(__file__).parent / "static"
PAGES = Path(__file__).parent / "pages"       # hand-written public pages: no script, no data
COOKIE = "rq_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
FRIENDLY_STOP = {
    "max_steps": "I couldn't finish this within my step limit. Try a narrower question.",
    "token_budget": "This question was too large for me to answer. Try a narrower question.",
    "time_budget": "That took too long. Try a narrower question.",
    "invalid_output": "I couldn't produce a reliable answer. Try rephrasing.",
}
# Scripts load only from this origin (/static/*.js): there is no inline script, so a script injected into the page cannot run.
# 'unsafe-inline' stays for styles only (the page uses style attributes); everything else is locked to this origin.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


class CommitRequest(BaseModel):
    proposal_id: str = Field(max_length=64)
    kind: str = Field(max_length=20)
    fields: dict = Field(default_factory=dict)


class CategoryRequest(BaseModel):
    key: str = Field(max_length=40)
    label: str = Field(max_length=80)


class SubscriptionRequest(BaseModel):
    slug: str = Field(max_length=40)
    plan_id: str = Field(max_length=40)
    status: str = Field(default="active", max_length=10)
    trial_days: int | None = Field(default=None, ge=1, le=90)


class SlugRequest(BaseModel):
    slug: str = Field(max_length=40)


class InvoiceRequest(BaseModel):
    slug: str = Field(max_length=40)
    period: str = Field(max_length=7)
    amount_paise: int | None = Field(default=None, ge=0, le=10**9)
    due_on: str | None = Field(default=None, max_length=10)


class PaymentRequest(BaseModel):
    invoice_id: str = Field(max_length=64)
    status: str = Field(max_length=10)
    amount_paise: int | None = Field(default=None, ge=0, le=10**9)
    note: str | None = Field(default=None, max_length=200)
    external_ref: str | None = Field(default=None, max_length=80)
    next_followup_on: str | None = Field(default=None, max_length=10)


class ReplyRequest(BaseModel):
    key: str = Field(max_length=64)          # the client's message id: sending the same key twice sends once
    text: str = Field(max_length=1000)


class ClosedRequest(BaseModel):
    closed: bool


class HandlerRequest(BaseModel):
    handler: Literal["agent", "human"]


class IntentRequest(BaseModel):
    intent: str = Field(max_length=40)


class FaqRequest(BaseModel):
    treatment_id: int
    topic: str = Field(max_length=20)
    answer: str = Field(max_length=400)


class AgentSettingsRequest(BaseModel):
    enabled: bool
    hours_text: str | None = Field(default=None, max_length=200)
    address_text: str | None = Field(default=None, max_length=300)
    maps_url: str | None = Field(default=None, max_length=300)
    booking_url: str | None = Field(default=None, max_length=300)


class WhatsAppConnectRequest(BaseModel):
    phone_number_id: str = Field(max_length=30)
    business_account_id: str = Field(max_length=30)
    display_phone: str = Field(default="", max_length=30)
    access_token: str = Field(max_length=1000)


class TemplateRequest(BaseModel):
    name: str = Field(max_length=200)
    language: str = Field(default="en", max_length=10)
    label: str = Field(max_length=80)
    body_preview: str | None = Field(default=None, max_length=1000)
    variables: list[str] = Field(default_factory=list, max_length=8)


class ActiveRequest(BaseModel):
    active: bool


class SequenceRequest(BaseModel):
    name: str = Field(max_length=80)
    kind: str = Field(max_length=20)
    trigger: str | None = Field(default=None, max_length=20)
    config: dict = Field(default_factory=dict)
    steps: list[dict] = Field(max_length=6)


class SkipRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=200)
    stop: bool = False


class BatchRequest(BaseModel):
    ids: list[str] = Field(max_length=20)


class ToolkitActivityRequest(BaseModel):
    action: Literal["printed", "copied", "downloaded_png", "downloaded_svg"]


class ReviewLinkRequest(BaseModel):
    url: str | None = Field(default=None, max_length=300)


class MasterTreatmentRequest(BaseModel):
    category: str = Field(max_length=40)
    name: str = Field(max_length=100)


class MasterRenameRequest(BaseModel):
    category: str = Field(max_length=40)
    name: str = Field(max_length=100)
    new_name: str = Field(max_length=100)


class ApproveSignupRequest(BaseModel):
    slug: str = Field(max_length=40)
    category: str = Field(max_length=40)


class CreateClinicRequest(BaseModel):
    slug: str = Field(max_length=40)
    name: str = Field(max_length=120)
    category: str = Field(max_length=40)
    owner_email: str = Field(max_length=254)
    owner_name: str = Field(max_length=120)
    timezone: str = Field(default="Asia/Kolkata", max_length=60)
    currency: str = Field(default="INR", max_length=3)


class ClinicCategoryRequest(BaseModel):
    category: str = Field(max_length=40)


class SentRequest(BaseModel):
    key: str = Field(max_length=64)
    channel: str = Field(max_length=12)
    message: str | None = Field(default=None, max_length=1000)


class ChatRequest(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_CHARS * 2)  # service enforces the real limit


B64 = 7_000_000      # a 5 MB file is about 6.7 million base64 characters


class ImportRequest(BaseModel):
    patients: str | None = Field(default=None, max_length=B64)
    treatments: str | None = Field(default=None, max_length=B64)
    visits: str | None = Field(default=None, max_length=B64)
    names: dict[str, str] = Field(default_factory=dict)
    create_missing_treatments: bool = False


class ImportConvertRequest(BaseModel):
    text: str = Field(max_length=70_000)
    acknowledged: bool = False


class ImportCommitRequest(ImportRequest):
    hash: str = Field(max_length=64)


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class ChangePasswordRequest(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


class SwitchClinicRequest(BaseModel):
    slug: str = Field(max_length=60)


class CreateUserRequest(BaseModel):
    email: str = Field(max_length=254)
    name: str = Field(max_length=120)
    role: str = Field(max_length=20)


class RoleRequest(BaseModel):
    role: str = Field(max_length=20)


class ActiveRequest(BaseModel):
    active: bool


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def build_service(*, require_codes: bool = True) -> ChatService:
    from retainiq.agent.groq_llm import GroqLLM  # lazy: needs GROQ_API_KEY

    demo = _truthy("ALLOW_DEMO_CODES")
    codes = parse_access_codes(os.environ.get("DEMO_ACCESS_CODES", "")) if demo else {}
    admin_codes = parse_admin_codes(os.environ.get("PLATFORM_ADMIN_CODES", "")) if demo else {}
    if demo and require_codes and not codes and not admin_codes:
        raise RuntimeError("ALLOW_DEMO_CODES is set but neither DEMO_ACCESS_CODES nor PLATFORM_ADMIN_CODES is")
    if not demo and (os.environ.get("DEMO_ACCESS_CODES") or os.environ.get("PLATFORM_ADMIN_CODES")):
        print("note: shared access codes are ignored; sign in with a user account (set ALLOW_DEMO_CODES=1 to re-enable the demo codes)")
    db = pg.default_dsn()               # DATABASE_URL
    c = pg.connect(db)
    try:
        master_data.apply_schema(c)     # creates or upgrades the schema (a no-op when it is current)
        empty = c.execute("SELECT count(*) FROM organizations").fetchone()[0] == 0
    finally:
        c.close()
    if empty and _truthy("SEED_DEMO_DATA"):
        generate(db)                    # the synthetic demo clinics; never automatic in production
    tenants = TenantRegistry(db)        # finds clinics onboarded after startup: no restart needed
    return ChatService(
        admin_codes=admin_codes, snapshot=os.environ.get("RETAINIQ_AS_OF") or None, llm=GroqLLM(), dsn=db, tenants=tenants, access_codes=codes, allow_demo_codes=demo,
        daily_token_budget=int(os.environ.get("DEMO_DAILY_TOKEN_BUDGET", 200_000)),
        audit_path=os.environ.get("AUDIT_LOG", "web_audit.jsonl"),
    )


def client_ip(request: Request) -> str:
    if _truthy("TRUST_PROXY"):
        forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def session_payload(p: Principal) -> dict:
    """What the page needs to know about the caller. The permissions only drive what the UI shows; the server re-checks."""
    return {
        "role": p.role, "permissions": sorted(p.permissions), "via": p.via,
        "user": {"email": p.email, "name": p.name} if p.user_id else None,
        "clinic": {"slug": p.slug, "name": p.clinic_name} if p.slug else None,
        "memberships": list(p.memberships), "needs_clinic": p.needs_clinic,
        "must_change_password": p.must_change_password, "csrf": p.csrf,
    }


def create_app(service: ChatService | None = None) -> FastAPI:
    app = FastAPI(title="RetainIQ assistant", docs_url=None, redoc_url=None, openapi_url=None)
    holder = {"svc": service}

    def svc() -> ChatService:
        if holder["svc"] is None:
            holder["svc"] = build_service()
        return holder["svc"]

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Content-Security-Policy", CSP)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path == "/":
            response.headers["Cache-Control"] = "no-cache"      # the page always revalidates, and names the current script versions
        elif request.url.path.startswith("/static/assets/"):
            # Vite names every built file after its content (index-<hash>.js), so a URL never changes meaning: cache it for good.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ---- who is calling ------------------------------------------------------------------------------------------
    def current(request: Request, x_access_code: str = Header(default=""), x_csrf_token: str = Header(default="")) -> Principal:
        service = svc()
        token = request.cookies.get(COOKIE)
        p = service.auth.resolve(token) if token else None
        if p is not None:
            # Cookies are sent automatically by the browser, so every state change must prove it came from our page.
            if request.method not in SAFE_METHODS and not (x_csrf_token and hmac.compare_digest(x_csrf_token, p.csrf or "")):
                raise HTTPException(403, "Missing or invalid CSRF token.")
            return p
        demo = service.demo_principal(x_access_code)
        if demo is not None:
            return demo
        raise HTTPException(401, "Invalid access code." if x_access_code else "Not signed in.")

    def need(*permissions: str, clinic: bool = True):
        """Dependency: the caller must hold every permission (and, for clinic endpoints, be working in a clinic)."""
        def dependency(p: Principal = Depends(current)) -> Principal:
            if p.must_change_password:
                raise HTTPException(403, {"message": "Please change your temporary password first.", "must_change_password": True})
            if clinic:
                if p.role == PLATFORM:
                    raise HTTPException(403, "Platform administrators have no access to clinic data.")
                if p.needs_clinic:
                    raise HTTPException(409, {"message": "Choose a clinic to continue.", "needs_clinic": True})
                if p.org_id is None:
                    raise HTTPException(403, "Your account has no active clinic access.")
            for permission in permissions:
                if not p.can(permission):
                    raise HTTPException(403, "Your role does not allow this.")
            return p
        return dependency

    def run(fn):
        """Map the service layer's errors onto HTTP."""
        try:
            return fn()
        except (ServiceError, AuthError) as e:
            raise HTTPException(e.status, e.message)
        except (DomainError, ChannelError) as e:
            raise HTTPException(e.status, {"message": e.message, **e.extra})

    # ---- pages and session --------------------------------------------------------------------------------------
    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/")
    def index():
        # The built React app (web/ui -> web/static). index.html names the current hashed bundles, so it always revalidates.
        page = STATIC / "index.html"
        if not page.is_file():
            return HTMLResponse("<h1>UI not built</h1><p>Run <code>npm ci && npm run build</code> in retainiq/web/ui.</p>", status_code=503)
        return HTMLResponse(page.read_text())

    @app.get("/reputation")
    def reputation():
        return HTMLResponse((PAGES / "reputation.html").read_text(encoding="utf-8"))

    # ---- anonymous Reputation pages: the live audit and the request to join -----------------------------------------
    async def public_form(request: Request) -> dict:
        """A small urlencoded form. Another site may not post it for a visitor: each post costs money or writes a row."""
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "Please use the form on this site.")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 4096:
                raise HTTPException(413, "That is too long.")
        return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}

    @app.get("/reputation/audit")
    def audit_page():
        return HTMLResponse(public.audit_form())

    @app.post("/reputation/audit")
    def audit_lookup(request: Request, form: dict = Depends(public_form)):
        clinic, city = " ".join(form.get("clinic", "").split()), " ".join(form.get("city", "").split())

        def again(message: str, status: int = 200):
            return HTMLResponse(public.audit_form(clinic, city, message), status_code=status)
        if not (2 <= len(clinic) <= 120 and 2 <= len(city) <= 80):
            return again("Enter the clinic's name and city.", 422)
        service = svc()
        if service.places is None:
            return again("The lookup is not available right now.")
        if not service.audit_ip_limiter.allow(client_ip(request)) or not service.audit_daily_limiter.allow("all"):
            return again("Too many lookups. Please try again later.", 429)
        try:
            found = service.places.search(f"{clinic}, {city}")
        except PlacesError:
            return again("The lookup failed. Please try again later.", 503)
        return HTMLResponse(public.audit_result(clinic, city, found))

    @app.get("/reputation/request")
    def request_page(clinic: str = "", city: str = "", place_id: str = ""):
        return HTMLResponse(public.request_form({"clinic": clinic[:120], "city": city[:80], "place_id": place_id[:300]}))

    @app.post("/reputation/request")
    def request_submit(request: Request, form: dict = Depends(public_form)):
        if form.get("website"):                                   # hidden from people; only a form-filling bot writes here
            return HTMLResponse(public.request_received())
        try:
            signup = SignupIn(**form)
        except ValidationError:
            return HTMLResponse(public.request_form(form, "Check the clinic name, city, your name and email."), status_code=422)
        service = svc()
        if not service.signup_ip_limiter.allow(client_ip(request)):
            return HTMLResponse(public.request_form(form, "Too many requests. Please try again later."), status_code=429)
        run(lambda: service.signups.submit(signup))
        return HTMLResponse(public.request_received())

    STATIC.mkdir(exist_ok=True)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")      # the built bundles and stylesheet (no secrets here)

    @app.get("/api/config")
    def config():
        return {"demo_codes": svc().allow_demo_codes}

    @app.post("/api/auth/login")
    def login(req: LoginRequest, request: Request, response: Response):
        service = svc()
        token, p = run(lambda: service.auth.login(req.email, req.password, ip=client_ip(request),
                                                  user_agent=request.headers.get("user-agent", "")))
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" or _truthy("COOKIE_SECURE")
        response.set_cookie(COOKIE, token, max_age=int(SESSION_TTL.total_seconds()), httponly=True, samesite="strict",
                            secure=secure, path="/")
        return session_payload(p)

    @app.get("/api/me")
    def me(p: Principal = Depends(current)):
        return session_payload(p)

    @app.post("/api/auth/logout")
    def logout(response: Response, p: Principal = Depends(current)):
        if p.session_id:
            svc().auth.logout(p.session_id)
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/auth/logout-all")
    def logout_all(response: Response, p: Principal = Depends(current)):
        if p.user_id:
            svc().auth.revoke_user_sessions(p.user_id)
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/auth/switch-clinic")
    def switch_clinic(req: SwitchClinicRequest, request: Request, p: Principal = Depends(current)):
        if not p.user_id:
            raise HTTPException(400, "Switching clinics needs a personal account.")
        run(lambda: svc().auth.switch_clinic(p, req.slug))
        return session_payload(svc().auth.resolve(request.cookies.get(COOKIE)))

    @app.post("/api/auth/change-password")
    def change_password(req: ChangePasswordRequest, p: Principal = Depends(current)):
        if not p.user_id:
            raise HTTPException(400, "Demo access codes have no password.")
        run(lambda: svc().auth.change_password(p, req.current, req.new))
        return {"ok": True}

    # ---- clinic: team management (admin, owner) ------------------------------------------------------------------
    @app.get("/api/users")
    def users_list(p: Principal = Depends(need("users.manage"))):
        return run(lambda: svc().users.list_users(p))

    @app.post("/api/users")
    def users_create(req: CreateUserRequest, p: Principal = Depends(need("users.manage"))):
        return run(lambda: svc().users.create_user(p, req.email, req.name, req.role))

    @app.post("/api/users/{user_id}/role")
    def users_role(user_id: str, req: RoleRequest, p: Principal = Depends(need("users.manage"))):
        return run(lambda: svc().users.change_role(p, user_id, req.role))

    @app.post("/api/users/{user_id}/active")
    def users_active(user_id: str, req: ActiveRequest, p: Principal = Depends(need("users.manage"))):
        return run(lambda: svc().users.set_active(p, user_id, req.active))

    @app.post("/api/users/{user_id}/reset-password")
    def users_reset(user_id: str, p: Principal = Depends(need("users.manage"))):
        return run(lambda: svc().users.reset_password(p, user_id))

    # ---- clinic: data import (admin, owner) ---------------------------------------------------------------------------
    @app.get("/api/import/templates/{kind}")
    def import_template(kind: str, p: Principal = Depends(need("import.run"))):
        filename, body = run(lambda: svc().imports.template(kind))
        return PlainTextResponse(body, media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.post("/api/import/preview")
    def import_preview(req: ImportRequest, p: Principal = Depends(need("import.run"))):
        """Dry run: nothing is saved. Returns counts, every problem with its line number, and a hash that binds the commit."""
        return run(lambda: svc().imports.preview(p.slug, req.model_dump(), {"create_missing_treatments": req.create_missing_treatments}))

    @app.post("/api/import/convert")
    def import_convert(req: ImportConvertRequest, p: Principal = Depends(need("import.run"))):
        """Unstructured text -> proposed CSVs for review. Nothing is saved; the CSVs still go through preview and confirm."""
        return run(lambda: svc().import_convert(p.slug, req.text, actor=p.actor, acknowledged=req.acknowledged))

    @app.post("/api/import/commit")
    def import_commit(req: ImportCommitRequest, p: Principal = Depends(need("import.run"))):
        return run(lambda: svc().imports.commit(p.slug, req.model_dump(), {"create_missing_treatments": req.create_missing_treatments},
                                                req.hash, user_id=p.user_id, actor=p.actor, names=req.names))

    @app.get("/api/import/batches")
    def import_batches(p: Principal = Depends(need("import.run"))):
        return run(lambda: svc().imports.batches(p.slug))

    @app.post("/api/import/batches/{batch_id}/undo")
    def import_undo(batch_id: str, p: Principal = Depends(need("import.run"))):
        return run(lambda: svc().imports.undo(p.slug, batch_id, user_id=p.user_id, actor=p.actor))

    # ---- clinic: the agent, drafts, writes, reads ---------------------------------------------------------------------
    @app.post("/api/chat")
    def chat(req: ChatRequest, p: Principal = Depends(need("agent.ask"))):
        # sync endpoint: FastAPI runs it in a threadpool, so the blocking agent loop is fine.
        out = run(lambda: svc().ask_for_clinic(p.slug, req.question))
        return {
            "request_id": out.request_id,
            "answer": out.answer or FRIENDLY_STOP.get(out.stopped_reason, "No answer."),
            "stopped_reason": out.stopped_reason,
            "steps": out.steps,
            "tokens": out.total_tokens,
            "queries": out.queries,
            "patients": out.patients,
        }

    @app.post("/api/draft")
    def draft(req: ChatRequest, p: Principal = Depends(need("entry.create"))):
        """Draft only: nothing is saved. A later, separate confirm step would commit."""
        out = run(lambda: svc().draft_for_clinic(p.slug, req.question, actor=p.actor))
        return {k: getattr(out, k) for k in
                ("request_id", "proposal_id", "status", "kind", "draft", "missing", "warnings", "candidates", "tokens")}

    @app.post("/api/commit")
    def commit(req: CommitRequest, p: Principal = Depends(need())):
        """The only write path. Fields are re-validated server-side whatever produced them (form or AI draft)."""
        needed = commit_permissions(req.kind, req.fields)
        if needed is not None and not needed <= p.permissions:
            raise HTTPException(403, "Your role does not allow this.")
        return run(lambda: svc().commit(p.slug, req.proposal_id, req.kind, req.fields, p.actor)).__dict__

    @app.get("/api/patients")
    def patients(q: str = "", p: Principal = Depends(need("patients.view"))):
        return run(lambda: svc().search_patients(p.slug, q[:60]))

    @app.post("/api/reminders/{reminder_id}/prepare")
    def prepare_reminder(reminder_id: str, p: Principal = Depends(need("reminders.send"))):
        """Build the patient message and a one-tap link. Nothing is sent; the staff member sends it themselves."""
        return run(lambda: svc().prepare_reminder(p.slug, reminder_id, p.actor))

    @app.post("/api/reminders/{reminder_id}/sent")
    def reminder_sent(reminder_id: str, req: SentRequest, p: Principal = Depends(need("reminders.send"))):
        """Record that a person sent the reminder. Idempotent on `key`."""
        return run(lambda: svc().record_reminder_sent(p.slug, reminder_id, req.key, req.channel, req.message, p.actor))

    @app.get("/api/treatments")
    def treatments(all: bool = False, p: Principal = Depends(need("treatments.list"))):
        """The clinic's category and its treatment list (the dropdown options). `all=true` (settings) needs the catalog permission."""
        if all and not p.can("clinic.catalog"):
            raise HTTPException(403, "Your role does not allow this.")
        return run(lambda: svc().treatment_catalog(p.slug, include_retired=all))

    # ---- messaging: the webhook is authenticated by the provider's signature (no session), everything else by permission ----------
    @app.get("/api/webhooks/whatsapp")
    def whatsapp_verify(request: Request):
        """Meta's subscribe handshake: echoes hub.challenge only when the verify token matches."""
        challenge = run(lambda: svc().channels.verify_challenge("whatsapp", dict(request.query_params)))
        if challenge is None:
            raise HTTPException(403, "Verification failed.")
        return Response(challenge, media_type="text/plain")

    @app.post("/api/webhooks/whatsapp")
    async def whatsapp_webhook(request: Request, background: BackgroundTasks):
        if not svc().webhook_limiter.allow(client_ip(request)):
            raise HTTPException(429, "Too many requests.")
        body = await request.body()
        if len(body) > 1_000_000:
            raise HTTPException(413, "Too large.")
        return run(lambda: svc().channels.handle_webhook("whatsapp", body, request.headers.get("x-hub-signature-256"), background.add_task))

    def inbox_limit(p: Principal):
        if not svc().inbox_limiter.allow(p.actor):
            raise HTTPException(429, "Too many requests. Please wait a moment.")

    @app.get("/api/inbox")
    def inbox(status: str = "open", p: Principal = Depends(need("inbox.view"))):
        inbox_limit(p)
        return run(lambda: svc().channels.inbox(p.slug, status))

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: str, p: Principal = Depends(need("inbox.view"))):
        inbox_limit(p)
        return run(lambda: svc().channels.thread(p.slug, conversation_id, p.actor))

    @app.post("/api/conversations/{conversation_id}/read")
    def conversation_read(conversation_id: str, p: Principal = Depends(need("inbox.view"))):
        run(lambda: svc().channels.mark_read(p.slug, conversation_id))
        return {"ok": True}

    @app.post("/api/conversations/{conversation_id}/reply")
    def conversation_reply(conversation_id: str, req: ReplyRequest, p: Principal = Depends(need("messages.reply"))):
        if not svc().reply_limiter.allow(p.slug):
            raise HTTPException(429, "Too many messages. Please wait a moment.")
        return run(lambda: svc().channels.reply(p.slug, conversation_id, req.text, req.key, p.actor))

    @app.post("/api/conversations/{conversation_id}/closed")
    def conversation_closed(conversation_id: str, req: ClosedRequest, p: Principal = Depends(need("messages.reply"))):
        return run(lambda: svc().channels.set_closed(p.slug, conversation_id, req.closed, p.actor))

    @app.post("/api/conversations/{conversation_id}/handler")
    def conversation_handler(conversation_id: str, req: HandlerRequest, p: Principal = Depends(need("messages.reply"))):
        return run(lambda: svc().channels.set_handler(p.slug, conversation_id, req.handler, p.actor))

    @app.get("/api/channels/agent")
    def agent_settings(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.agent_settings(p.slug))

    @app.put("/api/channels/agent")
    def agent_settings_put(req: AgentSettingsRequest, p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.set_agent_settings(p.slug, p.actor, **req.model_dump()))

    @app.get("/api/channels/agent/insights")
    def agent_insights(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.agent_insights(p.slug))

    @app.post("/api/conversations/{conversation_id}/messages/{message_id}/intent")
    def message_intent(conversation_id: str, message_id: str, req: IntentRequest, p: Principal = Depends(need("messages.reply"))):
        return run(lambda: svc().channels.review_intent(p.slug, conversation_id, message_id, req.intent, p.actor))

    @app.get("/api/channels/agent/faq")
    def agent_faq(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.faq_list(p.slug))

    @app.put("/api/channels/agent/faq")
    def agent_faq_put(req: FaqRequest, p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.faq_set(p.slug, p.actor, req.treatment_id, req.topic, req.answer))

    @app.delete("/api/channels/agent/faq/{treatment_id}/{topic}")
    def agent_faq_delete(treatment_id: int, topic: str, p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.faq_delete(p.slug, p.actor, treatment_id, topic))

    @app.get("/api/channels")
    def channels(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: {"accounts": svc().channels.accounts(p.slug), "can_store_credentials": svc().channels.secrets is not None})

    @app.post("/api/channels/whatsapp")
    def channel_connect(req: WhatsAppConnectRequest, p: Principal = Depends(need("channels.manage"))):
        """Stores the clinic's token encrypted, then checks it with Meta. The token is never returned or logged."""
        def work():
            svc().channels.connect_whatsapp(p.slug, p.actor, phone_number_id=req.phone_number_id.strip(), business_account_id=req.business_account_id.strip(),
                                            display_phone=req.display_phone.strip(), access_token=req.access_token)
            return svc().channels.verify_account(p.slug, p.actor)
        return run(work)

    @app.post("/api/channels/whatsapp/verify")
    def channel_verify(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.verify_account(p.slug, p.actor))

    @app.post("/api/channels/whatsapp/disable")
    def channel_disable(p: Principal = Depends(need("channels.manage"))):
        return run(lambda: svc().channels.disable(p.slug, p.actor))

    @app.post("/api/admin/platform/probes/run")
    def admin_run_probes(p: Principal = Depends(need("platform.admin", clinic=False))):
        """One health check per connected number, recorded for the gateway panel."""
        return admin_call(p, lambda s, actor: s.channels.probe_all())

    # ---- outreach: approved templates, sequences, and the queue a person works through -------------------------------------------
    def outreach_limit(p: Principal):
        if not svc().outreach_limiter.allow(p.slug):
            raise HTTPException(429, "Too many requests. Please wait a moment.")

    @app.get("/api/outreach/queue")
    def outreach_queue(p: Principal = Depends(need("outreach.view"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.queue(p.slug))

    @app.post("/api/outreach/runs/{run_id}/send")
    def outreach_send(run_id: str, p: Principal = Depends(need("outreach.send"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.send_run(p.slug, run_id, p.actor))

    @app.post("/api/outreach/runs/{run_id}/skip")
    def outreach_skip(run_id: str, req: SkipRequest, p: Principal = Depends(need("outreach.send"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.skip_run(p.slug, run_id, p.actor, req.reason, req.stop))

    @app.post("/api/outreach/runs/{run_id}/retry")
    def outreach_retry(run_id: str, p: Principal = Depends(need("outreach.send"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.retry_run(p.slug, run_id, p.actor))

    @app.post("/api/outreach/send-batch")
    def outreach_send_batch(req: BatchRequest, p: Principal = Depends(need("outreach.send"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.send_batch(p.slug, req.ids, p.actor))

    @app.get("/api/outreach/sequences")
    def outreach_sequences(p: Principal = Depends(need("outreach.view"))):
        return run(lambda: svc().outreach.sequences(p.slug))

    @app.post("/api/outreach/sequences")
    def outreach_sequence_create(req: SequenceRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.save_sequence(p.slug, p.actor, req.model_dump()))

    @app.post("/api/outreach/sequences/{sequence_id}")
    def outreach_sequence_update(sequence_id: str, req: SequenceRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.save_sequence(p.slug, p.actor, req.model_dump(), sequence_id))

    @app.post("/api/outreach/sequences/{sequence_id}/active")
    def outreach_sequence_active(sequence_id: str, req: ActiveRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.set_sequence_active(p.slug, p.actor, sequence_id, req.active))

    @app.get("/api/outreach/templates")
    def outreach_templates(all: bool = False, p: Principal = Depends(need("outreach.view"))):
        if all and not p.can("outreach.manage"):
            raise HTTPException(403, "Your role does not allow this.")
        return run(lambda: {"templates": svc().outreach.templates(p.slug, include_retired=all), "review_link": svc().outreach.review_link(p.slug)})

    @app.post("/api/outreach/templates")
    def outreach_template_add(req: TemplateRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.add_template(p.slug, p.actor, req.model_dump()))

    @app.post("/api/outreach/templates/{template_id}/active")
    def outreach_template_active(template_id: str, req: ActiveRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.set_template_active(p.slug, p.actor, template_id, req.active))

    @app.post("/api/outreach/review-link")
    def outreach_review_link(req: ReviewLinkRequest, p: Principal = Depends(need("outreach.manage"))):
        return run(lambda: svc().outreach.set_review_link(p.slug, p.actor, req.url))

    @app.get("/api/outreach/review-toolkit")
    def outreach_review_toolkit(p: Principal = Depends(need("outreach.view"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.review_toolkit(p.slug))

    @app.post("/api/outreach/review-toolkit/activity")
    def outreach_review_toolkit_activity(req: ToolkitActivityRequest, p: Principal = Depends(need("outreach.view"))):
        outreach_limit(p)
        return run(lambda: svc().outreach.record_toolkit(p.slug, p.actor, req.action))

    @app.get("/api/providers")
    def providers(all: bool = False, p: Principal = Depends(need("providers.list"))):
        """The clinic's providers with their weekly hours. `all=true` (settings) includes retired ones and needs the manage permission."""
        if all and not p.can("providers.manage"):
            raise HTTPException(403, "Your role does not allow this.")
        return run(lambda: svc().provider_list(p.slug, include_inactive=all))

    @app.get("/api/dashboard")
    def dashboard(p: Principal = Depends(need("dashboard.view"))):
        return run(lambda: svc().dashboard(p.slug, business=p.can("dashboard.business")))

    @app.get("/api/patients/{patient_id}/episodes")
    def patient_episodes(patient_id: str, p: Principal = Depends(need("patients.view"))):
        return run(lambda: svc().open_episodes(p.slug, patient_id))

    @app.get("/api/patients/{patient_id}")
    def patient_profile(patient_id: str, p: Principal = Depends(need("patients.view"))):
        return run(lambda: svc().patient_profile(p.slug, patient_id, p.actor))

    # ---- platform admin: master data only. No clinic's patients, visits or messages are reachable from here. ----
    def admin_call(p: Principal, fn):
        service = svc()
        if not service.admin_limiter.allow(p.admin_actor):
            raise HTTPException(429, "Too many requests. Please wait a moment.")
        return run(lambda: fn(service, p.admin_actor))

    @app.get("/api/admin/overview")
    def admin_overview(p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.overview())

    @app.get("/api/admin/audit")
    def admin_audit(limit: int = 50, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.audit(limit))

    # ---- the platform panel: aggregates and the internal billing ledger. No patient, visit or message is reachable from these. ----
    @app.get("/api/admin/platform/overview")
    def admin_platform_overview(p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.platform_overview())

    @app.get("/api/admin/platform/tenants")
    def admin_platform_tenants(tier: str | None = None, status: str | None = None, q: str | None = None,
                               p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.platform_tenants(tier, status, q))

    @app.get("/api/admin/platform/billing")
    def admin_platform_billing(p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.platform_billing())

    @app.post("/api/admin/platform/subscriptions")
    def admin_assign_plan(req: SubscriptionRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.assign_plan(actor, req.slug, req.plan_id, req.status, req.trial_days))

    @app.post("/api/admin/platform/subscriptions/cancel")
    def admin_cancel_subscription(req: SlugRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.cancel_subscription(actor, req.slug))

    @app.post("/api/admin/platform/invoices")
    def admin_create_invoice(req: InvoiceRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.create_invoice(actor, req.slug, req.period, amount_paise=req.amount_paise, due_on=req.due_on))

    @app.post("/api/admin/platform/payments")
    def admin_record_payment(req: PaymentRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.record_payment(
            actor, req.invoice_id, req.status, note=req.note, next_followup_on=req.next_followup_on, external_ref=req.external_ref, amount_paise=req.amount_paise))

    @app.post("/api/admin/categories")
    def admin_add_category(req: CategoryRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.add_category(actor, req.key, req.label))

    @app.post("/api/admin/master-treatments")
    def admin_add_master(req: MasterTreatmentRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.add_master(actor, req.category, req.name))

    @app.post("/api/admin/master-treatments/rename")
    def admin_rename_master(req: MasterRenameRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.rename_master(actor, req.category, req.name, req.new_name))

    @app.post("/api/admin/master-treatments/retire")
    def admin_retire_master(req: MasterTreatmentRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.retire_master(actor, req.category, req.name))

    @app.get("/api/admin/signups")
    def admin_signups(p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.signups.pending())

    @app.post("/api/admin/signups/{request_id}/approve")
    def admin_approve_signup(request_id: str, req: ApproveSignupRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        """Creates the clinic and its first owner. The temporary password is returned once and never logged."""
        return admin_call(p, lambda s, actor: s.signups.approve(actor, request_id, req.slug, req.category))

    @app.post("/api/admin/signups/{request_id}/reject")
    def admin_reject_signup(request_id: str, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.signups.reject(actor, request_id))

    @app.post("/api/admin/clinics")
    def admin_create_clinic(req: CreateClinicRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        """Onboard a clinic and its first owner. The owner's temporary password is returned once and never logged."""
        return admin_call(p, lambda s, actor: s.platform.create_clinic(
            actor, req.slug, req.name, req.category, req.owner_email, req.owner_name, timezone=req.timezone, currency=req.currency))

    @app.post("/api/admin/clinics/{slug}/category")
    def admin_set_category(slug: str, req: ClinicCategoryRequest, p: Principal = Depends(need("platform.admin", clinic=False))):
        return admin_call(p, lambda s, actor: s.platform.set_clinic_category(actor, slug, req.category))

    return app


app = create_app()
