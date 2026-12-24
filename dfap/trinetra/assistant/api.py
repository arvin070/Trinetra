"""AI Investigation Assistant routes (program Module 14, M14.11), mounted by ``create_app(assistant=...)``.

All routes are under ``/api/trinetra/v1/cases/{case_id}/assistant`` (plus a provider status route), take the
bearer credential, are rate limited per credential and enforce case access in the service.
"""
from __future__ import annotations

import hashlib
import json

from fastapi import Header, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool

API = "/api/trinetra/v1"


def mount_assistant(app, svc, *, token, json_body, limiter):
    run = run_in_threadpool
    base = f"{API}/cases/{{case_id}}/assistant"

    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    @app.get(f"{API}/assistant/providers", tags=["assistant"])
    async def providers(authorization: str | None = Header(default=None)):
        c = cred(authorization)
        await run(svc.guard.authenticate, c)
        return await run(svc.providers)

    @app.get(base, tags=["assistant"])
    async def status(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.status, credential=cred(authorization), case_id=case_id)

    @app.post(f"{base}/index", tags=["assistant"])
    async def rebuild(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.rebuild_index, credential=cred(authorization), case_id=case_id)

    # ------------------------------------------------------------------ conversations
    @app.post(f"{base}/conversations", status_code=201, tags=["assistant"])
    async def create(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.create_conversation, credential=cred(authorization), case_id=case_id,
                         title=str(body.get("title") or ""))

    @app.get(f"{base}/conversations", tags=["assistant"])
    async def list_(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.list_conversations, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/conversations/{{conversation_id}}", tags=["assistant"])
    async def get(case_id: str, conversation_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.get_conversation, credential=cred(authorization), case_id=case_id,
                         conversation_id=conversation_id)

    @app.delete(f"{base}/conversations/{{conversation_id}}", tags=["assistant"])
    async def close(case_id: str, conversation_id: str, purge: bool = False,
                    authorization: str | None = Header(default=None)):
        return await run(svc.close_conversation, credential=cred(authorization), case_id=case_id,
                         conversation_id=conversation_id, purge=purge)

    @app.post(f"{base}/conversations/{{conversation_id}}/messages", tags=["assistant"])
    async def message(case_id: str, conversation_id: str, request: Request,
                      authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.ask, credential=cred(authorization), case_id=case_id, question=body.get("question"),
                         conversation_id=conversation_id, mode=body.get("mode") or "auto",
                         provider=body.get("provider"))

    @app.post(f"{base}/conversations/{{conversation_id}}/messages/stream", tags=["assistant"])
    async def message_stream(case_id: str, conversation_id: str, request: Request,
                             authorization: str | None = Header(default=None)):
        body = await json_body(request)
        c = cred(authorization)
        # authorize and validate before the stream starts, so errors are ordinary HTTP errors
        await run(svc.check_conversation, credential=c, case_id=case_id, conversation_id=conversation_id)
        return _sse(svc.stream(credential=c, case_id=case_id, question=body.get("question"),
                               conversation_id=conversation_id, mode=body.get("mode") or "auto",
                               provider=body.get("provider")))

    # ------------------------------------------------------------------ stateless queries
    @app.post(f"{base}/query", tags=["assistant"])
    async def query(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.ask, credential=cred(authorization), case_id=case_id, question=body.get("question"),
                         mode=body.get("mode") or "auto", provider=body.get("provider"))

    @app.post(f"{base}/query/stream", tags=["assistant"])
    async def query_stream(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        c = cred(authorization)
        await run(svc.check_case, credential=c, case_id=case_id)
        return _sse(svc.stream(credential=c, case_id=case_id, question=body.get("question"),
                               mode=body.get("mode") or "auto", provider=body.get("provider")))

    # ------------------------------------------------------------------ citations
    @app.get(f"{base}/citations/{{chunk_id}}", tags=["assistant"])
    async def citation(case_id: str, chunk_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.citation, credential=cred(authorization), case_id=case_id, chunk_id=chunk_id)

    @app.get(f"{base}/records/{{record_id}}", tags=["assistant"])
    async def record(case_id: str, record_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.citation, credential=cred(authorization), case_id=case_id, record_id=record_id)

    # ------------------------------------------------------------------ proposed actions
    @app.get(f"{base}/actions", tags=["assistant"])
    async def actions(case_id: str, authorization: str | None = Header(default=None)):
        return await run(svc.actions, credential=cred(authorization), case_id=case_id)

    @app.post(f"{base}/actions/{{action_id}}", tags=["assistant"])
    async def decide(case_id: str, action_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run(svc.decide_action, credential=cred(authorization), case_id=case_id, action_id=action_id,
                         decision=str(body.get("decision") or "").upper())


def _sse(events):
    def frames():
        for event, payload in events:
            yield f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"
    return StreamingResponse(iterate_in_threadpool(frames()), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
