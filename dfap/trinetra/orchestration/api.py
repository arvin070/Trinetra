"""HTTP and WebSocket routes of the orchestration engine, mounted by ``dfap.trinetra.api.create_app``.

Routes follow the existing TRINETRA convention (``/api/trinetra/v1``) rather
than the proposed bare ``/api/v1`` so they cannot collide with the legacy
DFAP API. Every route authenticates with a bearer credential; case data is
returned only after a case-level authorization check.
"""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from collections import defaultdict, deque

from fastapi import Header, Query, Request, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from dfap.trinetra.access import READ
from dfap.trinetra.errors import AuthorizationDenied, CapacityExceeded, TrinetraError, ValidationFailed

API = "/api/trinetra/v1"


class RateLimiter:
    """Sliding one-minute window per credential digest (credentials themselves are never stored)."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str):
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                raise CapacityExceeded()
            hits.append(now)


def _page(offset: int, limit: int):
    if offset < 0 or not 1 <= limit <= 200:
        raise ValidationFailed("offset must be >= 0 and limit within 1..200")


def mount_orchestration(app, orchestration, *, token, json_body, rate_per_minute: int = 120):
    engine, catalog, approvals, context = (orchestration.engine, orchestration.catalog, orchestration.approvals,
                                           orchestration.context)
    guard = engine.guard
    limiter = RateLimiter(rate_per_minute)

    def credential(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    def authenticated(authorization):
        return guard.authenticate(credential(authorization))

    # ------------------------------------------------------------ agents
    @app.get(f"{API}/agents", tags=["orchestration"])
    async def list_agents(capability: str | None = None, authorization: str | None = Header(default=None)):
        await run_in_threadpool(authenticated, authorization)
        return await run_in_threadpool(catalog.list, capability=capability)

    @app.get(f"{API}/agents/{{agent_id}}", tags=["orchestration"])
    async def get_agent(agent_id: str, authorization: str | None = Header(default=None)):
        await run_in_threadpool(authenticated, authorization)
        return await run_in_threadpool(catalog.describe, agent_id)

    @app.get(f"{API}/agents/{{agent_id}}/health", tags=["orchestration"])
    async def agent_health(agent_id: str, authorization: str | None = Header(default=None)):
        await run_in_threadpool(authenticated, authorization)
        report = await run_in_threadpool(catalog.health, agent_id)
        return {**report.model_dump(mode="json"), "status_detail": catalog.status(catalog.spec(agent_id))}

    async def _control(agent_id, request, authorization, action):
        user = await run_in_threadpool(authenticated, authorization)
        body = await json_body(request)
        if action == "configure":
            return await run_in_threadpool(catalog.configure, user.user_id, agent_id, body.get("config"),
                                           body.get("reason"))
        method = catalog.enable if action == "enable" else catalog.disable
        return await run_in_threadpool(method, user.user_id, agent_id, body.get("reason"))

    @app.post(f"{API}/agents/{{agent_id}}/enable", tags=["orchestration"])
    async def enable_agent(agent_id: str, request: Request, authorization: str | None = Header(default=None)):
        return await _control(agent_id, request, authorization, "enable")

    @app.post(f"{API}/agents/{{agent_id}}/disable", tags=["orchestration"])
    async def disable_agent(agent_id: str, request: Request, authorization: str | None = Header(default=None)):
        return await _control(agent_id, request, authorization, "disable")

    @app.post(f"{API}/agents/{{agent_id}}/configuration", tags=["orchestration"])
    async def configure_agent(agent_id: str, request: Request, authorization: str | None = Header(default=None)):
        return await _control(agent_id, request, authorization, "configure")

    @app.get(f"{API}/orchestration/metrics", tags=["orchestration"])
    async def metrics(authorization: str | None = Header(default=None)):
        user = await run_in_threadpool(authenticated, authorization)
        await run_in_threadpool(catalog._admin, user.user_id)
        return {"agents": catalog.metrics.snapshot(), "queue_depth": engine._queue.qsize(),
                "workers": len(engine._workers), "running_tasks": len(engine._tokens),
                "event_delivery_failures": orchestration.events.delivery_failures,
                "models": orchestration.models.usage if orchestration.models else None}

    # ------------------------------------------------------------ workflows
    @app.get(f"{API}/workflow-definitions", tags=["orchestration"])
    async def definitions(authorization: str | None = Header(default=None)):
        await run_in_threadpool(authenticated, authorization)
        return [orchestration.library.get(n).model_dump(mode="json") for n in orchestration.library.names()]

    @app.post(f"{API}/workflows", status_code=201, tags=["orchestration"])
    async def create_workflow(request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(engine.create_workflow, credential=credential(authorization), request=body)

    @app.get(f"{API}/workflows", tags=["orchestration"])
    async def list_workflows(case_id: str, status: str | None = None, offset: int = 0, limit: int = 50,
                             authorization: str | None = Header(default=None)):
        _page(offset, limit)
        return await run_in_threadpool(engine.list_workflows, credential=credential(authorization), case_id=case_id,
                                       status=status, offset=offset, limit=limit)

    @app.get(f"{API}/workflows/{{workflow_id}}", tags=["orchestration"])
    async def get_workflow(workflow_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_workflow, credential=credential(authorization),
                                       workflow_id=workflow_id)

    @app.post(f"{API}/workflows/{{workflow_id}}/cancel", tags=["orchestration"])
    async def cancel_workflow(workflow_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await json_body(request)
        return await run_in_threadpool(engine.cancel_workflow, credential=credential(authorization),
                                       workflow_id=workflow_id, reason=body.get("reason", "cancelled by investigator"))

    @app.post(f"{API}/workflows/{{workflow_id}}/retry", tags=["orchestration"])
    async def retry_workflow(workflow_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.retry_workflow, credential=credential(authorization),
                                       workflow_id=workflow_id)

    @app.get(f"{API}/workflows/{{workflow_id}}/tasks", tags=["orchestration"])
    async def workflow_tasks(workflow_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.list_tasks, credential=credential(authorization), workflow_id=workflow_id)

    @app.get(f"{API}/workflows/{{workflow_id}}/results", tags=["orchestration"])
    async def workflow_results(workflow_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_results, credential=credential(authorization),
                                       workflow_id=workflow_id)

    @app.get(f"{API}/workflows/{{workflow_id}}/events", tags=["orchestration"])
    async def workflow_events(workflow_id: str, after: int = Query(default=0, ge=0),
                              limit: int = Query(default=100, ge=1, le=500),
                              authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.list_events, credential=credential(authorization),
                                       workflow_id=workflow_id, after_seq=after, limit=limit)

    # ------------------------------------------------------------ approvals
    @app.get(f"{API}/approvals", tags=["orchestration"])
    async def list_approvals(case_id: str, status: str | None = None, offset: int = 0, limit: int = 50,
                             authorization: str | None = Header(default=None)):
        _page(offset, limit)
        return await run_in_threadpool(approvals.list, credential=credential(authorization), case_id=case_id,
                                       status=status, offset=offset, limit=limit)

    @app.get(f"{API}/approvals/{{approval_id}}", tags=["orchestration"])
    async def get_approval(approval_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(approvals.get, credential=credential(authorization), approval_id=approval_id)

    async def _decide(approval_id, request, authorization, decision):
        body = await json_body(request)
        return await run_in_threadpool(engine.decide_approval, credential=credential(authorization),
                                       approval_id=approval_id, decision=decision, comment=body.get("comment"),
                                       expected_subject_sha256=body.get("expected_subject_sha256"))

    @app.post(f"{API}/approvals/{{approval_id}}/approve", tags=["orchestration"])
    async def approve(approval_id: str, request: Request, authorization: str | None = Header(default=None)):
        return await _decide(approval_id, request, authorization, "APPROVED")

    @app.post(f"{API}/approvals/{{approval_id}}/reject", tags=["orchestration"])
    async def reject(approval_id: str, request: Request, authorization: str | None = Header(default=None)):
        return await _decide(approval_id, request, authorization, "REJECTED")

    # ------------------------------------------------------------ shared context
    @app.get(f"{API}/cases/{{case_id}}/context", tags=["orchestration"])
    async def get_context(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(context.get, credential=credential(authorization), case_id=case_id,
                                       version=version)

    @app.get(f"{API}/cases/{{case_id}}/context/history", tags=["orchestration"])
    async def context_history(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(context.history, credential=credential(authorization), case_id=case_id)

    # ------------------------------------------------------------ real-time stream
    @app.get(f"{API}/cases/{{case_id}}/events/live", tags=["orchestration"])
    async def live_events(case_id: str, request: Request, after: int = Query(default=0, ge=0),
                          authorization: str | None = Header(default=None)):
        """Server-sent events: the same case-scoped events as the WebSocket stream, over plain HTTP (Module 13).

        For deployments whose ASGI server has no WebSocket support. Authenticated with the Authorization header;
        membership of the case is re-checked every few seconds and the stream ends when it is revoked.
        """
        from fastapi.responses import StreamingResponse
        import json as _json
        value = credential(authorization)
        user = await run_in_threadpool(guard.require, value, case_id, READ)

        async def body():
            last, checked, beat = after, time.monotonic(), time.monotonic()
            yield f"event: subscribed\ndata: {_json.dumps({'case_id': case_id, 'principal': user.user_id})}\n\n"
            while True:
                if await request.is_disconnected():
                    return
                if time.monotonic() - checked > 5:
                    try:
                        await run_in_threadpool(guard.require_principal, user.user_id, case_id, READ)
                    except AuthorizationDenied:
                        yield "event: error\ndata: {\"error\": \"ACCESS_DENIED\"}\n\n"
                        return
                    checked = time.monotonic()
                events = await run_in_threadpool(orchestration.events.list, case_id, after_seq=last, limit=200)
                for event in events:
                    last = event["seq"]
                    yield f"id: {last}\nevent: event\ndata: {_json.dumps(event, default=str)}\n\n"
                if time.monotonic() - beat > 15:
                    beat = time.monotonic()
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.5 if events else 1.0)

        return StreamingResponse(body(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.websocket(f"{API}/cases/{{case_id}}/stream")
    async def stream(websocket: WebSocket, case_id: str):
        """Case-scoped live events. Authenticate with the Authorization header, or with a first message
        ``{"type": "auth", "token": "...", "after": <seq>}`` within 5 s (browsers cannot set WS headers).
        Membership is re-checked while streaming; revocation closes the socket with code 4403."""
        await websocket.accept()
        try:
            raw = websocket.headers.get("authorization")
            after = 0
            if raw and raw.startswith("Bearer "):
                value = raw[7:]
            else:
                message = await asyncio.wait_for(websocket.receive_json(), timeout=5)
                if not isinstance(message, dict) or message.get("type") != "auth" or \
                        not isinstance(message.get("token"), str):
                    raise AuthorizationDenied()
                value = message["token"]
                after = int(message.get("after") or 0)
            user = await run_in_threadpool(guard.require, value, case_id, READ)
        except (TrinetraError, asyncio.TimeoutError, ValueError, TypeError, WebSocketDisconnect):
            try:
                await websocket.send_json({"type": "error", "error": "ACCESS_DENIED"})
                await websocket.close(code=4403)
            except Exception:
                pass
            return
        loop = asyncio.get_running_loop()
        inbox: asyncio.Queue = asyncio.Queue(maxsize=1000)

        def deliver(event):
            def put():
                if inbox.full():
                    inbox.get_nowait()  # slow consumer: drop oldest; it can resync from the events endpoint
                inbox.put_nowait(event)
            loop.call_soon_threadsafe(put)

        sub = orchestration.events.subscribe(case_id, deliver)
        checked = time.monotonic()
        try:
            await websocket.send_json({"type": "subscribed", "case_id": case_id, "principal": user.user_id})
            for event in await run_in_threadpool(orchestration.events.list, case_id, after_seq=after, limit=500):
                await websocket.send_json({"type": "event", "event": event})
            while True:
                try:
                    event = await asyncio.wait_for(inbox.get(), timeout=5)
                except asyncio.TimeoutError:
                    event = None
                if time.monotonic() - checked > 5 or event is not None:
                    await run_in_threadpool(guard.require_principal, user.user_id, case_id, READ)
                    checked = time.monotonic()
                if event is not None and event["seq"] > after:
                    await websocket.send_json({"type": "event", "event": event})
        except AuthorizationDenied:
            try:
                await websocket.send_json({"type": "error", "error": "ACCESS_DENIED"})
                await websocket.close(code=4403)
            except Exception:
                pass
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            orchestration.events.unsubscribe(case_id, sub)
