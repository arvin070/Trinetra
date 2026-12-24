"""Security service: identity self-service and administration, security posture, privacy maintenance
(program Module 15). Mounted by ``create_app(security=...)``.
"""
from __future__ import annotations

from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied
from dfap.trinetra.security.rbac import matrix


class SecurityService:
    def __init__(self, engine, *, identity=None, cipher=None, orchestration=None, assistant=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.settings = engine.settings
        self.identity, self.cipher, self.orc, self.assistant = identity, cipher, orchestration, assistant

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ helpers
    def _local(self):
        if self.identity is None:
            raise AuthorizationDenied("Local sign-in is not enabled on this deployment")
        return self.identity

    def _self(self, credential, allow_restricted=True):
        found = self._local().resolve(credential, allow_restricted=allow_restricted)
        if not found:
            raise AuthenticationRequired()
        return found

    def _require(self, credential, permission):
        user = self.guard.authenticate(credential)
        if permission not in user.permissions:
            self.audit.log_security_violation("SECURITY_ADMIN_DENIED", user.user_id,
                                              {"target_id": "SECURITY", "permission": permission})
            raise AuthorizationDenied()
        return user

    # ------------------------------------------------------------------ sign-in
    def login(self, *, username, password, code=None, client="") -> dict:
        return self._local().login(username, password, code, client=client)

    def logout(self, *, credential) -> dict:
        u, s = self._self(credential)
        self.identity.revoke(s["session_id"], u["user_id"], "LOGOUT")
        self.audit.log_event("AUTH_LOGOUT", "TRINETRAUser", u["user_id"], u["user_id"], {"session_id": s["session_id"]})
        return {"signed_out": True}

    def session(self, *, credential) -> dict:
        u, s = self._self(credential)
        return {"user": self.identity.public(u), "session": self.identity.session(s["session_id"])}

    def change_password(self, *, credential, current, new) -> dict:
        u, s = self._self(credential)
        return self.identity.change_password(u, s, current, new)

    def mfa_begin(self, *, credential) -> dict:
        u, _ = self._self(credential)
        return self.identity.begin_mfa(u)

    def mfa_confirm(self, *, credential, code) -> dict:
        u, _ = self._self(credential)
        return self.identity.confirm_mfa(u, code)

    # ------------------------------------------------------------------ administration (MANAGE_USERS)
    def users(self, *, credential) -> list[dict]:
        self._require(credential, "MANAGE_USERS")
        return self._local().list_users()

    def create_user(self, *, credential, **kw) -> dict:
        a = self._require(credential, "MANAGE_USERS")
        return self._local().create_user(a.user_id, **kw)

    def admin(self, *, credential, user_id, action, body) -> dict:
        a = self._require(credential, "MANAGE_USERS")
        ident, reason = self._local(), str(body.get("reason") or "")
        if action == "role":
            return ident.set_role(a.user_id, user_id, str(body.get("role") or ""), reason)
        if action == "status":
            return ident.set_status(a.user_id, user_id, str(body.get("status") or ""), reason)
        if action == "unlock":
            return ident.unlock(a.user_id, user_id, reason)
        if action == "reset-mfa":
            return ident.reset_mfa(a.user_id, user_id, reason)
        if action == "password":
            return ident.admin_set_password(a.user_id, user_id, str(body.get("password") or ""), reason)
        if action == "revoke-sessions":
            ident._existing(user_id)
            ident._reason(reason)
            return {"revoked": ident.revoke_all(user_id, a.user_id, "ADMIN: " + reason.strip()[:200])}
        from dfap.trinetra.errors import NotFound
        raise NotFound("Unknown action")

    def user_sessions(self, *, credential, user_id) -> list[dict]:
        self._require(credential, "MANAGE_USERS")
        self._local()._existing(user_id)
        return self.identity.sessions_of(user_id)

    # ------------------------------------------------------------------ posture, RBAC, privacy
    def rbac(self, *, credential) -> dict:
        self.guard.authenticate(credential)
        return {"matrix": matrix(), "note": "Permissions say what a role may do; case assignment says where."}

    def posture(self, *, credential) -> dict:
        self._require(credential, "SYSTEM_AUDIT")
        return posture_report(self)

    def privacy(self, *, credential) -> dict:
        self._require(credential, "SYSTEM_AUDIT")
        from dfap.trinetra.security.privacy import inventory
        return inventory(self)

    def maintenance(self, *, credential) -> dict:
        a = self._require(credential, "MANAGE_USERS")
        from dfap.trinetra.security.privacy import run_maintenance
        out = run_maintenance(self)
        self.audit.log_event("PRIVACY_MAINTENANCE_RUN", "TRINETRASecurity", "SYSTEM", a.user_id, out)
        return out


def posture_report(svc) -> dict:
    s, db = svc.settings, svc._db()
    with svc.repository.lock:
        total = db.execute("SELECT COUNT(*) FROM trinetra_evidence").fetchone()[0]
        sealed = db.execute("SELECT COUNT(*) FROM trinetra_evidence WHERE substr(raw,1,7)=?",
                            (b"TRNENC1",)).fetchone()[0]
        users = db.execute("SELECT role, mfa_enabled, status FROM trinetra_users").fetchall()
    gaps = [dict(role=u["role"]) for u in users
            if u["status"] == "ACTIVE" and u["role"] in s.mfa_required_roles and not u["mfa_enabled"]]
    models = getattr(getattr(svc.orc, "models", None), "describe", lambda: [])()
    checks = [
        ("ENCRYPTION_AT_REST", svc.cipher is not None, "evidence keyring configured" if svc.cipher else
         "no TRINETRA_EVIDENCE_KEYS / _KEY_FILE: originals are stored unencrypted (rely on disk encryption)"),
        ("ALL_EVIDENCE_SEALED", total == sealed, f"{sealed} of {total} evidence originals sealed"),
        ("HTTPS_REQUIRED", s.require_https, "TRINETRA_REQUIRE_HTTPS" + ("" if s.require_https else " is off")),
        ("LOCAL_IDENTITY", svc.identity is not None, "local sign-in enabled" if svc.identity else
         "identity supplied by the host adapter"),
        ("MFA_COVERAGE", not gaps, f"{len(gaps)} active account(s) in MFA-required roles without MFA"),
        ("AUDIT_CHAIN_VALID", svc.audit.verify_integrity(), "HMAC audit chain verification"),
        ("DEMO_MODE_OFF", not s.demo_mode, "demo mode uses mock identities" if s.demo_mode else "off"),
        ("PARSER_ISOLATION", s.isolate_parsing, "untrusted files parsed in a resource-limited subprocess"
         if s.isolate_parsing else "parsing runs in-process"),
        ("EXTERNAL_MODEL_GATE", True,   # enforced in code by ModelGateway for every evidence-bearing request
         "external providers receive evidence only when approved by name; approved: " + (", ".join(
             m["name"] for m in models if m["approved_for_evidence"] and m["locality"] == "EXTERNAL") or "none")),
    ]
    return {"checks": [{"control": c, "ok": bool(ok), "detail": d} for c, ok, d in checks],
            "settings": {k: v for k, v in s.public_dict().items() if k in {
                "session_idle_minutes", "session_absolute_hours", "mfa_required_roles", "login_max_failures",
                "login_lockout_minutes", "password_min_length", "client_rate_per_minute", "login_rate_per_minute",
                "max_upload_bytes", "require_encryption_at_rest", "evidence_keys_configured",
                "backup_keys_configured", "approved_external_model_providers"}},
            "note": "A configuration self-check, not a certification or a compliance assessment."}


__all__ = ["SecurityService", "posture_report"]
