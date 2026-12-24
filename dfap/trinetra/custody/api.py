"""Evidence Verification and Chain of Custody routes (program Module 11), mounted by ``create_app``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"



def mount_verification(app, svc, *, token, json_body, read_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/verification"
    run = run_in_threadpool

    @app.post(f"{base}/integrity", tags=["verification"])
    async def verify(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.verify, credential=cred(authorization), case_id=case_id,
                         evidence_ids=body.get("evidence_ids"))

    @app.get(f"{base}/integrity", tags=["verification"])
    async def integrity(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.integrity_status, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/custody", tags=["verification"])
    async def custody(case_id: str, evidence_id: str | None = None, category: str | None = None,
                      authorization: str | None = Header(default=None)):
        return await run(svc.custody_events, credential=cred(authorization), case_id=case_id, evidence_id=evidence_id,
                         category=category)

    @app.get(f"{base}/custody/verify", tags=["verification"])
    async def custody_verify(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.custody_verify, credential=cred(authorization), case_id=case_id)

    @app.post(f"{base}/custody/checkpoints", status_code=201, tags=["verification"])
    async def checkpoint(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.checkpoint, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/lineage/evidence/{{evidence_id}}", tags=["verification"])
    async def lineage(case_id: str, evidence_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.lineage_evidence, credential=cred(authorization), case_id=case_id, evidence_id=evidence_id)

    @app.get(f"{base}/lineage/findings/{{finding_id}}", tags=["verification"])
    async def finding_lineage(case_id: str, finding_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.lineage_finding, credential=cred(authorization), case_id=case_id, finding_id=finding_id)

    @app.post(f"{base}/reproducibility", tags=["verification"])
    async def reproduce(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.reproduce, credential=cred(authorization), case_id=case_id, kind=body.get("kind"),
                         version=body.get("version"))

    @app.post(f"{base}/findings", status_code=201, tags=["verification"])
    async def verify_findings(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.verify_findings, credential=cred(authorization), case_id=case_id,
                         workflow_id=body.get("workflow_id"))

    @app.get(f"{base}/findings", tags=["verification"])
    async def findings_report(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run(svc.findings_report, credential=cred(authorization), case_id=case_id, version=version)

    @app.get(f"{base}/manifest", tags=["verification"])
    async def manifest(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.manifest, credential=cred(authorization), case_id=case_id)

    @app.post(f"{base}/manifest/verify", tags=["verification"])
    async def verify_manifest(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.verify_manifest, credential=cred(authorization), case_id=case_id,
                         manifest=body.get("manifest"))

    @app.get(f"{base}/bundle", tags=["verification"])
    async def bundle(case_id: str, include_originals: bool = False, authorization: str | None = Header(default=None)):
        data, meta = await run(svc.export_bundle, credential=cred(authorization), case_id=case_id,
                               include_originals=include_originals)
        return Response(content=data, media_type="application/zip",
                        headers={"X-Bundle-SHA256": meta["bundle_sha256"], "X-Manifest-SHA256": meta["manifest_sha256"],
                                 "X-Includes-Originals": str(meta["includes_originals"]).lower(),
                                 "Content-Disposition": f'attachment; filename="trinetra-{case_id}-bundle.zip"'})

    @app.post(f"{base}/bundle/verify", tags=["verification"])
    async def verify_bundle(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        credential = cred(authorization)
        raw = await read_body(request, 512 * 1024 * 1024)
        return await run(svc.verify_bundle, credential=credential, case_id=case_id, raw=raw)

    # ---------------------------------------------------------------- retention, holds, disposition
    r = svc.retention

    @app.get(f"{base}/retention", tags=["verification"])
    async def retention(case_id: str, authorization: str | None = Header(default=None)):
        return await run(r.status, credential=cred(authorization), case_id=case_id)

    @app.post(f"{API}/retention-policy", status_code=201, tags=["verification"])
    async def policy(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(r.set_policy, credential=cred(authorization), content=body.get("content"))

    @app.post(f"{base}/legal-holds", status_code=201, tags=["verification"])
    async def hold(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(r.place_hold, credential=cred(authorization), case_id=case_id, reason=body.get("reason"),
                         authority_reference=body.get("authority_reference"), evidence_ids=body.get("evidence_ids"))

    @app.post(f"{base}/legal-holds/{{hold_id}}/release", tags=["verification"])
    async def release(case_id: str, hold_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(r.release_hold, credential=cred(authorization), case_id=case_id, hold_id=hold_id,
                         reason=body.get("reason"))

    @app.post(f"{base}/dispositions", status_code=201, tags=["verification"])
    async def dispose(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(r.request_disposition, credential=cred(authorization), case_id=case_id,
                         evidence_id=body.get("evidence_id"), method=body.get("method"), reason=body.get("reason"),
                         early=bool(body.get("early", False)))

    @app.post(f"{base}/dispositions/{{disposition_id}}/decision", tags=["verification"])
    async def decide(case_id: str, disposition_id: str, request: Request,
                     authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(r.decide_disposition, credential=cred(authorization), case_id=case_id,
                         disposition_id=disposition_id, decision=body.get("decision"), note=body.get("note"))
