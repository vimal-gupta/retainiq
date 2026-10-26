"""User management inside a clinic, plus platform-level bootstrap (used by the admin command).

Rules
  * only roles with `users.manage` (admin, owner) may manage people, and never a role above their own power: an admin
    cannot create, change or disable an owner
  * nobody changes their own role, disables themselves or resets their own password here (use "change password")
  * a clinic always keeps at least one active owner
  * a password reset is refused for anyone who also belongs to another clinic: otherwise one clinic's admin could take
    over that person's access to the other clinics
  * temporary passwords are shown once, force a change at first sign-in and sign the person out everywhere
"""
import json
import re
import uuid

from shared.retainiq_data import db
from sidequest_agent.auth import passwords
from sidequest_agent.auth.permissions import ROLES, manageable_roles
from sidequest_agent.auth.service import AuthError, AuthService, Principal

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


class UserService:
    def __init__(self, auth: AuthService):
        self.auth = auth

    # ---- helpers ------------------------------------------------------------------------------------------------
    def _require(self, p: Principal) -> set[str]:
        if not p.user_id or not p.org_id or not p.can("users.manage"):
            raise AuthError(403, "You do not have permission to manage users.")
        return manageable_roles(p.role)

    def _audit(self, c, p: Principal, action: str, target: str, meta: dict) -> None:
        c.execute("INSERT INTO audit_logs (id, organization_id, user_id, action, entity_type, entity_id, metadata_json) VALUES (?, ?, ?, ?, 'user', ?, ?)",
                  (str(uuid.uuid4()), p.org_id, p.user_id, action, target, json.dumps(meta)))

    @staticmethod
    def _member(c, org: str, user_id: str):
        return c.execute("SELECT u.id, u.email, u.full_name, m.role, m.status FROM organization_members m JOIN users u ON u.id = m.user_id "
                         "WHERE m.organization_id = ? AND m.user_id = ?", (org, user_id)).fetchone()

    @staticmethod
    def _active_owners(c, org: str) -> int:
        return c.execute("SELECT COUNT(*) FROM organization_members m JOIN users u ON u.id = m.user_id WHERE m.organization_id = ? "
                         "AND m.role = 'owner' AND m.status = 'active' AND u.status = 'active'", (org,)).fetchone()[0]

    def _tx(self, fn, lock: str = "platform"):
        """One transaction, serialised on `lock` (a clinic id for team changes, so 'keep one owner' cannot be raced; 'platform'
        for account creation, which is global because an email is unique across clinics)."""
        c = self.auth._connect()
        try:
            c.execute("BEGIN")
            db.lock(c, lock)
            out = fn(c)
            c.execute("COMMIT")
            return out
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    # ---- queries ------------------------------------------------------------------------------------------------
    def list_users(self, p: Principal) -> list[dict]:
        self._require(p)
        c = self.auth._connect()
        try:
            return [{"user_id": i, "email": e, "name": n, "role": r, "status": s, "last_login_at": ll, "must_change_password": bool(mc),
                     "you": i == p.user_id}
                    for i, e, n, r, s, ll, mc in c.execute(
                        "SELECT u.id, u.email, u.full_name, m.role, m.status, u.last_login_at, COALESCE(cr.must_change_password, 0) "
                        "FROM organization_members m JOIN users u ON u.id = m.user_id LEFT JOIN user_credentials cr ON cr.user_id = u.id "
                        "WHERE m.organization_id = ? ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 WHEN 'clinician' THEN 2 ELSE 3 END, "
                        "lower(u.full_name)", (p.org_id,))]
        finally:
            c.close()

    # ---- commands -----------------------------------------------------------------------------------------------
    def create_user(self, p: Principal, email: str, full_name: str, role: str) -> dict:
        allowed = self._require(p)
        email, full_name = (email or "").strip().lower(), " ".join((full_name or "").split())
        if not EMAIL_RE.match(email) or len(email) > 254:
            raise AuthError(422, "Enter a valid email address.")
        if not 2 <= len(full_name) <= 100:
            raise AuthError(422, "Enter the person's full name.")
        if role not in ROLES or role not in allowed:
            raise AuthError(403, f"You cannot give the role '{role}'.")

        def op(c):
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            temp = None
            if row is None:
                uid, temp = str(uuid.uuid4()), passwords.temporary_password()
                c.execute("INSERT INTO users (id, email, full_name) VALUES (?, ?, ?)", (uid, email, full_name))
                self.auth.set_password(c, uid, temp, must_change=True)
            else:
                uid = row[0]
                if self._member(c, p.org_id, uid):
                    raise AuthError(409, "That person is already on this clinic's team.")
            try:
                c.execute("INSERT INTO organization_members (organization_id, user_id, role, status) VALUES (?, ?, ?, 'active')", (p.org_id, uid, role))
            except db.IntegrityError as e:
                raise AuthError(409, "That email cannot be added to a clinic.") from e
            self._audit(c, p, "user.created", uid, {"email": email, "role": role, "existing_account": temp is None})
            return {"user_id": uid, "email": email, "role": role, "temp_password": temp, "existing_account": temp is None}
        return self._tx(op)          # global lock: the email may be new, and emails are unique across clinics

    def change_role(self, p: Principal, user_id: str, role: str) -> dict:
        allowed = self._require(p)
        if role not in ROLES or role not in allowed:
            raise AuthError(403, f"You cannot give the role '{role}'.")
        if user_id == p.user_id:
            raise AuthError(403, "You cannot change your own role.")

        def op(c):
            m = self._member(c, p.org_id, user_id)
            if m is None:
                raise AuthError(404, "Person not found in this clinic.")
            if m[3] not in allowed:
                raise AuthError(403, "You cannot change an owner's role.")
            if m[3] == "owner" and role != "owner" and m[4] == "active" and self._active_owners(c, p.org_id) <= 1:
                raise AuthError(409, "A clinic must keep at least one active owner.")
            if m[3] == role:
                raise AuthError(409, f"They are already {role}.")
            c.execute("UPDATE organization_members SET role = ? WHERE organization_id = ? AND user_id = ?", (role, p.org_id, user_id))
            self._audit(c, p, "user.role_changed", user_id, {"from": m[3], "to": role})
            return {"user_id": user_id, "role": role}
        return self._tx(op, p.org_id)

    def set_active(self, p: Principal, user_id: str, active: bool) -> dict:
        allowed = self._require(p)
        if user_id == p.user_id:
            raise AuthError(403, "You cannot disable yourself.")

        def op(c):
            m = self._member(c, p.org_id, user_id)
            if m is None:
                raise AuthError(404, "Person not found in this clinic.")
            if m[3] not in allowed:
                raise AuthError(403, "You cannot change an owner's access.")
            status = "active" if active else "disabled"
            if m[4] == status:
                raise AuthError(409, f"They are already {status}.")
            if not active and m[3] == "owner" and m[4] == "active" and self._active_owners(c, p.org_id) <= 1:
                raise AuthError(409, "A clinic must keep at least one active owner.")
            c.execute("UPDATE organization_members SET status = ? WHERE organization_id = ? AND user_id = ?", (status, p.org_id, user_id))
            if not active:   # sessions in this clinic stop working at once (resolve re-checks membership); drop them anyway
                c.execute("UPDATE user_sessions SET revoked_at = rq_now() WHERE user_id = ? AND organization_id = ? AND revoked_at IS NULL",
                          (user_id, p.org_id))
            self._audit(c, p, "user.disabled" if not active else "user.enabled", user_id, {"role": m[3]})
            return {"user_id": user_id, "status": status}
        return self._tx(op, p.org_id)

    def reset_password(self, p: Principal, user_id: str) -> dict:
        allowed = self._require(p)
        if user_id == p.user_id:
            raise AuthError(403, "Use \"change password\" for your own account.")

        def op(c):
            m = self._member(c, p.org_id, user_id)
            if m is None:
                raise AuthError(404, "Person not found in this clinic.")
            if m[3] not in allowed:
                raise AuthError(403, "You cannot reset an owner's password.")
            (clinics,) = c.execute("SELECT COUNT(*) FROM organization_members WHERE user_id = ?", (user_id,)).fetchone()
            if clinics > 1:
                raise AuthError(403, "This person also belongs to other clinics, so their password can only be changed by themselves.")
            temp = passwords.temporary_password()
            self.auth.set_password(c, user_id, temp, must_change=True)
            self.auth.revoke_user_sessions(user_id, c=c)
            self._audit(c, p, "user.password_reset", user_id, {})
            return {"user_id": user_id, "temp_password": temp}
        return self._tx(op, p.org_id)

    # ---- platform bootstrap (admin command; no principal) -----------------------------------------------------------------
    # These only ever CREATE. They never reset an existing password or change an existing role: that is `set-password`
    # (and the Team page), so running a create command twice cannot lock anyone out.
    @staticmethod
    def _has_password(c, user_id: str) -> bool:
        return c.execute("SELECT 1 FROM user_credentials WHERE user_id = ?", (user_id,)).fetchone() is not None

    def add_clinic_user(self, c, slug: str, email: str, full_name: str, role: str, password: str | None = None) -> dict:
        """Create (or add to a clinic) one person inside the caller's transaction. Never resets an existing password."""
        email, full_name = email.strip().lower(), " ".join((full_name or "").split())
        if not EMAIL_RE.match(email) or len(email) > 254 or role not in ROLES:
            raise ValueError("invalid email or role")
        if not 2 <= len(full_name) <= 100:
            raise ValueError("enter the person's full name (2-100 characters)")
        org = c.execute("SELECT id FROM organizations WHERE slug = ?", (slug,)).fetchone()
        if org is None:
            raise ValueError(f"unknown clinic {slug!r}")
        row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        uid = row[0] if row else str(uuid.uuid4())
        member = c.execute("SELECT role, status FROM organization_members WHERE organization_id = ? AND user_id = ?", (org[0], uid)).fetchone()
        if member:
            raise ValueError(f"{email} is already on {slug}'s team as {member[0]} ({member[1]}). To change the role use the Team page; "
                             "to reset the password use set-password.")
        temp = None
        if row is None or not self._has_password(c, uid):     # an existing account with a password keeps it
            temp = password or passwords.temporary_password()
            if (problem := passwords.check_policy(temp, email=email)):
                raise ValueError(problem)
        if row is None:
            c.execute("INSERT INTO users (id, email, full_name) VALUES (?, ?, ?)", (uid, email, full_name))
        try:
            c.execute("INSERT INTO organization_members (organization_id, user_id, role, status) VALUES (?, ?, ?, 'active')", (org[0], uid, role))
        except db.IntegrityError as e:
            raise ValueError(f"cannot add that user: {e}") from e
        if temp is not None:
            self.auth.set_password(c, uid, temp, must_change=True)
        return {"user_id": uid, "email": email, "temp_password": temp, "existing_account": row is not None}

    def bootstrap_clinic_user(self, slug: str, email: str, full_name: str, role: str, password: str | None = None) -> dict:
        return self._tx(lambda c: self.add_clinic_user(c, slug, email, full_name, role, password))

    def bootstrap_platform_admin(self, email: str, full_name: str, password: str | None = None) -> dict:
        email = email.strip().lower()
        if not EMAIL_RE.match(email):
            raise ValueError("invalid email")

        def op(c):
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            uid = row[0] if row else str(uuid.uuid4())
            if row and c.execute("SELECT 1 FROM platform_admins WHERE user_id = ?", (uid,)).fetchone():
                raise ValueError(f"{email} is already a platform administrator. To reset the password use set-password.")
            temp = None
            if row is None or not self._has_password(c, uid):
                temp = password or passwords.temporary_password()
                if (problem := passwords.check_policy(temp, email=email)):
                    raise ValueError(problem)
            if row is None:
                c.execute("INSERT INTO users (id, email, full_name) VALUES (?, ?, ?)", (uid, email, full_name))
            c.execute("INSERT INTO platform_admins (user_id) VALUES (?)", (uid,))
            if temp is not None:
                self.auth.set_password(c, uid, temp, must_change=True)
            return {"user_id": uid, "email": email, "temp_password": temp, "existing_account": row is not None}
        try:
            return self._tx(op)
        except db.IntegrityError as e:
            raise ValueError(f"cannot make that user a platform administrator: {e}") from e

    def set_password_for(self, email: str, password: str | None = None) -> dict:
        email = email.strip().lower()

        def op(c):
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row is None:
                raise ValueError(f"no user with email {email!r}")
            temp = password or passwords.temporary_password()
            if (problem := passwords.check_policy(temp, email=email)):
                raise ValueError(problem)
            self.auth.set_password(c, row[0], temp, must_change=True)
            self.auth.revoke_user_sessions(row[0], c=c)
            return {"user_id": row[0], "email": email, "temp_password": temp}
        return self._tx(op)
