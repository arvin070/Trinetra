"""TRINETRA local identity: accounts, password login, MFA, sessions and login protection (program Module 15,
M15.03), with ``LocalAuthAdapter`` - an ``AuthAdapter`` that plugs into the existing ``CaseGuard`` unchanged.

Hosts that bring their own identity provider keep doing so (``build_services(auth=...)``); this module is for
deployments without one and is what the Command Centre sign-in uses when enabled.

* **Passwords**: scrypt hashes (passwords.py); policy enforced at creation and change; a new account's first
  sign-in must change the administrator-set password.
* **Sessions**: 256-bit random bearer tokens (``trn_s_…``) stored only as SHA-256 hashes; idle timeout
  (default 30 min) and absolute lifetime (default 12 h); revoked by logout, password change, role change,
  disable, MFA reset or an administrator. Tokens travel in the ``Authorization`` header, never in cookies or
  URLs, so cross-site request forgery cannot ride on them.
* **MFA**: TOTP (RFC 6238) with replay protection. Roles in ``TRINETRA_MFA_REQUIRED_ROLES`` (default ADMIN,
  SUPERVISOR, LEGAL_OFFICER, AUDITOR) get a *restricted* session until they enrol; MFA secrets are sealed with
  the evidence keyring when one is configured.
* **Login protection**: generic failure message for unknown user / wrong password / locked account (same
  scrypt cost for each); account lockout after ``TRINETRA_LOGIN_MAX_FAILURES`` (default 5) for
  ``TRINETRA_LOGIN_LOCKOUT_MINUTES`` (15); per-client throttle of failed attempts; client addresses stored only
  as keyed hashes.
* **Audit**: every login success/failure, lockout, logout, session revocation, MFA enrolment/reset, password
  change and every user/role change goes to the HMAC audit journal (never the password, code or token).
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from dfap.ldrm_subsystem.integration.auth_adapter import AuthAdapter, DigitalSignature, UserContext
from dfap.trinetra.errors import (AuthenticationRequired, AuthorizationDenied, CapacityExceeded, NotFound,
                                  TrinetraError, ValidationFailed)
from dfap.trinetra.security import passwords as PW
from dfap.trinetra.security.crypto import Cipher, open_blob, seal
from dfap.trinetra.security.rbac import DESIGNATED_APPROVER_ROLES, ROLES, permissions_for

TOKEN_PREFIX = "trn_s_"
USERNAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789._-@")


class MfaRequired(TrinetraError, PermissionError):
    code, http_status, public_message = "MFA_REQUIRED", 401, "A multi-factor code is required"


class LoginFailed(AuthenticationRequired):
    code, public_message = "LOGIN_FAILED", "Invalid username, password or code, or the account is locked"


def _now():
    return datetime.now(timezone.utc)


def _iso(d):
    return d.isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class IdentityStore:
    def __init__(self, repository, audit, settings, *, cipher: Cipher | None = None, key: bytes | None = None):
        from dfap.trinetra.db import apply_migrations
        self.repository, self.audit, self.settings, self.cipher = repository, audit, settings, cipher
        apply_migrations(repository)
        base = key or getattr(settings, "audit_key", None) or secrets.token_bytes(32)
        self._hkey = hmac.new(base, b"trinetra-identity-v1", hashlib.sha256).digest()

    def _db(self):
        return self.repository.connection

    def keyed(self, value: str) -> str:
        return hmac.new(self._hkey, (value or "").lower().encode(), hashlib.sha256).hexdigest()[:32]

    # ------------------------------------------------------------------ users
    def _row(self, user_id=None, username=None):
        with self.repository.lock:
            if user_id:
                return self._db().execute("SELECT * FROM trinetra_users WHERE user_id=?", (user_id,)).fetchone()
            return self._db().execute("SELECT * FROM trinetra_users WHERE username=?", (username,)).fetchone()

    @staticmethod
    def public(row) -> dict:
        return {"user_id": row["user_id"], "username": row["username"], "display_name": row["display_name"],
                "role": row["role"], "status": row["status"], "mfa_enabled": bool(row["mfa_enabled"]),
                "must_change_password": bool(row["must_change_password"]),
                "locked": bool(row["locked_until"] and row["locked_until"] > _iso(_now())),
                "created_at": row["created_at"], "password_changed_at": row["password_changed_at"]}

    def create_user(self, actor: str, *, username: str, display_name: str, role: str, password: str,
                    must_change_password: bool = True) -> dict:
        username = (username or "").strip().lower()
        if not 3 <= len(username) <= 64 or not set(username) <= USERNAME_CHARS:
            raise ValidationFailed("username: 3-64 characters of a-z, 0-9, '.', '_', '-', '@'")
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {', '.join(ROLES)}")
        if not isinstance(display_name, str) or not 1 <= len(display_name.strip()) <= 120:
            raise ValidationFailed("display_name: 1-120 characters")
        problems = PW.password_problems(password, username, self.settings.password_min_length)
        if problems:
            raise ValidationFailed("Password rejected: " + ", ".join(problems))
        if self._row(username=username):
            raise ValidationFailed("username already exists")
        uid = f"usr-{uuid.uuid4().hex[:12]}"
        now = _iso(_now())
        with self.repository.transaction():
            self._db().execute(
                "INSERT INTO trinetra_users (user_id, username, display_name, role, status, password_hash, "
                "password_changed_at, must_change_password, created_at, created_by, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (uid, username, display_name.strip(), role, "ACTIVE", PW.hash_password(password), now,
                 int(bool(must_change_password)), now, actor, now))
        self.audit.log_event("USER_CREATED", "TRINETRAUser", uid, actor, {"role": role, "username_hash": self.keyed(username)})
        return self.public(self._row(uid))

    def _update(self, user_id, **cols):
        cols["updated_at"] = _iso(_now())
        sets = ", ".join(f"{k}=?" for k in cols)
        with self.repository.transaction():
            self._db().execute(f"UPDATE trinetra_users SET {sets} WHERE user_id=?", (*cols.values(), user_id))

    def list_users(self) -> list[dict]:
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_users ORDER BY username").fetchall()
        return [self.public(r) for r in rows]

    def get_user(self, user_id) -> dict:
        row = self._row(user_id)
        if row is None:
            raise NotFound("User not found")
        return self.public(row)

    def _active_admins(self) -> int:
        with self.repository.lock:
            return self._db().execute("SELECT COUNT(*) FROM trinetra_users WHERE role='ADMIN' AND status='ACTIVE'"
                                      ).fetchone()[0]

    def set_role(self, actor: str, user_id: str, role: str, reason: str) -> dict:
        row = self._existing(user_id)
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {', '.join(ROLES)}")
        if actor == user_id:
            raise AuthorizationDenied("Administrators cannot change their own role")
        if row["role"] == "ADMIN" and role != "ADMIN" and self._active_admins() <= 1:
            raise ValidationFailed("The last active administrator cannot be demoted")
        self._reason(reason)
        self._update(user_id, role=role)
        self.revoke_all(user_id, actor, "ROLE_CHANGED")
        self.audit.log_event("USER_ROLE_CHANGED", "TRINETRAUser", user_id, actor,
                             {"from": row["role"], "to": role, "reason": reason.strip()[:300]})
        return self.get_user(user_id)

    def set_status(self, actor: str, user_id: str, status: str, reason: str) -> dict:
        row = self._existing(user_id)
        if status not in {"ACTIVE", "DISABLED"}:
            raise ValidationFailed("status must be ACTIVE or DISABLED")
        if actor == user_id:
            raise AuthorizationDenied("Administrators cannot change their own status")
        if row["role"] == "ADMIN" and status == "DISABLED" and self._active_admins() <= 1:
            raise ValidationFailed("The last active administrator cannot be disabled")
        self._reason(reason)
        self._update(user_id, status=status)
        if status == "DISABLED":
            self.revoke_all(user_id, actor, "USER_DISABLED")
        self.audit.log_event(f"USER_{'ENABLED' if status == 'ACTIVE' else 'DISABLED'}", "TRINETRAUser", user_id,
                             actor, {"reason": reason.strip()[:300]})
        return self.get_user(user_id)

    def unlock(self, actor: str, user_id: str, reason: str) -> dict:
        self._existing(user_id)
        self._reason(reason)
        self._update(user_id, failed_logins=0, locked_until=None)
        self.audit.log_event("USER_UNLOCKED", "TRINETRAUser", user_id, actor, {"reason": reason.strip()[:300]})
        return self.get_user(user_id)

    def reset_mfa(self, actor: str, user_id: str, reason: str) -> dict:
        self._existing(user_id)
        self._reason(reason)
        self._update(user_id, mfa_secret=None, mfa_enabled=0, mfa_last_step=None)
        self.revoke_all(user_id, actor, "MFA_RESET")
        self.audit.log_event("AUTH_MFA_RESET", "TRINETRAUser", user_id, actor, {"reason": reason.strip()[:300]})
        return self.get_user(user_id)

    def admin_set_password(self, actor: str, user_id: str, password: str, reason: str) -> dict:
        row = self._existing(user_id)
        self._reason(reason)
        problems = PW.password_problems(password, row["username"], self.settings.password_min_length)
        if problems:
            raise ValidationFailed("Password rejected: " + ", ".join(problems))
        self._update(user_id, password_hash=PW.hash_password(password), password_changed_at=_iso(_now()),
                     must_change_password=1, failed_logins=0, locked_until=None)
        self.revoke_all(user_id, actor, "PASSWORD_RESET")
        self.audit.log_event("AUTH_PASSWORD_RESET", "TRINETRAUser", user_id, actor, {"reason": reason.strip()[:300]})
        return self.get_user(user_id)

    def _existing(self, user_id):
        row = self._row(user_id)
        if row is None:
            raise NotFound("User not found")
        return row

    @staticmethod
    def _reason(reason):
        if not isinstance(reason, str) or len(reason.strip()) < 5:
            raise ValidationFailed("A reason (5+ characters) is required")

    # ------------------------------------------------------------------ login
    def _throttled(self, client_hash) -> bool:
        since = _iso(_now() - timedelta(minutes=15))
        limit = max(20, self.settings.login_max_failures * 4)
        with self.repository.lock:
            n = self._db().execute("SELECT COUNT(*) FROM trinetra_login_attempts WHERE client_hash=? AND at>? AND "
                                   "outcome!='SUCCESS'", (client_hash, since)).fetchone()[0]
        return n >= limit

    def _attempt(self, username, client_hash, outcome):
        with self.repository.transaction():
            self._db().execute("INSERT INTO trinetra_login_attempts VALUES (?,?,?,?)",
                               (_iso(_now()), self.keyed(username), client_hash, outcome))

    def login(self, username: str, password: str, code: str | None = None, *, client: str = "") -> dict:
        username = (username or "").strip().lower()[:64]
        client_hash = self.keyed(client or "unknown")
        if self._throttled(client_hash):
            self.audit.log_security_violation("AUTH_LOGIN_THROTTLED", "anonymous", {"target_id": "LOGIN",
                                                                                    "client_hash": client_hash})
            raise CapacityExceeded("Too many failed sign-in attempts; try again later")
        row = self._row(username=username) if username else None
        now = _now()

        def fail(reason, user_id="anonymous"):
            self._attempt(username, client_hash, reason)
            self.audit.log_security_violation("AUTH_LOGIN_FAILED", user_id, {
                "target_id": user_id if user_id != "anonymous" else "LOGIN", "failure": reason,
                "username_hash": self.keyed(username), "client_hash": client_hash})
            raise LoginFailed()

        if row is None:
            PW.burn_time(password)
            fail("UNKNOWN_USER")
        if row["status"] != "ACTIVE":
            PW.burn_time(password)
            fail("ACCOUNT_DISABLED", row["user_id"])
        if row["locked_until"] and row["locked_until"] > _iso(now):
            PW.burn_time(password)
            fail("ACCOUNT_LOCKED", row["user_id"])
        ok, rehash = PW.verify_password(password or "", row["password_hash"])
        if not ok:
            failures = row["failed_logins"] + 1
            locked = None
            if failures >= self.settings.login_max_failures:
                locked = _iso(now + timedelta(minutes=self.settings.login_lockout_minutes))
                self.audit.log_security_violation("AUTH_ACCOUNT_LOCKED", row["user_id"], {
                    "target_id": row["user_id"], "failures": failures, "until": locked})
                failures = 0
            self._update(row["user_id"], failed_logins=failures, locked_until=locked)
            fail("BAD_PASSWORD", row["user_id"])
        if row["mfa_enabled"]:
            if not code:
                self._attempt(username, client_hash, "MFA_REQUIRED")
                raise MfaRequired()
            secret = self._mfa_secret(row)
            step = PW.verify_totp(secret, str(code).strip(), last_step=row["mfa_last_step"])
            if step is None:
                self._update(row["user_id"], failed_logins=row["failed_logins"] + 1)
                fail("BAD_MFA_CODE", row["user_id"])
            self._update(row["user_id"], mfa_last_step=step)
        updates = {"failed_logins": 0, "locked_until": None}
        if rehash:
            updates["password_hash"] = PW.hash_password(password)
        self._update(row["user_id"], **updates)
        restriction = None
        if row["must_change_password"]:
            restriction = "PASSWORD_CHANGE_REQUIRED"
        elif row["role"] in self.settings.mfa_required_roles and not row["mfa_enabled"]:
            restriction = "MFA_ENROLLMENT_REQUIRED"
        token, session = self._new_session(row["user_id"], restriction, client_hash)
        self._attempt(username, client_hash, "SUCCESS")
        self.audit.log_event("AUTH_LOGIN_SUCCEEDED", "TRINETRAUser", row["user_id"], row["user_id"],
                             {"session_id": session["session_id"], "mfa": bool(row["mfa_enabled"]),
                              "restriction": restriction, "client_hash": client_hash})
        return {"token": token, "session": session, "user": self.public(self._row(row["user_id"]))}

    # ------------------------------------------------------------------ sessions
    def _new_session(self, user_id, restriction, client_hash):
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        now = _now()
        sid = f"SES-{uuid.uuid4().hex[:16].upper()}"
        idle = now + timedelta(minutes=self.settings.session_idle_minutes)
        absolute = now + timedelta(hours=self.settings.session_absolute_hours)
        with self.repository.transaction():
            self._db().execute(
                "INSERT INTO trinetra_sessions (session_id, token_hash, user_id, scope, restriction, created_at, "
                "last_seen_at, idle_expires_at, absolute_expires_at, client_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sid, _sha(token), user_id, "RESTRICTED" if restriction else "FULL", restriction, _iso(now),
                 _iso(now), _iso(min(idle, absolute)), _iso(absolute), client_hash))
        return token, self.session(sid)

    def session(self, session_id) -> dict:
        with self.repository.lock:
            r = self._db().execute("SELECT * FROM trinetra_sessions WHERE session_id=?", (session_id,)).fetchone()
        if r is None:
            raise NotFound("Session not found")
        return {k: r[k] for k in ("session_id", "user_id", "scope", "restriction", "created_at", "last_seen_at",
                                  "idle_expires_at", "absolute_expires_at", "revoked_at", "revoked_reason")}

    def resolve(self, token: str, *, allow_restricted: bool = False):
        """(user row, session row) for a live session token, else None. Extends the idle timeout."""
        if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX) or len(token) > 200:
            return None
        with self.repository.lock:
            s = self._db().execute("SELECT * FROM trinetra_sessions WHERE token_hash=?", (_sha(token),)).fetchone()
        if s is None or s["revoked_at"]:
            return None
        now = _now()
        if s["idle_expires_at"] <= _iso(now) or s["absolute_expires_at"] <= _iso(now):
            return None
        if s["scope"] != "FULL" and not allow_restricted:
            return None
        u = self._row(s["user_id"])
        if u is None or u["status"] != "ACTIVE":
            return None
        if (now - datetime.fromisoformat(s["last_seen_at"])).total_seconds() > 30:
            idle = min(now + timedelta(minutes=self.settings.session_idle_minutes),
                       datetime.fromisoformat(s["absolute_expires_at"]))
            with self.repository.transaction():
                self._db().execute("UPDATE trinetra_sessions SET last_seen_at=?, idle_expires_at=? WHERE session_id=?",
                                   (_iso(now), _iso(idle), s["session_id"]))
        return u, s

    def revoke(self, session_id, actor, reason):
        with self.repository.transaction():
            n = self._db().execute("UPDATE trinetra_sessions SET revoked_at=?, revoked_reason=? WHERE session_id=? "
                                   "AND revoked_at IS NULL", (_iso(_now()), reason, session_id)).rowcount
        if n:
            self.audit.log_event("AUTH_SESSION_REVOKED", "TRINETRASession", session_id, actor, {"reason": reason})
        return n

    def revoke_all(self, user_id, actor, reason):
        with self.repository.transaction():
            n = self._db().execute("UPDATE trinetra_sessions SET revoked_at=?, revoked_reason=? WHERE user_id=? AND "
                                   "revoked_at IS NULL", (_iso(_now()), reason, user_id)).rowcount
        if n:
            self.audit.log_event("AUTH_SESSIONS_REVOKED", "TRINETRAUser", user_id, actor, {"reason": reason,
                                                                                         "sessions": n})
        return n

    def sessions_of(self, user_id) -> list[dict]:
        with self.repository.lock:
            ids = [r[0] for r in self._db().execute("SELECT session_id FROM trinetra_sessions WHERE user_id=? AND "
                                                     "revoked_at IS NULL ORDER BY created_at DESC LIMIT 50", (user_id,))]
        return [self.session(i) for i in ids]

    # ------------------------------------------------------------------ self service
    def change_password(self, user_row, session_row, current: str, new: str) -> dict:
        ok, _ = PW.verify_password(current or "", user_row["password_hash"])
        if not ok:
            self.audit.log_security_violation("AUTH_PASSWORD_CHANGE_FAILED", user_row["user_id"],
                                              {"target_id": user_row["user_id"]})
            raise AuthorizationDenied("Current password is incorrect")
        problems = PW.password_problems(new, user_row["username"], self.settings.password_min_length)
        if PW.verify_password(new or "", user_row["password_hash"])[0]:
            problems.append("PASSWORD_UNCHANGED")
        if problems:
            raise ValidationFailed("Password rejected: " + ", ".join(problems))
        self._update(user_row["user_id"], password_hash=PW.hash_password(new), password_changed_at=_iso(_now()),
                     must_change_password=0)
        self.revoke_all(user_row["user_id"], user_row["user_id"], "PASSWORD_CHANGED")
        self.audit.log_event("AUTH_PASSWORD_CHANGED", "TRINETRAUser", user_row["user_id"], user_row["user_id"], {})
        return {"changed": True, "note": "All sessions were signed out; sign in again with the new password."}

    def _mfa_secret(self, row) -> str:
        raw = row["mfa_secret"] or ""
        if raw.startswith("sealed:"):
            import base64
            return open_blob(self.cipher, base64.b64decode(raw[7:]), f"mfa|{row['user_id']}").decode()
        return raw

    def _store_secret(self, user_id, secret) -> str:
        if self.cipher is None:
            return secret
        import base64
        return "sealed:" + base64.b64encode(seal(self.cipher, secret.encode(), f"mfa|{user_id}")).decode()

    def begin_mfa(self, user_row) -> dict:
        if user_row["mfa_enabled"]:
            raise ValidationFailed("MFA is already enabled; an administrator can reset it")
        secret = PW.new_totp_secret()
        self._update(user_row["user_id"], mfa_secret=self._store_secret(user_row["user_id"], secret),
                     mfa_enabled=0, mfa_last_step=None)
        return {"secret": secret, "otpauth_uri": PW.provisioning_uri(secret, user_row["username"]),
                "note": "Add this to an authenticator app, then confirm with a current code. It is shown once."}

    def confirm_mfa(self, user_row, code: str) -> dict:
        row = self._row(user_row["user_id"])
        if row["mfa_enabled"] or not row["mfa_secret"]:
            raise ValidationFailed("Start MFA enrolment first")
        step = PW.verify_totp(self._mfa_secret(row), str(code or "").strip())
        if step is None:
            raise ValidationFailed("The code is not valid")
        self._update(row["user_id"], mfa_enabled=1, mfa_last_step=step)
        self.revoke_all(row["user_id"], row["user_id"], "MFA_ENROLLED")
        self.audit.log_event("AUTH_MFA_ENROLLED", "TRINETRAUser", row["user_id"], row["user_id"], {})
        return {"mfa_enabled": True, "note": "Sign in again with your password and a code."}

    def purge(self, *, attempts_days: int = 30, sessions_days: int = 30) -> dict:
        """Data minimization: drop old login attempts and long-dead session rows."""
        a = _iso(_now() - timedelta(days=attempts_days))
        s = _iso(_now() - timedelta(days=sessions_days))
        with self.repository.transaction():
            na = self._db().execute("DELETE FROM trinetra_login_attempts WHERE at<?", (a,)).rowcount
            ns = self._db().execute("DELETE FROM trinetra_sessions WHERE absolute_expires_at<?", (s,)).rowcount
        return {"login_attempts_removed": na, "sessions_removed": ns}


class LocalAuthAdapter(AuthAdapter):
    """AuthAdapter backed by IdentityStore sessions and the RBAC matrix."""

    def __init__(self, store: IdentityStore, *, signing_key: bytes | None = None):
        self.store = store
        base = signing_key or getattr(store.settings, "audit_key", None) or secrets.token_bytes(32)
        self._sign_key = hmac.new(base, b"trinetra-attestation-v1", hashlib.sha256).digest()

    def _context(self, row) -> UserContext:
        return UserContext(user_id=row["user_id"], username=row["username"], role=row["role"],
                           permissions=set(permissions_for(row["role"])), is_human=True,
                           designated_approver=row["role"] in DESIGNATED_APPROVER_ROLES)

    def authenticate(self, credential):
        found = self.store.resolve(credential)
        return self._context(found[0]) if found else None

    def get_user_by_id(self, user_id):
        row = self.store._row(user_id)
        return self._context(row) if row is not None and row["status"] == "ACTIVE" else None

    def verify_permission(self, user_id, permission):
        user = self.get_user_by_id(user_id)
        return bool(user and permission in user.permissions)

    def verify_legal_authority_role(self, user_id):
        user = self.get_user_by_id(user_id)
        return bool(user and user.designated_approver)

    def sign_hash(self, user_id, payload_hash):
        sig = hmac.new(self._sign_key, f"{user_id}:{payload_hash}".encode(), hashlib.sha256).hexdigest()
        return DigitalSignature("HMAC-SHA256-SERVER-ATTESTATION", sig, user_id, payload_hash)

    def verify_signature(self, signature):
        expected = hmac.new(self._sign_key, f"{signature.signer_id}:{signature.signed_hash}".encode(),
                            hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature.signature_hex)


__all__ = ["IdentityStore", "LocalAuthAdapter", "MfaRequired", "LoginFailed", "TOKEN_PREFIX"]
