"""Operational endpoints: health, readiness and metrics (program Module 17, M17.08).

* ``GET /health/live``   - the process answers (no dependencies, no authentication, no detail).
* ``GET /health/ready``  - database reachable, every migration applied, audit journal head readable, ingestion
  and orchestration workers running. 200 ``{"status": "ready"}`` or 503 with the names of the failing checks
  (never data). Unauthenticated so container orchestrators can probe it.
* ``GET /metrics``       - Prometheus text format. Requires ``Authorization: Bearer <TRINETRA_METRICS_TOKEN>`` (a
  dedicated scrape token, compared in constant time) or a signed-in user with SYSTEM_AUDIT. Exposes counts only:
  HTTP requests by route template and status class with latency sums, workflows and tasks by status, ingestion
  jobs by status, evidence items, audit journal rows, active sessions and failed sign-ins in the last hour - no
  identifiers, case ids or content.
"""
from __future__ import annotations

import hmac
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import Header, Request
from fastapi.responses import JSONResponse, PlainTextResponse


class RequestMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.count = defaultdict(int)
        self.seconds = defaultdict(float)
        self.started = time.time()

    def observe(self, method, route, status, seconds):
        key = (method, route, f"{status // 100}xx")
        with self._lock:
            self.count[key] += 1
            self.seconds[key] += seconds


def _esc(v) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def mount_ops(app, services, *, metrics_token: str | None = None):
    req = RequestMetrics()
    repo, engine, orc = services.repository, services.engine, services.orchestration

    @app.middleware("http")
    async def count_requests(request: Request, call_next):
        t = time.perf_counter()
        response = await call_next(request)
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        if route.startswith("/api/") or route.startswith("/health") or route == "/metrics":
            req.observe(request.method, route, response.status_code, time.perf_counter() - t)
        return response

    @app.get("/health/live", tags=["operations"])
    async def live():
        return {"status": "alive"}

    def readiness() -> list[str]:
        failing = []
        try:
            with repo.lock:
                repo.connection.execute("SELECT 1").fetchone()
                from dfap.trinetra.db import available_migrations
                applied = {r[0] for r in repo.connection.execute("SELECT version FROM trinetra_schema_migrations")}
                if {v for v, _ in available_migrations()} - applied:
                    failing.append("migrations")
                repo.connection.execute("SELECT value FROM metadata WHERE key='audit_head'").fetchone()
        except Exception:   # noqa: BLE001 - any database failure means not ready
            failing.append("database")
        if getattr(engine._executor, "_shutdown", False):
            failing.append("ingestion_workers")
        oe = getattr(orc, "engine", None)
        workers = [t for t in getattr(oe, "_threads", []) or [] if isinstance(t, threading.Thread)]
        if oe is not None and workers and not any(t.is_alive() for t in workers):
            failing.append("orchestration_workers")
        return failing

    @app.get("/health/ready", tags=["operations"])
    async def ready():
        from starlette.concurrency import run_in_threadpool
        failing = await run_in_threadpool(readiness)
        if failing:
            return JSONResponse({"status": "not_ready", "failing": failing}, 503)
        return {"status": "ready"}

    def authorized(authorization: str | None) -> bool:
        if not authorization or not authorization.startswith("Bearer "):
            return False
        token = authorization[7:]
        if metrics_token and hmac.compare_digest(token.encode(), metrics_token.encode()):
            return True
        try:
            user = engine.guard.authenticate(token)
        except Exception:   # noqa: BLE001 - unauthenticated
            return False
        return "SYSTEM_AUDIT" in user.permissions

    def collect() -> str:
        lines = ["# HELP trinetra_up 1 while the API process runs", "# TYPE trinetra_up gauge", "trinetra_up 1",
                 "# TYPE trinetra_process_start_time_seconds gauge",
                 f"trinetra_process_start_time_seconds {req.started:.0f}",
                 "# HELP trinetra_http_requests_total HTTP requests by route template and status class",
                 "# TYPE trinetra_http_requests_total counter"]
        with req._lock:
            counts, secs = dict(req.count), dict(req.seconds)
        for (m, route, cls), n in sorted(counts.items()):
            lines.append(f'trinetra_http_requests_total{{method="{m}",route="{_esc(route)}",status="{cls}"}} {n}')
        lines += ["# HELP trinetra_http_request_seconds_total Total time spent serving requests",
                  "# TYPE trinetra_http_request_seconds_total counter"]
        for (m, route, cls), s in sorted(secs.items()):
            lines.append(f'trinetra_http_request_seconds_total{{method="{m}",route="{_esc(route)}",status="{cls}"}} '
                         f"{s:.6f}")
        since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        now = datetime.now(timezone.utc).isoformat()
        queries = {
            "trinetra_workflows": ("SELECT status, COUNT(*) FROM trinetra_workflows GROUP BY status", "status"),
            "trinetra_tasks": ("SELECT state, COUNT(*) FROM trinetra_tasks GROUP BY state", "state"),
            "trinetra_ingestion_jobs": ("SELECT status, COUNT(*) FROM trinetra_ingestion_jobs GROUP BY status", "status"),
            "trinetra_evidence_items": ("SELECT status, COUNT(*) FROM trinetra_evidence GROUP BY status", "status"),
        }
        with repo.lock:
            db = repo.connection
            for name, (sql, label) in queries.items():
                lines += [f"# TYPE {name} gauge"]
                for value, n in db.execute(sql).fetchall():
                    lines.append(f'{name}{{{label}="{_esc(value)}"}} {n}')
            lines += ["# TYPE trinetra_audit_journal_rows gauge",
                      f"trinetra_audit_journal_rows {db.execute('SELECT COUNT(*) FROM audit').fetchone()[0]}"]
            try:
                active = db.execute("SELECT COUNT(*) FROM trinetra_sessions WHERE revoked_at IS NULL AND "
                                    "idle_expires_at>?", (now,)).fetchone()[0]
                failed = db.execute("SELECT COUNT(*) FROM trinetra_login_attempts WHERE at>? AND outcome!='SUCCESS'",
                                    (since,)).fetchone()[0]
                lines += ["# TYPE trinetra_active_sessions gauge", f"trinetra_active_sessions {active}",
                          "# TYPE trinetra_failed_signins_last_hour gauge", f"trinetra_failed_signins_last_hour {failed}"]
            except Exception:   # noqa: BLE001 - identity tables absent on host-identity deployments
                pass
        return "\n".join(lines) + "\n"

    @app.get("/metrics", tags=["operations"])
    async def metrics(authorization: str | None = Header(default=None)):
        from starlette.concurrency import run_in_threadpool
        if not await run_in_threadpool(authorized, authorization):
            return JSONResponse({"error": "AUTHENTICATION_REQUIRED", "detail": "Authentication required"}, 401,
                                headers={"WWW-Authenticate": "Bearer"})
        return PlainTextResponse(await run_in_threadpool(collect), media_type="text/plain; version=0.0.4")

    return req


__all__ = ["mount_ops", "RequestMetrics"]
