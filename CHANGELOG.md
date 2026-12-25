# Changelog

All notable changes to TRINETRA, the platform built on the DFAP code base. Dates are UTC.
Module numbers refer to the 18-module program ([docs/MODULE_EXECUTION_TRACKER.md](docs/MODULE_EXECUTION_TRACKER.md)).

## [1.0.0-rc1] — 2026-12-24 (release candidate, not published)

First release candidate of the complete platform. **Not declared production-ready**: see
[docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md). The Python package version is `1.0.0rc1` (PEP 440).
Container images are tagged `trinetra/api:1.0.0-rc1` and `trinetra/gateway:1.0.0-rc1`.

### Module 18 — Final integration and validation
- CI fix (first hosted run): install the `torch==2.15.0+cpu` pin from the PyTorch CPU index only (`scripts/ci_install.sh`), and build the git-ignored DFAP pipeline fixtures (`output/`) in the quality gate on a fresh clone. Verified in a clean checkout: 1,308 passed, 0 failed.
- Fix (found by hosted CI): orchestration race. The sweeper could advance a workflow between a task's state
  commit and its context merge. Regression test added.
- Release fix (first tag run): `release.yml` now uses the same toolchain and settings as the CI quality-gate job (Node 20, setup-uv, `DFAP_PERF_BUDGET_SCALE=2`); the gate lists the frontend test files explicitly, because Node >= 22 resolves `node --test tests/` as a module and fails.
- 19 DFAP tests that need a live local Ollama model are marked `requires_ollama`: they are skipped, visibly with
  a reason, where no Ollama server answers.
- Added a fictional financial-fraud dataset (`dfap/trinetra/demo/fraud_case.py`): calls, internet sessions,
  transactions, social media and email. It includes conflicting identifiers, namesakes, mule pass-through, a
  transfer burst, an extreme amount, a missing CDR period, unusable rows, and simulated authorized responses.
- Added an end-to-end driver for the complete 21-step investigation through the HTTP API
  (`dfap/trinetra/demo/final_validation.py`), shared by the container validation and the new suite
  `tests/test_trinetra_final_validation.py`.
- Fixed: the gateway dropped the legal-request export headers (`X-Document-State`, `X-Request-Version`,
  `X-Document-SHA256`, `X-Content-SHA256`). This was found by the container run; a regression test was added.
- Removed the duplicated `_tool_adaptive_baseline` method (identical bodies) and the dangling `DFAP---Lunar`
  gitlink.
- Moved the deployment client helpers into `dfap/trinetra/demo/client.py`; `scripts/deploy_validate.py` reuses
  them.
- Documentation: final architecture, agent architecture, API, user, developer and deployment guides; security,
  test, benchmark and migration reports; known limitations.

### Module 17 — Deployment and production architecture (`6a295c4`)
- Hardened Docker images and Compose stack: internal network without egress, read-only filesystems, non-root,
  dropped capabilities, resource limits. Optional `ai` and `ops` profiles; TLS, egress and demo variants.
- Production entry point `python -m dfap.trinetra.serve` with configuration checks, a bootstrap
  administrator, `/health/live`, `/health/ready` and protected `/metrics`.
- `TRINETRA_*_FILE` secrets, `deploy/setup.sh`, a hash-pinned runtime lock, the migration tool with backup-based
  rollback, and CI container and approval-gated release workflows.
- Fixed: restoring over a database with a leftover WAL; backing up a fresh database.

### Module 16 — Performance optimization and automated testing (`e0456ce`)
- Audit append is now O(1) (incremental chain verification), down from O(n): 20.5 ms → 0.08 ms at 5,000 rows.
- WAL with `synchronous=FULL`, performance indexes, cached assistant corpus, entity summary projection, and gzip
  for large responses.
- Quality gate (ruff, pyflakes, secret scan, Node, coverage), CI workflow, platform benchmark and ML evaluation.

### Module 15 — Security and privacy architecture (`44f5100`)
- Local identity (scrypt passwords, lockout, TOTP MFA, sessions), a least-privilege role matrix, separation of duties.
- AES-256-GCM evidence sealing with key rotation, encrypted verified backups, sandboxed parsing, retention and
  legal holds, privacy inventory, security headers and CSP, log redaction.
- The committed legacy LDRM demo audit key was untracked. It remains in git history (open).

### Module 14 — AI investigation assistant (`a24e940`)
- Case-scoped retrieval over TRINETRA outputs, claim and citation verification, deterministic mode, approved
  read-only agent tools, injection defences, proposed actions requiring confirmation.

### Modules 01–13 (`2381af9`)
- Repository analysis and migration plan; universal evidence ingestion; Digital Footprint Fusion Agent;
  multi-agent orchestration engine; entity resolution; link analysis and knowledge graph; behaviour analysis;
  anomaly detection; timeline reconstruction; Legal Data Request Agent; evidence verification and chain of
  custody; forensic reporting; Investigation Command Centre.

### Before TRINETRA
- `e894a53`: made the existing DFAP test suite pass on a fresh checkout (888 passed).
- `8f79fa7`: upstream DFAP platform.
