"""Investigation Command Centre routes (program Module 13), mounted by ``create_app(command=...)``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Request
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"


def mount_command(app, svc, *, token, json_body, read_body, limiter):
    run = run_in_threadpool

    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    def user_of(credential):
        return svc.guard.authenticate(credential)

    @app.get(f"{API}/me", tags=["command-centre"])
    async def me(authorization: str | None = Header(default=None)):
        return await run(svc.me, credential=cred(authorization))

    @app.get(f"{API}/command-centre/overview", tags=["command-centre"])
    async def overview(authorization: str | None = Header(default=None)):
        return await run(svc.overview, credential=cred(authorization))

    # ------------------------------------------------------------------ cases
    @app.get(f"{API}/cases", tags=["command-centre"])
    async def list_cases(authorization: str | None = Header(default=None)):
        return await run(svc.list_cases, credential=cred(authorization))

    @app.post(f"{API}/cases", status_code=201, tags=["command-centre"])
    async def create_case(request: Request, authorization: str | None = Header(default=None)):
        c, body = cred(authorization), await json_body(request)
        user = await run(user_of, c)
        return await run(svc.cases.create, user, case_number=body.get("case_number"), title=body.get("title"),
                         description=body.get("description") or "", lead_user=body.get("lead_user"),
                         objectives=body.get("objectives") or ())

    @app.get(f"{API}/cases/{{case_id}}", tags=["command-centre"])
    async def get_case(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.case, credential=cred(authorization), case_id=case_id)

    @app.post(f"{API}/cases/{{case_id}}/members", tags=["command-centre"])
    async def assign(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        c, body = cred(authorization), await json_body(request)
        user = await run(user_of, c)
        return await run(svc.cases.assign, user, case_id, user_id=body.get("user_id"),
                         case_role=body.get("case_role"))

    @app.delete(f"{API}/cases/{{case_id}}/members/{{user_id}}", tags=["command-centre"])
    async def unassign(case_id: str, user_id: str, authorization: str | None = Header(default=None)):
        user = await run(user_of, cred(authorization))
        return await run(svc.cases.unassign, user, case_id, user_id=user_id)

    @app.post(f"{API}/cases/{{case_id}}/notes", status_code=201, tags=["command-centre"])
    async def add_note(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        c, body = cred(authorization), await json_body(request)
        user = await run(svc.guard.require, c, case_id, "VIEW_REQUEST")
        return await run(svc.cases.add_note, user, case_id, kind=body.get("kind"), text=body.get("text"))

    @app.post(f"{API}/cases/{{case_id}}/status", tags=["command-centre"])
    async def set_status(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        c, body = cred(authorization), await json_body(request)
        user = await run(user_of, c)
        return await run(svc.cases.set_status, user, case_id, status=body.get("status"), reason=body.get("reason"))

    @app.get(f"{API}/cases/{{case_id}}/agent-board", tags=["command-centre"])
    async def agent_board(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.agent_board, credential=cred(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/security", tags=["command-centre"])
    async def security(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.security_summary, credential=cred(authorization), case_id=case_id)

    @app.get(f"{API}/audit", tags=["command-centre"])
    async def audit(case_id: str | None = None, limit: int = 200, offset: int = 0,
                    authorization: str | None = Header(default=None)):
        return await run(svc.audit_log, credential=cred(authorization), case_id=case_id, limit=limit, offset=offset)

    # ------------------------------------------------------------------ evidence admission
    if svc.admission is None:
        return
    adm = svc.admission

    @app.post(f"{API}/cases/{{case_id}}/admissions", status_code=201, tags=["command-centre"])
    async def request_admission(case_id: str, request: Request, source_name: str, evidence_basis: str,
                                authority_reference: str, declared_domain: str | None = None,
                                source_timezone: str | None = None, day_first: bool | None = None,
                                authorization: str | None = Header(default=None)):
        c = cred(authorization)
        await run(svc.guard.require_human, c, case_id, "INGEST_DATASET")
        raw = await read_body(request, svc.engine.settings.max_upload_bytes)
        return await run(adm.request, credential=c, case_id=case_id, source_name=source_name, raw=raw,
                         evidence_basis=evidence_basis, authority_reference=authority_reference,
                         declared_domain=declared_domain,
                         options={"source_timezone": source_timezone, "day_first": day_first})

    @app.get(f"{API}/cases/{{case_id}}/admissions", tags=["command-centre"])
    async def list_admissions(case_id: str, status: str | None = None,
                              authorization: str | None = Header(default=None)):
        return await run(adm.list, credential=cred(authorization), case_id=case_id, status=status)

    @app.post(f"{API}/cases/{{case_id}}/admissions/{{request_id}}/decision", tags=["command-centre"])
    async def decide(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(adm.decide, credential=cred(authorization), case_id=case_id, request_id=request_id,
                         decision=body.get("decision"), note=body.get("note"))

    @app.post(f"{API}/cases/{{case_id}}/admissions/{{request_id}}/ingest", status_code=202, tags=["command-centre"])
    async def ingest(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run(adm.ingest, credential=cred(authorization), case_id=case_id, request_id=request_id)
