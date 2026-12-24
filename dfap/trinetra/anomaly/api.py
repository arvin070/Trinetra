"""Anomaly detection routes (program Module 08), mounted by ``dfap.trinetra.api.create_app``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Query, Request
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"


def mount_anomaly(app, anomaly, *, token, json_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/anomalies"
    page = {"offset": Query(default=0, ge=0), "limit": Query(default=100, ge=1, le=500)}

    @app.post(f"{base}/run", status_code=201, tags=["anomaly-detection"])
    async def run(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(anomaly.run, credential=cred(authorization), case_id=case_id,
                                       policy=body.get("policy"))

    @app.get(base, tags=["anomaly-detection"])
    async def listing(case_id: str, detector: str | None = None, domain: str | None = None, level: str | None = None,
                      entity_id: str | None = None, status: str | None = None, review_status: str | None = None,
                      min_severity: float | None = None, version: int | None = None,
                      offset: int = page["offset"], limit: int = page["limit"],
                      authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.anomalies, credential=cred(authorization), case_id=case_id,
                                       detector=detector, domain=domain, level=level, entity_id=entity_id,
                                       status=status, review_status=review_status, min_severity=min_severity,
                                       version=version, offset=offset, limit=limit)

    @app.get(f"{base}/summary", tags=["anomaly-detection"])
    async def summary(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.summary, credential=cred(authorization), case_id=case_id,
                                       version=version)

    @app.get(f"{base}/versions", tags=["anomaly-detection"])
    async def versions(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.versions, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/delta", tags=["anomaly-detection"])
    async def delta(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.delta, credential=cred(authorization), case_id=case_id,
                                       version=version)

    @app.get(f"{base}/models", tags=["anomaly-detection"])
    async def models(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.models, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/review-queue", tags=["anomaly-detection"])
    async def queue(case_id: str, detector: str | None = None, version: int | None = None,
                    offset: int = page["offset"], limit: int = Query(default=50, ge=1, le=500),
                    authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.review_queue, credential=cred(authorization), case_id=case_id,
                                       detector=detector, version=version, offset=offset, limit=limit)

    @app.get(f"{base}/feedback", tags=["anomaly-detection"])
    async def feedback(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.feedback_summary, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/{{anomaly_id}}", tags=["anomaly-detection"])
    async def one(case_id: str, anomaly_id: str, version: int | None = None,
                  authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.anomaly, credential=cred(authorization), case_id=case_id,
                                       anomaly_id=anomaly_id, version=version)

    @app.post(f"{base}/{{anomaly_id}}/reviews", status_code=201, tags=["anomaly-detection"])
    async def review(case_id: str, anomaly_id: str, request: Request,
                     authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(anomaly.review, credential=cred(authorization), case_id=case_id,
                                       anomaly_id=anomaly_id, decision=body.get("decision"),
                                       reason=body.get("reason"))

    @app.get(f"{base}/{{anomaly_id}}/reviews", tags=["anomaly-detection"])
    async def history(case_id: str, anomaly_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(anomaly.review_history, credential=cred(authorization), case_id=case_id,
                                       anomaly_id=anomaly_id)
