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
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8100)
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

    tokens = {f"demo-{u}-{secrets.token_urlsafe(18)}": u for u in DEMO_USERS}
    token_file = data_dir / "demo-tokens.txt"
    _private_write(token_file, "# SYNTHETIC DEMO ONLY - regenerated at every start\n" +
                   "".join(f"{u}\t{t}\n" for t, u in tokens.items()))

    services = build_services(auth=MockAuthAdapter(tokens=tokens), cases=MockCaseAdapter(), grant_lookup=lambda g: None,
                              settings=settings, command_centre=True)
    if args.seed_synthetic:
        seed(services, tokens)
    print(f"[TRINETRA] SYNTHETIC DEMONSTRATION MODE - mock identities. Tokens written to {token_file}")
    import uvicorn
    uvicorn.run(services.app(), host=args.host, port=args.port, log_level="warning")


def seed(services, tokens):
    from dfap.trinetra.timeline.synthetic import generate
    by_user = {u: t for t, u in tokens.items()}
    reg = services.command.cases
    sup = services.engine.guard.authenticate(by_user["sup-001"])
    existing = [c for c in reg.visible_cases(sup) if c["case_number"] == "SYN-DEMO-0001"]
    if existing:
        case_id = existing[0]["case_id"]
    else:
        case = reg.create(sup, case_number="SYN-DEMO-0001", title="SYNTHETIC DEMO - telecom and payment links",
                          description="Synthetic demonstration case: generated records, fabricated identities.",
                          lead_user="inv-001", objectives=["Establish contact and payment links between the synthetic subjects."])
        case_id = case["case_id"]
        for user, role in (("inv-002", "INVESTIGATOR"), ("legal-001", "LEGAL_REVIEWER"), ("admin-001", "OBSERVER")):
            reg.assign(sup, case_id, user_id=user, case_role=role)
    staged = {r["source_name"] for r in services.command.admission.list(credential=by_user["inv-001"], case_id=case_id)}
    files, _ = generate()
    for name, (raw, opts) in files.items():
        if name in staged:
            continue
        opts = dict(opts)
        services.command.admission.request(credential=by_user["inv-001"], case_id=case_id, source_name=name, raw=raw,
                                           evidence_basis="SYNTHETIC", authority_reference="SYNTHETIC-DEMO-DATASET",
                                           declared_domain=opts.pop("declared_domain", None), options=opts)
    print(f"[TRINETRA] Synthetic case {case_id} ready; {len(files)} files staged for admission.")


if __name__ == "__main__":
    main()
