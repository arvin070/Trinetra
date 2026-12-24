"""Timeline routes (program Module 09), mounted by ``dfap.trinetra.api.create_app``."""
from __future__ import annotations

import hashlib

from fastapi import Header, Query, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"
SECTIONS = ("conflicts", "duplicates", "clock-findings", "alternatives", "unordered", "groups", "relations", "gaps",
            "untimed")


def mount_timeline(app, timeline, *, token, json_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/timeline"

    @app.post(f"{base}/run", status_code=201, tags=["timeline"])
    async def run(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(timeline.run, credential=cred(authorization), case_id=case_id,
                                       parameters=body.get("parameters"))

    @app.get(base, tags=["timeline"])
    async def events(case_id: str, entity_id: str | None = None, event_type: str | None = None,
                     domain: str | None = None, certainty: str | None = None, flag: str | None = None,
                     start: str | None = None, end: str | None = None, version: int | None = None,
                     offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000),
                     authorization: str | None = Header(default=None)):
        return await run_in_threadpool(timeline.timeline, credential=cred(authorization), case_id=case_id,
                                       entity_id=entity_id, event_type=event_type, domain=domain, certainty=certainty,
                                       flag=flag, start=start, end=end, version=version, offset=offset, limit=limit)

    @app.get(f"{base}/summary", tags=["timeline"])
    async def summary(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(timeline.summary, credential=cred(authorization), case_id=case_id,
                                       version=version)

    @app.get(f"{base}/versions", tags=["timeline"])
    async def versions(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(timeline.versions, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/export", tags=["timeline"])
    async def export(case_id: str, format: str = "json", version: int | None = None, entity_id: str | None = None,
                     authorization: str | None = Header(default=None)):
        out = await run_in_threadpool(timeline.export, credential=cred(authorization), case_id=case_id, fmt=format,
                                      version=version, entity_id=entity_id)
        return Response(content=out["content"], media_type=out["media_type"],
                        headers={"X-Timeline-Version": str(out["version"]), "X-Content-SHA256": out["sha256"],
                                 "Content-Disposition": f'attachment; filename="timeline-{case_id}-v{out["version"]}.'
                                                        f'{out["format"]}"'})

    @app.get(f"{base}/events/{{event_id}}", tags=["timeline"])
    async def event(case_id: str, event_id: str, version: int | None = None,
                    authorization: str | None = Header(default=None)):
        return await run_in_threadpool(timeline.event, credential=cred(authorization), case_id=case_id,
                                       event_id=event_id, version=version)

    @app.get(f"{base}/{{section}}", tags=["timeline"])
    async def section(case_id: str, section: str, version: int | None = None,
                      offset: int = Query(default=0, ge=0), limit: int = Query(default=200, ge=1, le=1000),
                      authorization: str | None = Header(default=None)):
        return await run_in_threadpool(timeline.section, credential=cred(authorization), case_id=case_id,
                                       name=section, version=version, offset=offset, limit=limit)
