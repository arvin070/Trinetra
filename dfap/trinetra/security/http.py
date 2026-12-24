"""HTTP hardening for the TRINETRA API (program Module 15, M15.06/M15.07).

* Security headers on every response: ``X-Content-Type-Options: nosniff``, ``X-Frame-Options: DENY``,
  ``Referrer-Policy: no-referrer``, ``Content-Security-Policy: default-src 'none'; frame-ancestors 'none'``
  (the API serves JSON and files, never pages), ``Cross-Origin-Resource-Policy: same-origin``,
  ``Permissions-Policy`` with every powerful feature off, ``Cache-Control: no-store`` (responses carry case
  data), and ``Strict-Transport-Security`` when the request arrived over HTTPS.
* HTTPS enforcement (``TRINETRA_REQUIRE_HTTPS``): plain-HTTP requests are refused with 403, except from the
  loopback interface (the local gateway). ``X-Forwarded-Proto`` is honoured only with
  ``TRINETRA_TRUST_FORWARDED_PROTO`` (a TLS-terminating proxy you control).
* Per-client request limit (``TRINETRA_CLIENT_RATE_PER_MINUTE``): a sliding window per client address,
  before authentication, so unauthenticated floods are limited too (credential-based limits stay per route).
* Cookies are never read: the API authenticates only with the ``Authorization`` header, so browsers cannot
  attach credentials to a cross-site request (CSRF does not apply). A request that carries a cookie and
  no Authorization header is simply unauthenticated.
"""
from __future__ import annotations

from fastapi.responses import JSONResponse

from dfap.trinetra.errors import CapacityExceeded

HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
DOCS = {"/docs", "/redoc", "/docs/oauth2-redirect"}
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def client_address(request, trust_forwarded: bool = False) -> str:
    if trust_forwarded:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


def is_https(request, trust_forwarded: bool) -> bool:
    if request.url.scheme == "https":
        return True
    return trust_forwarded and request.headers.get("x-forwarded-proto", "").lower() == "https"


class SelectiveGZip:
    """gzip for API responses of at least 1 KiB (M16: JSON payloads shrink roughly 5-10x), except sign-in routes -
    whose responses mix a session token with reflected input (BREACH) - and server-sent event streams."""

    NO_COMPRESS = ("/api/trinetra/v1/auth/",)

    def __init__(self, app, minimum_size: int = 1024):
        from starlette.middleware.gzip import GZipMiddleware
        self.app, self.gzip = app, GZipMiddleware(app, minimum_size=minimum_size, compresslevel=5)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope.get("path", "").startswith(self.NO_COMPRESS):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def install(app, settings=None, *, client_limiter=None):
    app.add_middleware(SelectiveGZip)
    trust = bool(getattr(settings, "trust_forwarded_proto", False))
    require_https = bool(getattr(settings, "require_https", False))

    @app.middleware("http")
    async def security_headers(request, call_next):
        secure = is_https(request, trust)
        client = client_address(request, trust)
        if require_https and not secure and client not in LOOPBACK:
            response = JSONResponse({"error": "HTTPS_REQUIRED", "detail": "Use HTTPS"}, 403)
        else:
            try:
                if client_limiter is not None and request.url.path.startswith("/api/"):
                    client_limiter.check("client:" + client)
                response = await call_next(request)
            except CapacityExceeded:
                response = JSONResponse({"error": "RATE_LIMITED", "detail": "Too many requests"}, 429,
                                        headers={"Retry-After": "60"})
        for k, v in HEADERS.items():
            if k == "Content-Security-Policy" and request.url.path in DOCS:
                continue   # the interactive API docs page needs its own scripts
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response
    return app


__all__ = ["install", "HEADERS", "client_address", "is_https"]
