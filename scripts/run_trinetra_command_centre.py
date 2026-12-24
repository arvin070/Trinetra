"""Run the TRINETRA API for the Investigation Command Centre (program Module 13).

Production: the host supplies its identity adapter, case adapter and secret manager and calls
``dfap.trinetra.bootstrap.build_services(..., command_centre=True)``; this script is not used.

Synthetic demonstration (``--demo``, requires ``TRINETRA_DEMO_MODE=true``):

* mock identities (investigators, legal officer, supervisor, administrator). Their access tokens are
  generated randomly at start-up - none is hard-coded - and written to ``<data_dir>/demo-tokens.txt``
  (mode 0600); the file path is printed, the tokens are not;
* the audit key comes from ``TRINETRA_AUDIT_KEY``; if it is unset, a random demo key is created once in
  ``<data_dir>/demo-audit.key`` (mode 0600) so the audit chain stays verifiable across restarts;
* ``--seed-synthetic`` creates a TRINETRA-managed case labelled SYNTHETIC DEMO and stages the synthetic
  timeline files (dfap.trinetra.timeline.synthetic) as admission requests by an investigator. Nothing is
  admitted automatically: a designated approver admits them in the Command Centre.

Every page of the Command Centre shows a banner while demo mode is on.

Module 15 options:

* ``--local-identity``: TRINETRA accounts instead of mock tokens - six demo accounts (two investigators,
  legal officer, supervisor, auditor, administrator) with random passwords written once to
  ``<data_dir>/demo-accounts.txt`` (mode 0600). Approver, auditor and administrator roles must enrol MFA at
  first sign-in. Evidence originals and backups are encrypted with demo keyrings created once in
  ``<data_dir>/demo-evidence.keys`` and ``demo-backup.keys`` (mode 0600).
* ``--ssl-certfile`` / ``--ssl-keyfile``: serve the API over HTTPS.
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEMO_USERS = ["inv-001", "inv-002", "legal-001", "sup-001", "admin-001"]


def _private_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--demo", action="store_true", help="synthetic demonstration mode (mock identities)")
    ap.add_argument("--seed-synthetic", action="store_true", help="create a labelled synthetic case and stage files")
    ap.add_argument("--seed-size", choices=["small", "medium", "large"], default="small",
                    help="synthetic dataset size (small: 289 records, medium: 1,031, large: 4,133)")
    ap.add_argument("--seed-complete", action="store_true",
                    help="also admit, ingest, run the standard workflow and the gap analysis (automated demo seeding)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--local-identity", action="store_true", help="TRINETRA accounts, sessions and MFA (Module 15)")
    ap.add_argument("--ssl-certfile")
    ap.add_argument("--ssl-keyfile")
    args = ap.parse_args(argv)
    if not args.demo:
        sys.exit("Only --demo is supported by this launcher; production hosts call build_services(command_centre=True).")
    if os.environ.get("TRINETRA_DEMO_MODE", "").lower() != "true":
        sys.exit("Set TRINETRA_DEMO_MODE=true to run the synthetic demonstration.")

    from dataclasses import replace
    from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
    from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
    from dfap.trinetra.bootstrap import build_services
    from dfap.trinetra.config import get_settings

    settings = get_settings()
    data_dir = Path(settings.data_dir)
    key = settings.audit_key
    if not key:
        key_file = data_dir / "demo-audit.key"
        if not key_file.exists():
            _private_write(key_file, secrets.token_hex(32))
        key = key_file.read_text().strip().encode()
    settings = replace(settings, audit_key=key)

    if args.local_identity:
        services, tokens, ids, seeding_sessions = _local_identity(settings, data_dir)
        note = f"local accounts in {data_dir / 'demo-accounts.txt'}"
    else:
        tokens = {f"demo-{u}-{secrets.token_urlsafe(18)}": u for u in DEMO_USERS}
        ids = {u: u for u in DEMO_USERS}
        token_file = data_dir / "demo-tokens.txt"
        _private_write(token_file, "# SYNTHETIC DEMO ONLY - regenerated at every start\n" +
                       "".join(f"{u}\t{t}\n" for t, u in tokens.items()))
        services = build_services(auth=MockAuthAdapter(tokens=tokens), cases=MockCaseAdapter(),
                                  grant_lookup=lambda g: None, settings=settings, command_centre=True)
        note = f"mock identities. Tokens written to {token_file}"
    if args.seed_synthetic:
        seed(services, tokens, ids, size=args.seed_size, complete=args.seed_complete)
    if args.local_identity:   # the internal seeding sessions end as soon as seeding is done
        for sid in seeding_sessions:
            services.security.identity.revoke(sid, "demo-launcher", "SEEDING_COMPLETE")
    print(f"[TRINETRA] SYNTHETIC DEMONSTRATION MODE - {note}")
    import uvicorn
    from dfap.trinetra.serve import app as build_app   # includes /health/live, /health/ready, /metrics (Module 17)
    uvicorn.run(build_app(services), host=args.host, port=args.port, log_level="warning",
                ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile)


LOCAL_USERS = [("inv-001", "inv.sharma", "Investigator Sharma", "INVESTIGATOR"),
               ("inv-002", "inv.patel", "Investigator Patel", "INVESTIGATOR"),
               ("legal-001", "legal.verma", "Legal Officer Verma", "LEGAL_OFFICER"),
               ("sup-001", "sup.menon", "Supervisor Menon", "SUPERVISOR"),
               ("aud-001", "audit.rao", "Auditor Rao", "AUDITOR"),
               ("admin-001", "admin.sys", "Administrator", "ADMIN")]


def _local_identity(settings, data_dir):
    from dataclasses import replace
    from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
    from dfap.trinetra.bootstrap import build_services
    from dfap.trinetra.security.crypto import generate_key
    keys = {}
    for name, field in (("demo-evidence.keys", "evidence_key_file"), ("demo-backup.keys", "backup_key_file")):
        path = data_dir / name
        if not path.exists():
            _private_write(path, f"d1:{generate_key()}\n")
        keys[field] = str(path)
    settings = replace(settings, **keys)
    services = build_services(auth=None, cases=MockCaseAdapter(), grant_lookup=lambda g: None, settings=settings,
                              command_centre=True, local_identity=True)
    store = services.security.identity
    accounts = data_dir / "demo-accounts.txt"
    existing = {u["username"]: u for u in store.list_users()}
    lines, ids = [], {}
    for logical, username, display, role in LOCAL_USERS:
        if username not in existing:
            password = secrets.token_urlsafe(12) + "Aa1!"
            existing[username] = store.create_user("demo-launcher", username=username, display_name=display, role=role,
                                                   password=password, must_change_password=False)
            lines.append(f"{username}\t{role}\t{password}\n")
        ids[logical] = existing[username]["user_id"]
    if lines:
        prev = accounts.read_text() if accounts.exists() else "# SYNTHETIC DEMO ONLY - shown once; change after sign-in\n"
        _private_write(accounts, prev + "".join(lines))
    # internal seeding sessions (never printed or written), revoked right after seeding
    tokens, sessions = {}, []
    for logical, uid in ids.items():
        token, session = store._new_session(uid, None, "launcher")
        tokens[token] = logical
        sessions.append(session["session_id"])
    return services, tokens, ids, sessions


SEED_SIZES = {"small": dict(people=6, days=21), "medium": dict(people=12, days=42), "large": dict(people=24, days=84)}


def seed(services, tokens, ids=None, size="small", complete=False):
    from dfap.trinetra.timeline.synthetic import generate
    ids = ids or {u: u for u in DEMO_USERS}
    by_user = {u: t for t, u in tokens.items()}
    reg = services.command.cases
    sup = services.engine.guard.authenticate(by_user["sup-001"])
    existing = [c for c in reg.visible_cases(sup) if c["case_number"] == "SYN-DEMO-0001"]
    if existing:
        case_id = existing[0]["case_id"]
    else:
        case = reg.create(sup, case_number="SYN-DEMO-0001", title="SYNTHETIC DEMO - telecom and payment links",
                          description="Synthetic demonstration case: generated records, fabricated identities.",
                          lead_user=ids["inv-001"], objectives=["Establish contact and payment links between the synthetic subjects."])
        case_id = case["case_id"]
        for user, role in (("inv-002", "INVESTIGATOR"), ("legal-001", "LEGAL_REVIEWER"), ("admin-001", "OBSERVER"),
                           ("aud-001", "OBSERVER")):
            if user in ids:
                reg.assign(sup, case_id, user_id=ids[user], case_role=role)
    staged = {r["source_name"] for r in services.command.admission.list(credential=by_user["inv-001"], case_id=case_id)}
    files, _ = generate(**SEED_SIZES[size])
    for name, (raw, opts) in files.items():
        if name in staged:
            continue
        opts = dict(opts)
        services.command.admission.request(credential=by_user["inv-001"], case_id=case_id, source_name=name, raw=raw,
                                           evidence_basis="SYNTHETIC", authority_reference="SYNTHETIC-DEMO-DATASET",
                                           declared_domain=opts.pop("declared_domain", None), options=opts)
    print(f"[TRINETRA] Synthetic case {case_id} ready; {len(files)} files staged for admission.", flush=True)
    if complete:
        _complete(services, by_user, case_id)


def _complete(services, by_user, case_id):
    """Automated demo seeding: the decisions below are labelled as such in their notes and in the audit trail."""
    import time
    adm, eng = services.command.admission, services.engine
    jobs = []
    for r in adm.list(credential=by_user["inv-001"], case_id=case_id):
        if r["status"] == "PENDING":
            adm.decide(credential=by_user["legal-001"], case_id=case_id, request_id=r["request_id"], decision="APPROVE",
                       note="SYNTHETIC DEMO SEEDING - automated by the demo launcher, not a human legal review.")
        if r["status"] in {"PENDING", "APPROVED"}:
            jobs.append(adm.ingest(credential=by_user["inv-001"], case_id=case_id, request_id=r["request_id"])["job"]["job_id"])
    while jobs and any(eng.get_job(credential=by_user["inv-001"], case_id=case_id, job_id=j)["status"] in
                       {"QUEUED", "RUNNING"} for j in jobs):
        time.sleep(0.2)
    orc = services.orchestration
    wf = orc.engine.create_workflow(credential=by_user["inv-001"], request={
        "case_id": case_id, "workflow": "STANDARD_INVESTIGATION", "objective": "Synthetic demo seeding"})
    while orc.engine.get_workflow(credential=by_user["inv-001"], workflow_id=wf["workflow_id"])["status"] not in \
            {"COMPLETED", "FAILED", "BLOCKED", "CANCELLED", "WAITING_FOR_APPROVAL"}:
        time.sleep(0.2)
    orc.ldra.analyse(credential=by_user["inv-001"], case_id=case_id)
    print(f"[TRINETRA] Synthetic case {case_id}: {len(jobs)} files ingested, workflow {wf['workflow_id']} run, "
          "gap analysis created.", flush=True)


if __name__ == "__main__":
    main()
