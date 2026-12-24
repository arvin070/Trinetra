"""Behaviour analysis routes (program Module 07), mounted by ``dfap.trinetra.api.create_app``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Request
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"


def mount_behaviour(app, behaviour, *, token, json_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/behaviour"

    @app.post(f"{base}/run", status_code=201, tags=["behaviour-analysis"])
    async def run(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(behaviour.run, credential=cred(authorization), case_id=case_id,
                                       interval=body.get("interval"))

    @app.get(base, tags=["behaviour-analysis"])
    async def summary(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.summary, credential=cred(authorization), case_id=case_id,
                                       version=version)

    @app.get(f"{base}/versions", tags=["behaviour-analysis"])
    async def versions(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.versions, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/subjects", tags=["behaviour-analysis"])
    async def subjects(case_id: str, offset: int = 0, limit: int = 100, version: int | None = None,
                       authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.subjects, credential=cred(authorization), case_id=case_id,
                                       offset=offset, limit=limit, version=version)

    @app.get(f"{base}/subjects/{{entity_id}}", tags=["behaviour-analysis"])
    async def subject(case_id: str, entity_id: str, version: int | None = None,
                      authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.entity_summary, credential=cred(authorization), case_id=case_id,
                                       entity_id=entity_id, version=version)

    @app.get(f"{base}/subjects/{{entity_id}}/features", tags=["behaviour-analysis"])
    async def features(case_id: str, entity_id: str, feature: str | None = None, version: int | None = None,
                       authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.features, credential=cred(authorization), case_id=case_id,
                                       entity_id=entity_id, feature=feature, version=version)

    @app.get(f"{base}/subjects/{{entity_id}}/activity", tags=["behaviour-analysis"])
    async def activity(case_id: str, entity_id: str, version: int | None = None,
                       authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.activity, credential=cred(authorization), case_id=case_id,
                                       entity_id=entity_id, version=version)

    @app.get(f"{base}/findings", tags=["behaviour-analysis"])
    async def findings(case_id: str, kind: str | None = None, entity_id: str | None = None, status: str | None = None,
                       offset: int = 0, limit: int = 100, version: int | None = None,
                       authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.findings, credential=cred(authorization), case_id=case_id,
                                       kind=kind, entity_id=entity_id, status=status, offset=offset, limit=limit,
                                       version=version)

    @app.get(f"{base}/findings/{{finding_id}}", tags=["behaviour-analysis"])
    async def finding(case_id: str, finding_id: str, version: int | None = None,
                      authorization: str | None = Header(default=None)):
        return await run_in_threadpool(behaviour.finding, credential=cred(authorization), case_id=case_id,
                                       finding_id=finding_id, version=version)
