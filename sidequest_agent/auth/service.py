"""Authentication: email + password login, server-side sessions, lockout, clinic context.

Design points
  * The session token exists only in the user's cookie; the database stores sha256(token), so a leaked database cannot
    be replayed as sessions.
  * Failures are indistinguishable (unknown email, wrong password, disabled account, locked account all answer alike),
    and an unknown email costs the same time as a wrong password.
  * Identity and clinic come from the session on every request: role and membership are re-read each time, so a
    disabled user or a changed role takes effect immediately.
  * A platform administrator has no clinic context; a clinic member always has exactly one active clinic per session.
"""
import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from shared.retainiq_data import db
from sidequest_agent.auth import passwords
from sidequest_agent.auth.permissions import PLATFORM, role_permissions
from sidequest_agent.ratelimit import SlidingWindowLimiter

SESSION_TTL = timedelta(hours=12)       # absolute lifetime
IDLE_TTL = timedelta(hours=2)
TOUCH_EVERY = timedelta(seconds=60)
MAX_FAILURES, LOCK_FOR = 5, timedelta(minutes=15)
GENERIC_FAILURE = "Invalid email or password. After 5 failed attempts an account is locked for 15 minutes."


class AuthError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


@dataclass(frozen=True)
class Principal:
    """Who is calling and in which clinic. Built by the server from the session; never from request fields."""
    role: str                                    # staff | clinician | admin | owner | platform_admin | demo
    permissions: frozenset
    user_id: str | None = None
    email: str | None = None
    name: str | None = None
    org_id: str | None = None
    slug: str | None = None
    clinic_name: str | None = None
    session_id: str | None = None
    csrf: str | None = None
    must_change_password: bool = False
    needs_clinic: bool = False
    memberships: tuple = field(default_factory=tuple)      # ({"slug", "name", "role"}, ...)
    via: str = "session"                                    # session | demo_code
    label: str = ""                                         # demo codes: a non-reversible label for the audit trail

    @property
    def actor(self) -> str:
        return f"user:{self.user_id}" if self.user_id else f"web:{self.label}"

    @property
    def admin_actor(self) -> str:
        """Who to name in the platform audit trail."""
        return f"admin:{self.email or self.label}"

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AuthService:
    def __init__(self, dsn: str, *, clock: Callable[[], datetime] | None = None, scrypt_n: int | None = None,
                 ip_limit: int = 30, email_limit: int = 10, window_s: float = 600.0):
        self.dsn = str(dsn)
        self._now = clock or (lambda: datetime.now(timezone.utc))
        self.scrypt_n = scrypt_n
        self.ip_limiter = SlidingWindowLimiter(ip_limit, window_s)
        self.email_limiter = SlidingWindowLimiter(email_limit, window_s)

    # ---- plumbing --------------------------------------------------------------------------------------------
    def _connect(self) -> db.Conn:
        return db.connect(self.dsn)

    def hash(self, password: str) -> str:
        return passwords.hash_password(password, self.scrypt_n)

    def _memberships(self, c, user_id: str) -> list[dict]:
        return [{"org_id": oid, "slug": slug, "name": name, "role": role} for oid, slug, name, role in c.execute(
            "SELECT o.id, o.slug, o.name, m.role FROM organization_members m JOIN organizations o ON o.id = m.organization_id "
            "WHERE m.user_id = ? AND m.status = 'active' AND o.status = 'active' ORDER BY o.name", (user_id,))]

    # ---- login / logout -----------------------------------------------------------------------------------------
    def login(self, email: str, password: str, *, ip: str = "", user_agent: str = "") -> tuple[str, Principal]:
        email = (email or "").strip().lower()
        if not email or len(email) > 254 or not isinstance(password, str) or not password or len(password) > passwords.MAX_LENGTH:
            raise AuthError(401, GENERIC_FAILURE)
        if not self.ip_limiter.allow(ip or "unknown") or not self.email_limiter.allow(email):
            raise AuthError(429, "Too many sign-in attempts. Please wait a few minutes and try again.")
        c = self._connect()
        try:
            row = c.execute("SELECT u.id, u.status, cr.password_hash, cr.failed_attempts, cr.locked_until FROM users u "
                            "JOIN user_credentials cr ON cr.user_id = u.id WHERE u.email = ?", (email,)).fetchone()
            now = self._now()
            if row is None:
                passwords.burn_time(password)
                self._record(c, email, ip, False)
                raise AuthError(401, GENERIC_FAILURE)
            user_id, status, pw_hash, failed, locked_until = row
            locked = locked_until is not None and _parse(locked_until) > now
            ok = passwords.verify_password(password, pw_hash)          # always verified, locked or not: same timing
            if status != "active" or locked or not ok:
                if status == "active" and not locked and not ok:
                    # One atomic statement: parallel wrong guesses cannot overwrite each other's count and dodge the lockout.
                    c.execute("UPDATE user_credentials SET "
                              "failed_attempts = CASE WHEN failed_attempts + 1 >= ? THEN 0 ELSE failed_attempts + 1 END, "
                              "locked_until = CASE WHEN failed_attempts + 1 >= ? THEN ? ELSE locked_until END WHERE user_id = ?",
                              (MAX_FAILURES, MAX_FAILURES, _iso(now + LOCK_FOR), user_id))
                self._record(c, email, ip, False)
                raise AuthError(401, GENERIC_FAILURE)
            c.execute("UPDATE user_credentials SET failed_attempts = 0, locked_until = NULL WHERE user_id = ?", (user_id,))
            c.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_iso(now), user_id))
            self._record(c, email, ip, True)
            is_platform = c.execute("SELECT 1 FROM platform_admins WHERE user_id = ?", (user_id,)).fetchone() is not None
            members = [] if is_platform else self._memberships(c, user_id)
            if not is_platform and not members:
                raise AuthError(403, "Your account has no active clinic access. Please contact your clinic administrator.")
            org = members[0]["org_id"] if len(members) == 1 else None
            token = secrets.token_urlsafe(32)
            c.execute("INSERT INTO user_sessions (id, user_id, organization_id, csrf_token, created_at, last_seen_at, expires_at, ip, user_agent) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (hash_token(token), user_id, org, secrets.token_urlsafe(24), _iso(now), _iso(now),
                                                              _iso(now + SESSION_TTL), (ip or "")[:64], (user_agent or "")[:200]))
            principal = self.resolve(token, touch=False)
            return token, principal
        finally:
            c.close()

    def _record(self, c, email: str, ip: str, ok: bool) -> None:
        c.execute("INSERT INTO login_attempts (email, ip, succeeded, at) VALUES (?, ?, ?, ?)", (email, (ip or "")[:64], int(ok), _iso(self._now())))

    def logout(self, session_id: str) -> None:
        c = self._connect()
        try:
            c.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (_iso(self._now()), session_id))
        finally:
            c.close()

    def revoke_user_sessions(self, user_id: str, *, except_session: str | None = None, c=None) -> int:
        own = c is None
        c = c or self._connect()
        try:
            return c.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL AND id != ?",
                             (_iso(self._now()), user_id, except_session or "")).rowcount
        finally:
            if own:
                c.close()

    # ---- resolving a request ------------------------------------------------------------------------------------
    def resolve(self, token: str | None, *, touch: bool = True) -> Principal | None:
        """The principal behind a session token, or None. Everything is re-read from the database on every call."""
        if not token:
            return None
        sid, now = hash_token(token), self._now()
        c = self._connect()
        try:
            row = c.execute(
                "SELECT s.user_id, s.organization_id, s.csrf_token, s.last_seen_at, s.expires_at, s.revoked_at, u.email, u.full_name, u.status, "
                "COALESCE(cr.must_change_password, 0) FROM user_sessions s JOIN users u ON u.id = s.user_id "
                "LEFT JOIN user_credentials cr ON cr.user_id = u.id WHERE s.id = ?", (sid,)).fetchone()
            if row is None:
                return None
            user_id, org_id, csrf, last_seen, expires, revoked, email, name, status, must_change = row
            if revoked or status != "active" or _parse(expires) <= now or now - _parse(last_seen) > IDLE_TTL:
                return None
            if touch and now - _parse(last_seen) > TOUCH_EVERY:
                c.execute("UPDATE user_sessions SET last_seen_at = ? WHERE id = ?", (_iso(now), sid))
            common = dict(user_id=user_id, email=email, name=name, session_id=sid, csrf=csrf, must_change_password=bool(must_change))
            if c.execute("SELECT 1 FROM platform_admins WHERE user_id = ?", (user_id,)).fetchone():
                return Principal(role=PLATFORM, permissions=role_permissions(PLATFORM), **common)
            members = self._memberships(c, user_id)
            active = next((m for m in members if m["org_id"] == org_id), None)
            memberships = tuple({"slug": m["slug"], "name": m["name"], "role": m["role"]} for m in members)
            if active is None:   # no clinic chosen yet, or the membership was removed since
                return Principal(role="none", permissions=frozenset(), needs_clinic=bool(members), memberships=memberships, **common)
            return Principal(role=active["role"], permissions=role_permissions(active["role"]), org_id=org_id, slug=active["slug"],
                             clinic_name=active["name"], memberships=memberships, **common)
        finally:
            c.close()

    def switch_clinic(self, principal: Principal, slug: str) -> None:
        c = self._connect()
        try:
            target = next((m for m in self._memberships(c, principal.user_id) if m["slug"] == slug), None)
            if target is None:   # one answer for "no such clinic" and "not yours"
                raise AuthError(403, "You do not have access to that clinic.")
            c.execute("UPDATE user_sessions SET organization_id = ? WHERE id = ?", (target["org_id"], principal.session_id))
        finally:
            c.close()

    # ---- passwords ----------------------------------------------------------------------------------------------
    def change_password(self, principal: Principal, current: str, new: str) -> None:
        c = self._connect()
        try:
            row = c.execute("SELECT password_hash FROM user_credentials WHERE user_id = ?", (principal.user_id,)).fetchone()
            if row is None or not passwords.verify_password(current or "", row[0]):
                raise AuthError(403, "The current password is not correct.")
            if (problem := passwords.check_policy(new, email=principal.email or "")):
                raise AuthError(422, problem)
            if passwords.verify_password(new, row[0]):
                raise AuthError(422, "Choose a password you have not used before.")
            self.set_password(c, principal.user_id, new, must_change=False)
            self.revoke_user_sessions(principal.user_id, except_session=principal.session_id, c=c)   # other devices sign out
        finally:
            c.close()

    def set_password(self, c, user_id: str, password: str, *, must_change: bool) -> None:
        h = self.hash(password)
        c.execute("INSERT INTO user_credentials (user_id, password_hash, must_change_password, failed_attempts, locked_until, password_changed_at) "
                  "VALUES (?, ?, ?, 0, NULL, ?) ON CONFLICT(user_id) DO UPDATE SET password_hash = excluded.password_hash, "
                  "must_change_password = excluded.must_change_password, failed_attempts = 0, locked_until = NULL, "
                  "password_changed_at = excluded.password_changed_at", (user_id, h, int(must_change), _iso(self._now())))
