"""Security routes (program Module 15), mounted by ``create_app(security=...)``.

Sign-in (local identity): ``POST /auth/login``, ``POST /auth/logout``, ``GET /auth/session``,
``POST /auth/password``, ``POST /auth/mfa/enroll``, ``POST /auth/mfa/confirm``.
Administration (MANAGE_USERS): ``GET/POST /admin/users``, ``POST /admin/users/{user}/{action}``
(role, status, unlock, reset-mfa, password, revoke-sessions), ``GET /admin/users/{user}/sessions``,
``POST /security/maintenance``. Review (SYSTEM_AUDIT): ``GET /security/posture``, ``GET /security/privacy``.
Any signed-in user: ``GET /security/rbac``.
"""
from __future__ import annotations

import hashlib

from fastapi import Header, Request
from starlette.concurrency import run_in_threadpool

from dfap.trinetra.security.http import client_address

API = "/api/trinetra/v1"


def mount_security(app, svc, *, token, json_body, limiter, login_limiter):
    run = run_in_threadpool
    trust = bool(getattr(svc.settings, "trust_forwarded_proto", False))

    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    @app.post(f"{API}/auth/login", tags=["security"])
    async def login(request: Request):
        client = client_address(request, trust)
        login_limiter.check("login:" + client)
        body = await json_body(request)
        return await run(svc.login, username=str(body.get("username") or ""), password=str(body.get("password") or ""),
                         code=body.get("code"), client=client)

    @app.post(f"{API}/auth/logout", tags=["security"])
    async def logout(authorization: str | None = Header(default=None)):
        return await run(svc.logout, credential=cred(authorization))

    @app.get(f"{API}/auth/session", tags=["security"])
    async def session(authorization: str | None = Header(default=None)):
        return await run(svc.session, credential=cred(authorization))

    @app.post(f"{API}/auth/password", tags=["security"])
    async def password(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.change_password, credential=cred(authorization), current=str(body.get("current") or ""),
                         new=str(body.get("new") or ""))

    @app.post(f"{API}/auth/mfa/enroll", tags=["security"])
    async def mfa_enroll(authorization: str | None = Header(default=None)):
        return await run(svc.mfa_begin, credential=cred(authorization))

    @app.post(f"{API}/auth/mfa/confirm", tags=["security"])
    async def mfa_confirm(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.mfa_confirm, credential=cred(authorization), code=str(body.get("code") or ""))

    @app.get(f"{API}/admin/users", tags=["security"])
    async def users(authorization: str | None = Header(default=None)):
        return await run(svc.users, credential=cred(authorization))

    @app.post(f"{API}/admin/users", status_code=201, tags=["security"])
    async def create_user(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.create_user, credential=cred(authorization), username=str(body.get("username") or ""),
                         display_name=str(body.get("display_name") or ""), role=str(body.get("role") or ""),
                         password=str(body.get("password") or ""),
                         must_change_password=bool(body.get("must_change_password", True)))

    @app.post(f"{API}/admin/users/{{user_id}}/{{action}}", tags=["security"])
    async def admin_action(user_id: str, action: str, request: Request,
                           authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.admin, credential=cred(authorization), user_id=user_id, action=action, body=body)

    @app.get(f"{API}/admin/users/{{user_id}}/sessions", tags=["security"])
    async def user_sessions(user_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.user_sessions, credential=cred(authorization), user_id=user_id)

    @app.get(f"{API}/security/rbac", tags=["security"])
    async def rbac(authorization: str | None = Header(default=None)):
        return await run(svc.rbac, credential=cred(authorization))

    @app.get(f"{API}/security/posture", tags=["security"])
    async def posture(authorization: str | None = Header(default=None)):
        return await run(svc.posture, credential=cred(authorization))

    @app.get(f"{API}/security/privacy", tags=["security"])
    async def privacy(authorization: str | None = Header(default=None)):
        return await run(svc.privacy, credential=cred(authorization))

    @app.post(f"{API}/security/maintenance", tags=["security"])
    async def maintenance(authorization: str | None = Header(default=None)):
        return await run(svc.maintenance, credential=cred(authorization))
