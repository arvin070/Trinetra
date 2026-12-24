"""Forensic Reporting routes (program Module 12), mounted by ``create_app``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from dfap.trinetra.errors import NotFound

API = "/api/trinetra/v1"


def mount_reporting(app, svc, *, token, json_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    def scoped(credential, case_id, report_id):
        """A report is addressed under its own case only (no cross-case lookups)."""
        try:
            row = svc._row(report_id)
        except NotFound:
            svc.guard.authenticate(credential)
            raise
        if row["case_id"] != case_id:
            svc.guard.authenticate(credential)
            raise NotFound("Report not found")

    base = f"{API}/cases/{{case_id}}/reports"
    one = f"{base}/{{report_id}}"
    run = run_in_threadpool

    async def call(fn, case_id, report_id, credential, **kw):
        await run(scoped, credential, case_id, report_id)
        return await run(fn, credential=credential, report_id=report_id, **kw)

    @app.post(base, status_code=201, tags=["reporting"])
    async def generate(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.generate, credential=cred(authorization), case_id=case_id,
                         template_id=body.get("template_id"), workflow_id=body.get("workflow_id"),
                         objectives=body.get("objectives"), use_model=bool(body.get("use_model", False)))

    @app.get(base, tags=["reporting"])
    async def list_reports(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.list, credential=cred(authorization), case_id=case_id)

    @app.get(one, tags=["reporting"])
    async def get_report(case_id: str, report_id: str, version: int | None = None, redaction: str | None = None,
                         authorization: str | None = Header(default=None)):
        return await call(svc.get, case_id, report_id, cred(authorization), version=version, redaction=redaction)

    @app.get(f"{one}/versions", tags=["reporting"])
    async def versions(case_id: str, report_id: str, authorization: str | None = Header(default=None)):
        return await call(svc.versions, case_id, report_id, cred(authorization))

    @app.get(f"{one}/history", tags=["reporting"])
    async def history(case_id: str, report_id: str, authorization: str | None = Header(default=None)):
        return await call(svc.history, case_id, report_id, cred(authorization))

    @app.post(f"{one}/investigator-review", tags=["reporting"])
    async def investigator_review(case_id: str, report_id: str, request: Request,
                                  authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.investigator_review, case_id, report_id, cred(authorization),
                          expected_version=body.get("expected_version"), observations=body.get("observations"),
                          dispositions=body.get("dispositions"), note=body.get("note") or "")

    @app.post(f"{one}/regenerate", tags=["reporting"])
    async def regenerate(case_id: str, report_id: str, request: Request,
                         authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.regenerate, case_id, report_id, cred(authorization),
                          expected_version=body.get("expected_version"), use_model=body.get("use_model"))

    @app.post(f"{one}/submit", tags=["reporting"])
    async def submit(case_id: str, report_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.submit, case_id, report_id, cred(authorization),
                          expected_version=body.get("expected_version"), note=body.get("note") or "")

    @app.post(f"{one}/review", tags=["reporting"])
    async def review(case_id: str, report_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.review, case_id, report_id, cred(authorization),
                          expected_version=body.get("expected_version"), decision=body.get("decision"),
                          comment=body.get("comment"))

    @app.post(f"{one}/finalize", tags=["reporting"])
    async def finalize(case_id: str, report_id: str, request: Request,
                       authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.finalize, case_id, report_id, cred(authorization),
                          expected_version=body.get("expected_version"), comment=body.get("comment"))

    @app.get(f"{one}/export", tags=["reporting"])
    async def export(case_id: str, report_id: str, format: str = "json", version: int | None = None,
                     redaction: str | None = None, authorization: str | None = Header(default=None)):
        out = await call(svc.export, case_id, report_id, cred(authorization), fmt=format, version=version,
                         redaction=redaction)
        return Response(content=out["content"], media_type=out["media_type"],
                        headers={"Content-Disposition": f'attachment; filename="{out["filename"]}"',
                                 "X-Trinetra-Report-State": out["state"], "X-Trinetra-Redaction": out["redaction"],
                                 "X-Trinetra-Document-SHA256": out["document_sha256"],
                                 "X-Trinetra-File-SHA256": out["sha256"], "Cache-Control": "no-store"})

    @app.post(f"{one}/citations/verify", tags=["reporting"])
    async def verify_citation(case_id: str, report_id: str, request: Request,
                              authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await call(svc.verify_citation, case_id, report_id, cred(authorization),
                          citation_token=body.get("citation_token"), citation_id=body.get("citation_id"),
                          version=body.get("version"))

    @app.get(f"{API}/report-templates", tags=["reporting"])
    async def templates(authorization: str | None = Header(default=None)):
        return await run(svc.templates.list, credential=cred(authorization))

    @app.get(f"{API}/report-templates/{{template_id}}/history", tags=["reporting"])
    async def template_history(template_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.templates.history, credential=cred(authorization), template_id=template_id)

    @app.post(f"{API}/report-templates/{{template_id}}", status_code=201, tags=["reporting"])
    async def save_template(template_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.templates.save, credential=cred(authorization), template_id=template_id,
                         content=body.get("content"))
