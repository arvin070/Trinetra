"""Opt-in TRINETRA application; never mounts unauthenticated legacy routes.

``create_app(service)`` keeps the original M01 contract. Additional services
(universal ingestion engine, fusion agent, entity resolution agent,
orchestration engine) are mounted only when the host passes them in. Every route authenticates with a
bearer credential resolved by the host's AuthAdapter.
"""
import asyncio
import json

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from dfap.trinetra import PRODUCT_NAME, __version__
from dfap.trinetra.errors import AuthenticationRequired, CapacityExceeded, ValidationFailed, \
    install_exception_handlers
from dfap.trinetra.ingestion import CaseIngestionService
from dfap.trinetra.log import log_context

API = "/api/trinetra/v1"


def _token(authorization):
    if not authorization or not authorization.startswith("Bearer "):
        raise AuthenticationRequired()
    return authorization[7:]


async def _read_body(request: Request, limit: int) -> bytes:
    # Stream-count even when Content-Length is absent or dishonest.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "Source byte limit exceeded")
        raw.extend(chunk)
    return bytes(raw)


def create_app(service: CaseIngestionService | None = None, *, engine=None, fusion=None,
               resolution=None, orchestration=None, rate_per_minute: int | None = None, graph=None,
               behaviour=None, anomaly=None, timeline=None, ldra=None, verification=None,
               reporting=None, command=None, assistant=None, security=None) -> FastAPI:
    app = FastAPI(title=PRODUCT_NAME, version=__version__)
    install_exception_handlers(app)
    # M15: security headers on every response; HTTPS enforcement and the per-client limit when configured
    from dfap.trinetra.security import http as security_http
    _settings = getattr(security, "settings", None) or getattr(engine, "settings", None)
    _client_limiter = None
    if security is not None:
        from dfap.trinetra.orchestration.api import RateLimiter
        _client_limiter = RateLimiter(_settings.client_rate_per_minute)
    security_http.install(app, _settings, client_limiter=_client_limiter)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", "")[:64] or None
        with log_context(request_id=request_id, path=request.url.path):
            response = await call_next(request)
        response.headers["X-Trinetra-Product"] = PRODUCT_NAME
        return response

    if service is not None:
        _mount_m01(app, service)
    if engine is not None:
        _mount_engine(app, engine)
    if fusion is not None:
        _mount_fusion(app, fusion)
    if resolution is not None:
        from dfap.trinetra.orchestration.api import RateLimiter
        app.state.er_limiter = RateLimiter(rate_per_minute or 600)
        _mount_resolution(app, resolution)
    graph = graph or (getattr(orchestration, "graph", None) if orchestration is not None else None)
    if graph is not None:
        from dfap.trinetra.graph.api import mount_graph
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_graph(app, graph, token=_token, json_body=_json_body, limiter=RateLimiter(rate_per_minute or 600))
    behaviour = behaviour or (getattr(orchestration, "behaviour", None) if orchestration is not None else None)
    if behaviour is not None:
        from dfap.trinetra.behaviour.api import mount_behaviour
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_behaviour(app, behaviour, token=_token, json_body=_json_body, limiter=RateLimiter(rate_per_minute or 600))
    anomaly = anomaly or (getattr(orchestration, "anomaly", None) if orchestration is not None else None)
    if anomaly is not None:
        from dfap.trinetra.anomaly.api import mount_anomaly
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_anomaly(app, anomaly, token=_token, json_body=_json_body, limiter=RateLimiter(rate_per_minute or 600))
    timeline = timeline or (getattr(orchestration, "timeline", None) if orchestration is not None else None)
    if timeline is not None:
        from dfap.trinetra.orchestration.api import RateLimiter
        from dfap.trinetra.timeline.api import mount_timeline
        mount_timeline(app, timeline, token=_token, json_body=_json_body, limiter=RateLimiter(rate_per_minute or 600))
    ldra = ldra or (getattr(orchestration, "ldra", None) if orchestration is not None else None)
    if ldra is not None:
        from dfap.trinetra.ldra.api import mount_ldra
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_ldra(app, ldra, token=_token, json_body=_json_body, read_body=_read_body,
                   limiter=RateLimiter(rate_per_minute or 600))
    verification = verification or (getattr(orchestration, "verification", None) if orchestration is not None else None)
    if verification is not None:
        from dfap.trinetra.custody.api import mount_verification
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_verification(app, verification, token=_token, json_body=_json_body, read_body=_read_body,
                           limiter=RateLimiter(rate_per_minute or 600))
    reporting = reporting or (getattr(orchestration, "reporting", None) if orchestration is not None else None)
    if reporting is not None:
        from dfap.trinetra.orchestration.api import RateLimiter
        from dfap.trinetra.reporting.api import mount_reporting
        mount_reporting(app, reporting, token=_token, json_body=_json_body, limiter=RateLimiter(rate_per_minute or 600))
    if command is not None:
        from dfap.trinetra.command.api import mount_command
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_command(app, command, token=_token, json_body=_json_body, read_body=_read_body,
                      limiter=RateLimiter(rate_per_minute or 600))
    if security is not None:   # Security and privacy (Module 15)
        from dfap.trinetra.orchestration.api import RateLimiter
        from dfap.trinetra.security.api import mount_security
        mount_security(app, security, token=_token, json_body=_json_body,
                       limiter=RateLimiter(rate_per_minute or 600),
                       login_limiter=RateLimiter(security.settings.login_rate_per_minute))
    if assistant is not None:   # AI Investigation Assistant (Module 14)
        from dfap.trinetra.assistant.api import mount_assistant
        from dfap.trinetra.orchestration.api import RateLimiter
        mount_assistant(app, assistant, token=_token, json_body=_json_body,
                        limiter=RateLimiter(rate_per_minute or 600))
    if orchestration is not None:
        from dfap.trinetra.orchestration.api import mount_orchestration
        rate = rate_per_minute or orchestration.engine.settings.api_rate_per_minute
        mount_orchestration(app, orchestration, token=_token, json_body=_json_body, rate_per_minute=rate)
    return app


