# M17 deployment report

Date: 2026-12-24.

**Host:** EndeavourOS (Arch) on x86-64, 12-thread Intel i5-12450HX, 15 GB RAM, Docker 29.10.2, Docker Compose 5.8.1.

**Data:** synthetic only.

## 1. Infrastructure audit (M17.01)

* **Before M17:**
  * no Dockerfile, Compose file, CI pipeline or environment template existed;
  * the only launcher was the demo script (mock or local identities);
  * production hosts had to compose services in their own code (`build_services`).
* **Required services, derived from the code:**
  * one API process: FastAPI with the agents in bounded in-process pools, SQLite, the sealed evidence store and the
    HMAC audit journal;
  * one static gateway.
* **Optional services:** a local Ollama model and a backup job.
* **Not required:** a separate database server, task queue, graph database or object store. The reasons are in
  [../deployment/DOCKER_DEPLOYMENT.md](../deployment/DOCKER_DEPLOYMENT.md).
* **Runtime dependencies (measured from the modules loaded by the TRINETRA suites):** fastapi/starlette, pydantic,
  uvicorn, cryptography, numpy, pandas, pyarrow, scipy, scikit-learn, duckdb, splink (imported by `dfap.linkage`),
  python-igraph, openpyxl and python-dateutil.
* **Excluded from the runtime image:** torch, torch-geometric, shap, stumpy and the test tools, which only the
  legacy DFAP research code uses. The result is `requirements-runtime.txt`: 45 hash-pinned packages, constrained to
  the tested versions.

## 2. What was built

| Area | Deliverable |
|---|---|
| Containerization | `deploy/docker/api.Dockerfile` (multi-stage, `--require-hashes`, non-root, read-only-ready, bytecode precompiled, HEALTHCHECK on readiness); `deploy/docker/gateway.Dockerfile` (node:20-alpine, no npm packages, non-root); `.dockerignore` (no secrets, data, venv, tests or `.git`) |
| Orchestration | `docker-compose.yml`: api plus gateway, the optional `ollama` (profile `ai`) and `backup` (profile `ops`); internal backend network with no egress; only the gateway is published, on 127.0.0.1 by default; read-only filesystems, `cap_drop: ALL`, `no-new-privileges`, memory and pid limits, log rotation. Overrides: `docker-compose.tls.yml`, `docker-compose.egress.yml`. Demo: `docker-compose.demo.yml` (separate project, port and data). |
| Configuration | `.env.example` (every setting documented); `TRINETRA_*_FILE` secret support for all settings; `deploy/setup.sh` (owner-only secrets, data directories, `.env`); start-up validation `python -m dfap.trinetra.serve --check` |
| Production entry point | `dfap/trinetra/serve.py`: local identity, TRINETRA-managed cases only (`NoHostCases`), bootstrap administrator from a secret (forced password change plus MFA), all routes; uvicorn TLS options |
| Database | Versioned, checksummed migrations applied at start; `scripts/trinetra_migrate.py` (status; apply with an automatic verified backup; rollback by verified restore); the database is reachable only inside the API container |
| Network security | Internal network; loopback publication; a TLS reverse-proxy sample (`deploy/nginx/trinetra.conf`); gateway TLS override; forwarded-header trust only by explicit settings; HSTS, CSP and the security headers from M15 |
| Health and observability | `/health/live`, `/health/ready`, `/metrics` (Prometheus, token- or auditor-protected, counts only); JSON logs to stdout with rotation; alert rules in DOCKER_DEPLOYMENT.md |
| Backup and DR | `backup` profile (create plus full verification); restore runbook; **fixed: restoring over a database with a leftover `-wal` file now moves the WAL aside** (found while writing the runbook; regression test added) |
| CI/CD | `.github/workflows/ci.yml` (quality gate and a container job: compose validation, image build, smoke test); `.github/workflows/release.yml` (tag-triggered: gate, images, source archive, image tarballs, SBOM, SHA256SUMS; publishing gated by a protected `production` environment, so it needs approval) |
| Profiles | Local development, synthetic demonstration, single-server, restricted network (image tarballs), multi-service (assessed: not justified) |
| Demonstration | `--seed-size small|medium|large --seed-complete`: a fictional case labelled SYNTHETIC DEMO, automated ingestion, workflow and gap analysis (decisions labelled as automated seeding); fictional accounts written 0600 |

Validation scripts: `scripts/deploy_smoke_test.sh` and `scripts/deploy_validate.py`.

## 3. Results (actual runs)

### 3.1 Images

| Image | Build | Size |
|---|---|---|
| `trinetra/api:1.0.0-rc1` | 48 s (cached layers), included in the 2 min 5 s clean run (no cache) | 1.12 GB |
| `trinetra/gateway:1.0.0-rc1` | — | 194 MB |

### 3.2 Production stack (working directory)

