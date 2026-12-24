"""Legal Data Request Agent routes (program Module 10), mounted by ``dfap.trinetra.api.create_app``.

There is deliberately no route that sends a request: ``/issued-manually`` records an issue performed outside
TRINETRA by an authorized person.
"""
from __future__ import annotations

import hashlib

from fastapi import Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"


def mount_ldra(app, ldra, *, token, json_body, read_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/ldra"
    req = f"{base}/requests/{{request_id}}"

    # ---------------------------------------------------------------- gap analysis
    @app.post(f"{base}/gap-analysis", status_code=201, tags=["ldra"])
    async def analyse(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.analyse, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/gap-analysis", tags=["ldra"])
    async def analyses(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.analyses, credential=cred(authorization), case_id=case_id)

    for name in ("gaps", "questions", "recommendations"):
        def make(section):
            async def route(case_id: str, version: int | None = None, status: str | None = None,
                            offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=500),
                            authorization: str | None = Header(default=None)):
                return await run_in_threadpool(ldra.section, credential=cred(authorization), case_id=case_id,
                                               name=section, version=version, status=status, offset=offset,
                                               limit=limit)
            return route
        app.get(f"{base}/{name}", tags=["ldra"], name=f"ldra_{name}")(make(name))

    # ---------------------------------------------------------------- templates (global)
    @app.get(f"{API}/ldra/templates", tags=["ldra"])
    async def templates(authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.templates.list, credential=cred(authorization))

    @app.post(f"{API}/ldra/templates", status_code=201, tags=["ldra"])
    async def create_template(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.templates.create, credential=cred(authorization),
                                       template_id=body.get("template_id"), content=body.get("content"))

    @app.post(f"{API}/ldra/templates/{{template_id}}/versions/{{version}}/review", status_code=201, tags=["ldra"])
    async def review_template(template_id: str, version: int, request: Request,
                              authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.templates.review, credential=cred(authorization), template_id=template_id,
                                       version=version, decision=body.get("decision"),
                                       reference=body.get("reference"), note=body.get("note", ""))

    # ---------------------------------------------------------------- requests
    @app.post(f"{base}/requests", status_code=201, tags=["ldra"])
    async def create(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.create_request, credential=cred(authorization), case_id=case_id,
                                       recommendation_ids=body.get("recommendation_ids"), content=body.get("content"),
                                       template_id=body.get("template_id"),
                                       template_version=body.get("template_version"),
                                       analysis_version=body.get("analysis_version"))

    @app.get(f"{base}/requests", tags=["ldra"])
    async def requests(case_id: str, status: str | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.list, credential=cred(authorization), case_id=case_id, status=status)

    @app.get(req, tags=["ldra"])
    async def get(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.get, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id)

    @app.patch(req, tags=["ldra"])
    async def edit(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.update_request, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, changes=body.get("changes"),
                                       expected_version=body.get("expected_version"))

    @app.get(f"{req}/versions", tags=["ldra"])
    async def versions(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.versions, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id)

    @app.post(f"{req}/validate", tags=["ldra"])
    async def validate(case_id: str, request_id: str, request: Request,
                       authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.validate_request, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, stage=body.get("stage", "submit"),
                                       authorization=body.get("authorization"))

    @app.post(f"{req}/submit", tags=["ldra"])
    async def submit(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.submit, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, note=body.get("note", ""))

    @app.post(f"{req}/review", tags=["ldra"])
    async def review(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.review, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, decision=body.get("decision"),
                                       comment=body.get("comment"), authorization=body.get("authorization"),
                                       expected_version=body.get("expected_version"))

    @app.get(f"{req}/comments", tags=["ldra"])
    async def comments(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.comments, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id)

    @app.post(f"{req}/comments", status_code=201, tags=["ldra"])
    async def comment(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.add_comment, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, text=body.get("text"))

    @app.post(f"{req}/issued-manually", tags=["ldra"])
    async def issued(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.record_manual_issue, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, method=body.get("method"),
                                       issued_at=body.get("issued_at"),
                                       external_reference=body.get("external_reference"), note=body.get("note", ""))

    @app.post(f"{req}/responses", status_code=201, tags=["ldra"])
    async def response(case_id: str, request_id: str, request: Request, source_name: str,
                       received_at: str | None = None, provider_reference: str = "",
                       source_timezone: str | None = None, trigger_analysis: bool = True,
                       authorization: str | None = Header(default=None)):
        credential = cred(authorization)
        raw = await read_body(request, ldra.engine.settings.max_upload_bytes)
        return await run_in_threadpool(ldra.import_response, credential=credential, case_id=case_id,
                                       request_id=request_id, source_name=source_name, raw=raw,
                                       received_at=received_at, provider_reference=provider_reference,
                                       source_timezone=source_timezone, trigger_analysis=trigger_analysis)

    @app.get(f"{req}/responses", tags=["ldra"])
    async def responses(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.responses, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id)

    @app.post(f"{req}/close", tags=["ldra"])
    async def close(case_id: str, request_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(ldra.close, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id, reason=body.get("reason"))

    @app.get(f"{req}/history", tags=["ldra"])
    async def history(case_id: str, request_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(ldra.history, credential=cred(authorization), case_id=case_id,
                                       request_id=request_id)

    @app.get(f"{req}/export", tags=["ldra"])
    async def export(case_id: str, request_id: str, format: str = "json", version: int | None = None,
                     authorization: str | None = Header(default=None)):
        out = await run_in_threadpool(ldra.export, credential=cred(authorization), case_id=case_id,
                                      request_id=request_id, fmt=format, version=version)
        return Response(content=out["content"], media_type=out["media_type"],
                        headers={"X-Document-State": out["state"], "X-Request-Version": str(out["version"]),
                                 "X-Document-SHA256": out["document_sha256"], "X-Content-SHA256": out["sha256"],
                                 "Content-Disposition": f'attachment; filename="{out["filename"]}"'})