def _mount_m01(app, service):
    upload_slot = asyncio.Lock()

    @app.post(f"{API}/cases/{{case_id}}/sources")
    async def ingest(case_id: str, request: Request, source_name: str, source_domain: str, grant_id: str,
                     authorization: str | None = Header(default=None)):
        credential = _token(authorization)
        await run_in_threadpool(service.authorize, credential, case_id, "INGEST_DATASET")
        if upload_slot.locked():
            raise CapacityExceeded()
        async with upload_slot:
            raw = await _read_body(request, service.limits.max_bytes)
            return await run_in_threadpool(
                service.ingest, credential=credential, case_id=case_id, source_name=source_name,
                source_domain=source_domain, raw=raw, grant_id=grant_id)

    @app.get(f"{API}/cases/{{case_id}}/batches/{{batch_id}}")
    async def get_batch(case_id: str, batch_id: str, authorization: str | None = Header(default=None)):
        try:
            return await run_in_threadpool(service.get_batch, credential=_token(authorization),
                                          case_id=case_id, batch_id=batch_id)
        except KeyError:
            raise HTTPException(404, "Evidence batch not found") from None


def _mount_engine(app, engine):
    from dfap.trinetra.evidence.schema import IngestionOptions

    @app.post(f"{API}/cases/{{case_id}}/evidence", status_code=202)
    async def upload(case_id: str, request: Request, source_name: str, grant_id: str,
                     declared_domain: str | None = None, source_timezone: str | None = None,
                     day_first: bool | None = None, reference_year: int | None = None,
                     default_country_code: str | None = None, default_currency: str | None = None,
                     field_overrides: str | None = None, authorization: str | None = Header(default=None)):
        credential = _token(authorization)
        await run_in_threadpool(engine.guard.require, credential, case_id, "INGEST_DATASET")
        overrides = {}
        if field_overrides:
            try:
                overrides = json.loads(field_overrides)
            except ValueError:
                raise ValidationFailed("field_overrides must be a JSON object") from None
            if not isinstance(overrides, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                          for k, v in overrides.items()):
                raise ValidationFailed("field_overrides must map field names to header names")
        raw = await _read_body(request, engine.settings.max_upload_bytes)
        options = IngestionOptions(declared_domain=declared_domain, source_timezone=source_timezone,
                                   day_first=day_first, reference_year=reference_year,
                                   default_country_code=default_country_code, default_currency=default_currency,
                                   field_overrides=overrides)
        return await run_in_threadpool(engine.submit, credential=credential, case_id=case_id,
                                       source_name=source_name, raw=raw, grant_id=grant_id, options=options)

    @app.get(f"{API}/cases/{{case_id}}/evidence")
    async def list_evidence(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.list_evidence, credential=_token(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/evidence/{{evidence_id}}")
    async def get_evidence(case_id: str, evidence_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_evidence, credential=_token(authorization), case_id=case_id,
                                       evidence_id=evidence_id)

    @app.get(f"{API}/cases/{{case_id}}/evidence/{{evidence_id}}/original")
    async def get_original(case_id: str, evidence_id: str, authorization: str | None = Header(default=None)):
        raw = await run_in_threadpool(engine.get_original, credential=_token(authorization), case_id=case_id,
                                      evidence_id=evidence_id)
        return Response(raw, media_type="application/octet-stream",
                        headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff"})

    @app.get(f"{API}/cases/{{case_id}}/jobs/{{job_id}}")
    async def get_job(case_id: str, job_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_job, credential=_token(authorization), case_id=case_id,
                                       job_id=job_id)

    @app.get(f"{API}/cases/{{case_id}}/records")
    async def get_records(case_id: str, evidence_id: str | None = None, offset: int = 0, limit: int = 100,
                          include_duplicates: bool = True, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_records, credential=_token(authorization), case_id=case_id,
                                       evidence_id=evidence_id, offset=offset, limit=limit,
                                       include_duplicates=include_duplicates)

    @app.get(f"{API}/cases/{{case_id}}/quarantine")
    async def get_quarantine(case_id: str, evidence_id: str | None = None,
                             authorization: str | None = Header(default=None)):
        return await run_in_threadpool(engine.get_quarantine, credential=_token(authorization), case_id=case_id,
                                       evidence_id=evidence_id)


def _mount_fusion(app, fusion):
    @app.post(f"{API}/cases/{{case_id}}/fusion/runs", status_code=201)
    async def run_fusion(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(fusion.run, credential=_token(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/fusion/runs/{{version}}")
    async def get_run(case_id: str, version: str, authorization: str | None = Header(default=None)):
        number = None if version == "latest" else _int(version)
        return await run_in_threadpool(fusion.get_run, credential=_token(authorization), case_id=case_id,
                                       version=number)

    @app.get(f"{API}/cases/{{case_id}}/fusion/runs")
    async def list_runs(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(fusion.list_runs, credential=_token(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/fusion/calibration")
    async def get_calibration(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(fusion.get_calibration, credential=_token(authorization), case_id=case_id)

    @app.post(f"{API}/cases/{{case_id}}/fusion/calibration", status_code=201)
    async def fit_calibration(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(fusion.fit_calibration, credential=_token(authorization), case_id=case_id,
                                       reason=body.get("reason"))

    @app.post(f"{API}/cases/{{case_id}}/fusion/calibration/withdraw")
    async def withdraw_calibration(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(fusion.withdraw_calibration, credential=_token(authorization),
                                       case_id=case_id, reason=body.get("reason"))

    @app.get(f"{API}/cases/{{case_id}}/fusion/review-queue")
    async def review_queue(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(fusion.review_queue, credential=_token(authorization), case_id=case_id)

    @app.post(f"{API}/cases/{{case_id}}/fusion/correlations/{{correlation_id}}/review")
    async def review(case_id: str, correlation_id: str, request: Request,
                     authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(fusion.review, credential=_token(authorization), case_id=case_id,
                                       correlation_id=correlation_id, decision=body.get("decision"),
                                       reason=body.get("reason"))


def _mount_resolution(app, resolution):
    def _rate(token):
        limiter = getattr(app.state, "er_limiter", None)
        if limiter is not None:
            limiter.check(__import__("hashlib").sha256(token.encode()).hexdigest())
        return token

    def _cred(authorization):
        return _rate(_token(authorization))

    @app.post(f"{API}/cases/{{case_id}}/entities/resolve", status_code=201, tags=["entity-resolution"])
    async def resolve(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.resolve, credential=_cred(authorization), case_id=case_id)

    @app.post(f"{API}/cases/{{case_id}}/entity-resolution/run", status_code=201, tags=["entity-resolution"])
    async def run(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(resolution.resolve, credential=_cred(authorization), case_id=case_id,
                                       mode=body.get("mode", "auto"))

    @app.get(f"{API}/cases/{{case_id}}/entity-resolution/status", tags=["entity-resolution"])
    async def status(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.status, credential=_cred(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/entity-resolution/candidates", tags=["entity-resolution"])
    async def candidates(case_id: str, outcome: str | None = None, entity_id: str | None = None, offset: int = 0,
                         limit: int = 100, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.candidates, credential=_cred(authorization), case_id=case_id,
                                       outcome=outcome, entity_id=entity_id, offset=offset, limit=limit)

    @app.get(f"{API}/cases/{{case_id}}/entity-resolution/conflicts", tags=["entity-resolution"])
    async def conflicts(case_id: str, kind: str | None = None, offset: int = 0, limit: int = 100,
                        authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.conflicts, credential=_cred(authorization), case_id=case_id,
                                       kind=kind, offset=offset, limit=limit)

    @app.get(f"{API}/cases/{{case_id}}/entity-resolution/review-tasks", tags=["entity-resolution"])
    async def review_tasks(case_id: str, status: str | None = None, offset: int = 0, limit: int = 100,
                           authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.review_tasks, credential=_cred(authorization), case_id=case_id,
                                       status=status, offset=offset, limit=limit)

    @app.post(f"{API}/cases/{{case_id}}/entity-resolution/review", status_code=201, tags=["entity-resolution"])
    async def review(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        allowed = {"action", "reason", "entity_ids", "review_id", "mention_ids", "attribute", "value",
                   "supporting_evidence", "gap"}
        if set(body) - allowed:
            raise ValidationFailed(f"Unexpected fields: {sorted(set(body) - allowed)}")
        kwargs = {k: body.get(k) for k in allowed if k in body}
        kwargs.setdefault("action", None)   # M15: missing fields are a 422 from the service, not a server error
        kwargs.setdefault("reason", None)
        return await run_in_threadpool(resolution.review, credential=_cred(authorization), case_id=case_id, **kwargs)

    @app.get(f"{API}/cases/{{case_id}}/entities", tags=["entity-resolution"])
    async def entities(case_id: str, response: Response, entity_type: str | None = None, status: str | None = None,
                       verification: str | None = None, q: str | None = None, offset: int = 0, limit: int = 500,
                       version: int | None = None, fields: str | None = None,
                       authorization: str | None = Header(default=None)):
        # Backward compatible: the body stays a list; the total is in X-Total-Count.
        items, total = await run_in_threadpool(resolution.list_entities, credential=_cred(authorization),
                                               case_id=case_id, entity_type=entity_type, status=status,
                                               verification=verification, q=q, offset=offset, limit=limit,
                                               version=version, with_total=True, fields=fields)
        response.headers["X-Total-Count"] = str(total)
        return items

    @app.get(f"{API}/cases/{{case_id}}/entities/review-queue", tags=["entity-resolution"])
    async def er_queue(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.review_queue, credential=_cred(authorization), case_id=case_id)

    @app.get(f"{API}/cases/{{case_id}}/entities/{{entity_id}}", tags=["entity-resolution"])
    async def entity(case_id: str, entity_id: str, version: int | None = None,
                     authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.get_entity, credential=_cred(authorization), case_id=case_id,
                                       entity_id=entity_id, version=version)

    @app.get(f"{API}/cases/{{case_id}}/entities/{{entity_id}}/evidence", tags=["entity-resolution"])
    async def entity_evidence(case_id: str, entity_id: str, offset: int = 0, limit: int = 100,
                              authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.entity_evidence, credential=_cred(authorization), case_id=case_id,
                                       entity_id=entity_id, offset=offset, limit=limit)

    @app.get(f"{API}/cases/{{case_id}}/entities/{{entity_id}}/history", tags=["entity-resolution"])
    async def entity_history(case_id: str, entity_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(resolution.entity_history, credential=_cred(authorization), case_id=case_id,
                                       entity_id=entity_id)

    @app.post(f"{API}/cases/{{case_id}}/entities/merge", status_code=201, tags=["entity-resolution"])
    async def merge(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(resolution.merge, credential=_cred(authorization), case_id=case_id,
                                       entity_ids=body.get("entity_ids"), reason=body.get("reason"),
                                       review_id=body.get("review_id"))

    @app.post(f"{API}/cases/{{case_id}}/entities/split", status_code=201, tags=["entity-resolution"])
    async def split(case_id: str, request: Request, authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(resolution.split, credential=_cred(authorization), case_id=case_id,
                                       entity_id=body.get("entity_id"), mention_ids=body.get("mention_ids"),
                                       reason=body.get("reason"), review_id=body.get("review_id"))

    @app.post(f"{API}/cases/{{case_id}}/entities/operations/{{operation_id}}/undo", status_code=201,
              tags=["entity-resolution"])
    async def undo(case_id: str, operation_id: str, request: Request,
                   authorization: str | None = Header(default=None)):
        body = await _json_body(request)
        return await run_in_threadpool(resolution.undo, credential=_cred(authorization), case_id=case_id,
                                       operation_id=operation_id, reason=body.get("reason"))


def _int(value):
    try:
        return int(value)
    except ValueError:
        raise ValidationFailed("version must be an integer or 'latest'") from None


async def _json_body(request: Request) -> dict:
    raw = await _read_body(request, 64 * 1024)
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise ValidationFailed("Request body must be JSON") from None
    if not isinstance(body, dict):
        raise ValidationFailed("Request body must be a JSON object")
    return body
