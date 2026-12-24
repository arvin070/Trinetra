"""HTTP client helpers that drive TRINETRA exactly as the Command Centre does (program Modules 17-18).

``Api`` talks to a running deployment over HTTP (urllib, standard library only); ``InProcessApi`` wraps a FastAPI
``TestClient`` with the same interface, so one validation driver runs against a container stack and in the test
suite. ``activate`` performs a first sign-in: forced password change and TOTP enrolment (the code is computed from
the enrolment secret, standing in for an authenticator app).
"""
from __future__ import annotations

import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from dfap.trinetra.security.passwords import current_step, totp

PREFIX = "/api/trinetra/v1"


class ApiError(RuntimeError):
    def __init__(self, method, path, status, payload):
        super().__init__(f"{method} {path} -> {status}: {str(payload)[:300]}")
        self.status, self.payload = status, payload


class _Base:
    def raw(self, method, path, token=None, body=None, raw=None, query=None):   # -> (status, headers, bytes)
        raise NotImplementedError

    def call(self, method, path, token=None, body=None, raw=None, query=None, expect=(200, 201, 202)):
        status, _, content = self.raw(method, path, token, body, raw, query)
        try:
            out = json.loads(content) if content else None
        except ValueError:
            out = content
        if status not in expect:
            raise ApiError(method, path, status, out)
        return status, out


class Api(_Base):
    def __init__(self, base, log=print):
        self.base, self.log = base.rstrip("/") + PREFIX, log

    def raw(self, method, path, token=None, body=None, raw=None, query=None):
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data, headers = None, {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if raw is not None:
            data, headers["Content-Type"] = raw, "application/octet-stream"
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        for attempt in range(6):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 5:   # rate limits are part of the deployment: wait as told
                    wait = int(e.headers.get("Retry-After") or 15)
                    self.log(f"rate limited on {path}; waiting {wait}s")
                    time.sleep(max(wait, 15))
                    continue
                return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
        raise AssertionError("unreachable")


class InProcessApi(_Base):
    def __init__(self, test_client):
        self.client = test_client

    def raw(self, method, path, token=None, body=None, raw=None, query=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        kw = {"params": query or None, "headers": headers}
        if raw is not None:
            kw["content"], headers["Content-Type"] = raw, "application/octet-stream"
        elif body is not None:
            kw["json"] = body
        r = self.client.request(method, PREFIX + path, **kw)
        return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content


def strong() -> str:
    return secrets.token_urlsafe(14) + "Aa1!"


def sign_in(api, username, password, secret=None):
    code = totp(secret, current_step()) if secret else None
    st, out = api.call("POST", "/auth/login", body={"username": username, "password": password, "code": code},
                       expect=(200, 401))
    if st == 401 and secret:   # the code of the current step may already have been used: take the next one
        time.sleep(1)
        out = api.call("POST", "/auth/login", body={"username": username, "password": password,
                                                    "code": totp(secret, current_step() + 1)})[1]
    elif st == 401:
        raise RuntimeError(f"sign-in failed for {username}: {out}")
    return out


def activate(api, username, password, needs_mfa):
    """First sign-in: change the temporary password and enrol MFA where the role requires it."""
    out = sign_in(api, username, password)
    new = password
    if out["session"]["restriction"] == "PASSWORD_CHANGE_REQUIRED":
        new = strong()
        api.call("POST", "/auth/password", out["token"], {"current": password, "new": new})
        out = sign_in(api, username, new)
    secret = None
    if out["session"]["restriction"] == "MFA_ENROLLMENT_REQUIRED" or (needs_mfa and not out["user"]["mfa_enabled"]):
        enrol = api.call("POST", "/auth/mfa/enroll", out["token"])[1]
        secret = enrol["secret"]
        api.call("POST", "/auth/mfa/confirm", out["token"], {"code": totp(secret, current_step())})
        time.sleep(1)
        out = sign_in(api, username, new, secret)
    assert out["session"]["scope"] == "FULL", out["session"]
    return out["token"], new, secret