| Check | Result |
|---|---|
| `deploy/setup.sh` | 5 secrets created (0600); `.env` (0600); data directories (0700) |
| `docker compose up -d` | api `healthy`, then gateway started (`depends_on: service_healthy`) |
| Gateway → Command Centre | 200 |
| Gateway → API without credentials | 401 (connected) |
| Readiness (inside the network) | `{"status":"ready"}` |
| Metrics with the scrape token | `trinetra_up 1`, `trinetra_audit_journal_rows …` |
| Internet egress from the API container | **Blocked** (attempt failed) |
| Backup (empty database) | `"valid": true`, `"audit_chain": true` |
| End-to-end validation through the gateway (`deploy_validate.py`) | `ok: true`. Bootstrap administrator password change and TOTP enrolment; investigator, legal officer (MFA) and supervisor (MFA) created and activated; case created and team assigned; 5 synthetic files admitted by the legal officer and ingested (289 records, all PROCESSED); STANDARD_INVESTIGATION reached the report-approval checkpoint; graph 29 nodes / 101 edges; 289 timeline events; integrity VERIFIED for all items; custody chain valid (63 entries) with the audit journal valid; assistant 10 claims with every citation VERIFIED; report draft generated |
| Sign-in rate limiting during validation | Triggered (10 per minute per client); the script waited as instructed by `Retry-After` |
| Backup with evidence, then restore to a scratch file | Backup valid; restore: `sqlite_integrity: ok`, `evidence_verified: 5`, `audit_chain: true` |
| Command Centre through the container gateway (browser) | Signed in as the validation investigator; live dashboard with real case data; live updates via the SSE fallback (screenshot `docs/frontend/screenshots/m17-01-container-deployment-dashboard.jpg`) |

### 3.3 Clean-environment installation (M17.13)

* **Input:** a copy of only the repository files to be committed (`git ls-files -co --exclude-standard`): no `.env`,
  secrets, data or caches.
* **Steps:** `deploy/setup.sh` → `docker compose build --no-cache` → `scripts/deploy_smoke_test.sh` →
  `scripts/deploy_validate.py`.
* **Result:** exit 0 in **2 min 5 s** total, including the image build from scratch and about 60 s of sign-in rate-limit
  waits.

The same results as 3.2 were reproduced: health, connectivity, readiness, metrics, egress blocked, backup valid, and
the full synthetic investigation `ok: true` (289 records, 289 timeline events, integrity VERIFIED, custody valid,
assistant citations verified).

* **Idle resources after validation:** API 212.8 MiB of a 4 GiB limit with 30 pids; gateway 9.2 MiB of 256 MiB.
* **Data:** 12 MB database, 1.3 MB backups.

### 3.4 Demonstration stack (M17.12)

* `docker compose -f docker-compose.demo.yml up -d`: started in 6 s from built images; the API became healthy after
  seeding.
* The container seeded **SYN-DEMO-0001 "SYNTHETIC DEMO – telecom and payment links"** (medium, 1,031 records):
  5 files ingested, the workflow run to the approval checkpoint, and a gap analysis created.
* The demo gateway on 127.0.0.1:8090 answered a demo investigator's sign-in, with the overview showing 1,031 records
  and `demo_mode: true` (banner).
* Demo accounts and keys were written 0600 in `deploy/var/demo/`.

### 3.5 Automated tests

`tests/test_trinetra_deployment.py` (7 tests):
* secret files and configuration validation;
* `--check` exit codes;
* the production entry point (bootstrap administrator, readiness and 503, metrics authorization and content);
* migrations (status, apply with backup, rollback);
* deployment-file hardening (non-root, internal network, one published port, no tracked secrets);
* `.env.example` names only real settings;
* restore moving a stale WAL aside.

Full quality gate after M17: **1,283 passed, 0 failed** in 13 min 14 s (M16: 1,276). Coverage: `dfap` 80.9%, `dfap/trinetra` 93.3%. Node 17/17. Lint and secret scan clean.

## 4. Hardware requirements

See [../deployment/INSTALLATION_GUIDE.md](../deployment/INSTALLATION_GUIDE.md).
* **Minimum:** 2 cores, 2 GB RAM for the API, 1.4 GB of images, about 25 KB per evidence record, plus backups.
* **Recommended:** 4+ cores, 4–8 GB RAM.
* **Optional local model:** an additional 8–16 GB RAM.
* No GPU required.

## 5. External dependencies

* Build time: Docker Hub base images (python:3.13-slim, node:20-alpine) and PyPI (45 hash-pinned packages).
* Run time: none. No internet access is required; the API container has none.
* Optional: the `ollama/ollama` image and model weights; an approved hosted model provider (needs the egress override
  and an approval setting).

## 6. Unverified production capabilities

| Capability | Status |
|---|---|
| CI and release workflows on GitHub Actions | Written and their steps run locally. **Never run on hosted runners.** The `production` environment approval must be configured in the repository settings. |
| TLS (reverse proxy sample, gateway TLS override, uvicorn TLS) | Configuration provided; **no certificate-backed run performed** |
| `ollama` profile and local model inference | Not pulled or run (not approved for download; no model available) |
| Hosted model provider with the egress override | Not exercised |
| Restricted-network installation from image tarballs | Procedure documented; not executed |
| Alerting rules | Documented; no Prometheus or Alertmanager was deployed |
| Full host-loss recovery drill | Backup, verify and restore exercised; a complete rebuild on a new host was not |
| Load beyond the M16 benchmark sizes, long-running operation, upgrades between versions | Not tested (single release candidate) |
| Multi-host or high-availability deployment | Not supported by the architecture (single SQLite writer) |

TRINETRA is **not** declared production-ready by this report. The deployment reproduces, starts securely and runs a
complete synthetic investigation; the items above need verification in the target environment.
