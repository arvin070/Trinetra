"""End-to-end validation of a running TRINETRA deployment through its public gateway (program Module 17, M17.13/15).

Drives only the HTTP API, exactly as the Command Centre does, with synthetic data:

 1. bootstrap administrator: first sign-in -> forced password change -> MFA enrolment (TOTP computed from the
    enrolment secret, standing in for an authenticator app) -> full sign-in with a code;
 2. administrator creates investigator, legal officer and supervisor accounts (approver roles enrol MFA);
 3. supervisor creates a case and assigns the team;
 4. investigator uploads synthetic evidence for admission; the legal officer admits it; the investigator ingests it;
 5. the STANDARD_INVESTIGATION workflow runs every agent through orchestration;
 6. graph, timeline, evidence integrity, custody, the AI assistant and the generated report draft are read back;
 7. results (and the admin/user passwords, which are synthetic and written 0600) go to --out.

    python scripts/deploy_validate.py --url http://127.0.0.1:8080 --admin-password-file deploy/secrets/bootstrap_admin_password
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dfap.trinetra.security.passwords import current_step, totp  # noqa: E402
from dfap.trinetra.timeline.synthetic import generate  # noqa: E402


class Api:
    def __init__(self, base):
        self.base = base.rstrip("/") + "/api/trinetra/v1"

    def call(self, method, path, token=None, body=None, raw=None, query=None, expect=(200, 201, 202)):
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
                    status, payload = r.status, r.read()
            except urllib.error.HTTPError as e:
                status, payload = e.code, e.read()
                if status == 429 and attempt < 5:   # rate limits are part of the deployment: wait as told
                    wait = int(e.headers.get("Retry-After") or 15)
                    print(f"[validate] rate limited on {path}; waiting {wait}s", flush=True)
                    time.sleep(max(wait, 15))
                    continue
            break
        out = json.loads(payload) if payload else None
        if status not in expect:
            raise RuntimeError(f"{method} {path} -> {status}: {str(out)[:300]}")
        return status, out


def strong():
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


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--admin", default="admin")
    ap.add_argument("--admin-password-file", required=True)
    ap.add_argument("--out", default="deploy/var/validation.json")
    a = ap.parse_args(argv)
    api, report, t0 = Api(a.url), {"steps": []}, time.time()

    def step(name, detail):
        report["steps"].append({"step": name, "at_s": round(time.time() - t0, 1), **detail})
        print(f"[validate] {name}: {json.dumps(detail)[:200]}", flush=True)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    saved = {}

    def save(**kw):   # synthetic credentials are written (0600) as soon as they exist, so a failure cannot lose them
        saved.update(kw)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({**report, **saved}, f, indent=1)

    admin_pw = Path(a.admin_password_file).read_text().strip()
    admin_tok, admin_pw, admin_secret = activate(api, a.admin, admin_pw, True)
    save(admin_password=admin_pw, admin_mfa_secret=admin_secret)
    step("bootstrap_admin", {"password_changed": True, "mfa_enrolled": bool(admin_secret)})
    team, creds = {}, {}
    for username, role in (("val.inv", "INVESTIGATOR"), ("val.legal", "LEGAL_OFFICER"), ("val.sup", "SUPERVISOR")):
        pw = strong()
        api.call("POST", "/admin/users", admin_tok, {"username": username, "display_name": username, "role": role,
                                                     "password": pw, "must_change_password": True})
        tok, pw, secret = activate(api, username, pw, role != "INVESTIGATOR")
        team[role], creds[username] = tok, {"role": role, "password": pw, "mfa": bool(secret), "mfa_secret": secret}
        save(synthetic_credentials=creds)
    step("accounts", {u: {"role": c["role"], "mfa": c["mfa"]} for u, c in creds.items()})
    inv, legal, sup = team["INVESTIGATOR"], team["LEGAL_OFFICER"], team["SUPERVISOR"]
    me = {r: api.call("GET", "/me", t)[1]["user_id"] for r, t in team.items()}
    case = api.call("POST", "/cases", sup, {"case_number": f"VAL-{int(time.time())}", "title": "Deployment validation "
                                            "(synthetic)", "description": "Synthetic validation case", "lead_user":
                                            me["INVESTIGATOR"], "objectives": ["Validate the deployment"]})[1]
    cid = case["case_id"]
    api.call("POST", f"/cases/{cid}/members", sup, {"user_id": me["LEGAL_OFFICER"], "case_role": "LEGAL_REVIEWER"})
    step("case", {"case_id": cid})
    files, _ = generate()
    jobs = []
    for name, (raw, opts) in files.items():
        q = {"source_name": name, "evidence_basis": "SYNTHETIC", "authority_reference": "DEPLOYMENT-VALIDATION"}
        for k in ("declared_domain", "source_timezone"):
            if opts.get(k):
                q[k] = opts[k]
        r = api.call("POST", f"/cases/{cid}/admissions", inv, raw=raw, query=q)[1]
        api.call("POST", f"/cases/{cid}/admissions/{r['request_id']}/decision", legal,
                 {"decision": "APPROVE", "note": "Synthetic validation file admitted."})
        jobs.append(api.call("POST", f"/cases/{cid}/admissions/{r['request_id']}/ingest", inv)[1]["job"]["job_id"])
    while any(api.call("GET", f"/cases/{cid}/jobs/{j}", inv)[1]["status"] in {"QUEUED", "RUNNING"} for j in jobs):
        time.sleep(0.5)
    ev = api.call("GET", f"/cases/{cid}/evidence", inv)[1]
    recs = api.call("GET", f"/cases/{cid}/records", inv, query={"limit": 1})[1]["total"]
    step("evidence", {"items": len(ev), "statuses": sorted({e["status"] for e in ev}), "records": recs})
    wf = api.call("POST", "/workflows", inv, {"case_id": cid, "workflow": "STANDARD_INVESTIGATION",
                                              "objective": "deployment validation"})[1]
    while True:
        w = api.call("GET", f"/workflows/{wf['workflow_id']}", inv)[1]
        if w["status"] in {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL"}:
            break
        time.sleep(1)
    step("workflow", {"status": w["status"], "elapsed_since_validation_start_s": round(time.time() - t0, 1)})
    g = api.call("GET", f"/cases/{cid}/graph", inv)[1]
    tl = api.call("GET", f"/cases/{cid}/timeline/summary", inv)[1]
    integ = api.call("POST", f"/cases/{cid}/verification/integrity", inv, {})[1]
    cust = api.call("GET", f"/cases/{cid}/verification/custody/verify", inv)[1]
    ans = api.call("POST", f"/cases/{cid}/assistant/query", inv, {"question": "Summarize the case",
                                                                  "mode": "deterministic"})[1]
    reports = api.call("GET", f"/cases/{cid}/reports", inv)[1]
    step("analysis", {"graph_nodes": g.get("nodes"), "graph_edges": g.get("edges"),
                      "timeline_events": tl["summary"]["events"],
                      "integrity": sorted({r["result"] for r in integ["results"]}),
                      "custody_valid": cust.get("valid"), "assistant_claims": len(ans["claims"]),
                      "assistant_citations_verified": all(c["status"] == "VERIFIED" for c in ans["citations"].values()),
                      "reports": [(r["report_number"], r["status"]) for r in reports]})
    report["case_id"], report["ok"] = cid, (w["status"] == "WAITING_FOR_APPROVAL" and recs > 0 and
                                            set(r["result"] for r in integ["results"]) == {"VERIFIED"} and
                                            bool(cust.get("valid")) and tl["summary"]["events"] > 0)
    save()
    print(json.dumps({"ok": report["ok"], "case_id": cid, "steps": len(report["steps"])}))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
