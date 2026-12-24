# Docker deployment (Module 17)

## Services (only what the architecture needs)

| Service | Image | Role | Exposure |
|---|---|---|---|
| `api` | `trinetra/api` (python:3.13-slim, 1.12 GB) | FastAPI. Contains all agents in bounded in-process worker pools, the SQLite database (WAL), the encrypted evidence store, the assistant, security and operations endpoints. | Internal network only (`backend`, `internal: true`): no published port and **no internet egress** |
| `gateway` | `trinetra/gateway` (node:20-alpine, 194 MB, no npm packages) | Command Centre static files (CSP) and a same-origin proxy to `/api/trinetra/*` | The only published port: `${TRINETRA_BIND:-127.0.0.1}:${TRINETRA_HTTP_PORT:-8080}` |
| `ollama` (profile `ai`) | `ollama/ollama` | Optional local model provider | Internal network only |
| `backup` (profile `ops`) | `trinetra/api` | One-shot protected backup, then full verification | Internal network only |

Deliberately **not** included:

| Not included | Why |
|---|---|
| A database server | The implementation uses SQLite. The evidence BLOBs, the HMAC audit journal and every module share one transactional store. |
| A separate task queue or worker containers | Agents run in the API's bounded thread pools under the orchestrator, and SQLite allows one writer. A separate worker would add a second writer without adding throughput. |
| A graph database | Graphs are versioned in SQLite and analysed in memory with igraph. |
| Separate evidence storage | Originals are AES-256-GCM-sealed BLOBs inside the transactional database, so integrity and custody stay atomic. |

## Hardening applied

**Both images:**
* They run as non-root users: the API as your host UID (mapped by `deploy/setup.sh`, so it can read the owner-only
  secret files), the gateway as `node`.
* Read-only root filesystem, `cap_drop: [ALL]`, `no-new-privileges`.
* Memory and pid limits; size-limited `tmpfs` for `/tmp`; log rotation (20 MB × 5).

**API image:**
* Built from the hash-pinned runtime lock (`pip install --require-hashes`, 45 packages).
* It does not contain torch, shap, stumpy, test tools, tests, documentation, data or the git history (`.dockerignore`).

**Build context and runtime:**
* The build context excludes `deploy/secrets`, `*.key`, `*.pem`, `data/`, `venv/` and `.git`.
* Secrets arrive as files (`/run/secrets/*`, mode 0600) and are read through `TRINETRA_*_FILE` variables. They
  never appear in images, the environment listing, logs or API responses.
* The API container reaching the internet is a test failure (`scripts/deploy_smoke_test.sh`). To use an approved
  hosted model, add `docker-compose.egress.yml` explicitly.

## Health, logging and metrics

* **Health:** `GET /health/live` and `GET /health/ready`. Readiness covers: the database, all migrations applied,
  the audit journal head, and the ingestion and orchestration workers. The Docker `HEALTHCHECK` uses readiness, and
  the gateway starts only once the API is healthy.
* **Logs:** JSON lines on stdout (`TRINETRA_LOG_FORMAT=json`) with request ids. Identifiers and credentials are
  masked by the M15 log redaction. Collect them with any Docker log driver, for example `docker compose logs -f
  api` or Loki/Fluent Bit/ELK.
* **Metrics:** `GET /metrics` on the API (Prometheus text). It needs the scrape token in
  `deploy/secrets/metrics_token`, or an auditor or administrator session. It is not reachable through the gateway
  (the gateway proxies only `/api/trinetra/*`). The sample nginx configuration also denies `/metrics`. Scrape it from
  inside the `backend` network.

| Metric | Use |
|---|---|
| `trinetra_up` | Liveness |
| `trinetra_http_requests_total{route,status}`, `trinetra_http_request_seconds_total` | Traffic, errors, latency |
| `trinetra_workflows{status}`, `trinetra_tasks{state}` | Workflow and agent failures (`FAILED`, `BLOCKED`) |
| `trinetra_ingestion_jobs{status}` | Ingestion failures and quarantines |
| `trinetra_evidence_items{status}` | Evidence states (for example `INTEGRITY_QUARANTINED`) |
| `trinetra_audit_journal_rows` | Audit growth |
| `trinetra_active_sessions`, `trinetra_failed_signins_last_hour` | Authentication monitoring |

**Suggested alerts** (Prometheus rules; thresholds are starting points):

| Alert | Condition |
|---|---|
| API down | `up == 0` or `trinetra_up` absent for 2 m |
| Not ready | `/health/ready` returns 503 for 2 m (blackbox probe) |
| Server errors | `rate(trinetra_http_requests_total{status="5xx"}[5m]) > 0.05` |
| Failed agents | `increase(trinetra_tasks{state=~"FAILED\|BLOCKED"}[15m]) > 0` |
| Ingestion failures | `increase(trinetra_ingestion_jobs{status=~"FAILED\|QUARANTINED"}[15m]) > 0` |
| Integrity | `trinetra_evidence_items{status="INTEGRITY_QUARANTINED"} > 0`: page a supervisor |
| Brute force | `trinetra_failed_signins_last_hour > 50` |
| Backups | Newest file in `deploy/var/backups` older than 26 h (node-exporter textfile or cron check) |

## TLS and reverse proxy

**Preferred:** terminate TLS at the reverse proxy you already operate. `deploy/nginx/trinetra.conf` is a sample:
TLS 1.2+, HSTS, client addresses overwritten rather than appended, buffering off for server-sent events, a 26 MB
body limit, `/metrics` denied. Keep `TRINETRA_BIND=127.0.0.1`. Set `TRINETRA_GATEWAY_TRUST_PROXY=true` on the gateway
service only when the proxy overwrites `X-Forwarded-For` and `X-Forwarded-Proto`. Set
`TRINETRA_REQUIRE_HTTPS=true` on the API once the scheme is forwarded.

**Alternative:** TLS at the gateway (`docker-compose.tls.yml`), with the certificate and key in
`deploy/secrets/tls_cert.pem` and `tls_key.pem`.

## Multi-service deployments

Splitting TRINETRA into more services is **not** justified by the current implementation. A server database (for
example PostgreSQL) and separate agent workers would need a storage-layer port of the SQLite repository: it uses
SQLite triggers for immutability and `blobopen` for originals. Until then, scale vertically, or run separate
deployments per unit, each with its own data and keys.

## Operations quick reference

```bash
docker compose ps                                   # status and health
docker compose logs -f api                          # JSON logs
docker compose --profile ops run --rm backup        # protected backup + verification
docker compose run --rm api --check                 # configuration validation
docker compose exec api python scripts/trinetra_admin.py list-users
docker compose exec api python scripts/trinetra_migrate.py status
docker compose pull && docker compose up -d --build # upgrade (take a backup first)
```
