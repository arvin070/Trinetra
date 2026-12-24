# Configuration guide (Module 17)

All configuration comes from the environment and is defined in one place, `dfap/trinetra/config.py`
(`TrinetraSettings.from_env`). The deployment template is `.env.example`; `deploy/setup.sh` copies it to `.env`
(mode 0600, git-ignored).

**Validation:** values are checked at start-up (types and ranges in `config.py`, cross-checks in
`dfap/trinetra/serve.py --check`). The API refuses to start when:
* the audit key is missing or short;
* demo mode is on;
* encryption is required but no keyring is configured;
* a key file is unreadable or readable by group or others;
* TLS files are missing;
* the data directory is not writable.

## Secrets

**Rules:**
* Secrets never go in `.env`, images or the repository.
* Each secret is a file in `deploy/secrets/` (mode 0600, git-ignored), mounted at `/run/secrets/<name>`.
* A secret is named by `TRINETRA_<NAME>_FILE`. Any `TRINETRA_<NAME>` setting can be supplied this way.

| Secret file | Variable | Content |
|---|---|---|
| `audit_key` | `TRINETRA_AUDIT_KEY_FILE` | At least 32 bytes. Signs the HMAC audit journal and derives the identity and attestation keys. **Losing it makes the audit history unverifiable.** |
| `evidence_keys` | `TRINETRA_EVIDENCE_KEY_FILE` | AES-256 keyring `id:base64[,id:base64…]`. The first key encrypts; all keys decrypt. **Losing it makes sealed evidence unreadable.** |
| `backup_keys` | `TRINETRA_BACKUP_KEY_FILE` | AES-256 keyring for backups; separate from the evidence keys |
| `metrics_token` | `TRINETRA_METRICS_TOKEN_FILE` | Bearer token for `/metrics` scraping |
| `bootstrap_admin_password` | `TRINETRA_BOOTSTRAP_ADMIN_PASSWORD_FILE` | First administrator password (used only while no account exists); delete it after first sign-in |
| `tls_cert.pem`, `tls_key.pem` | `TRINETRA_TLS_CERT`, `TRINETRA_TLS_KEY` | Optional gateway TLS (`docker-compose.tls.yml`) |

**Key rotation:**
1. Generate a key with `python scripts/trinetra_admin.py generate-key`.
2. Put it **first** in the keyring (`k2:<new>,k1:<old>`) and restart.
3. New evidence is sealed with the new key; old evidence still opens with the old key.
4. Keep old keys for as long as any evidence or backup sealed with them exists.

Escrow every key outside the host; see [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

## Settings reference

Defaults are the values used when a variable is unset in an environment-configured deployment.

| Area | Variable | Default | Notes |
|---|---|---|---|
| Storage | `TRINETRA_DATA_DIR` / `TRINETRA_DATABASE_PATH` | `/data`, `/data/trinetra.sqlite3` (container) | — |
| Logging | `TRINETRA_LOG_LEVEL` / `TRINETRA_LOG_FORMAT` | `INFO` / `json` | — |
| Network | `TRINETRA_BIND`, `TRINETRA_HTTP_PORT` | `127.0.0.1`, `8080` | Gateway publication (Compose) |
| Network | `TRINETRA_REQUIRE_HTTPS` | `false` | Refuse plain HTTP from non-loopback clients |
| Network | `TRINETRA_TRUST_FORWARDED_PROTO` | `false` (template: `true`, because the gateway sets it) | Honour `X-Forwarded-For/Proto` from the gateway |
| Network | `TRINETRA_GATEWAY_TRUST_PROXY` | `false` | The gateway keeps a reverse proxy's `X-Forwarded-*` |
| Data protection | `TRINETRA_REQUIRE_ENCRYPTION_AT_REST` | `false` (template: `true`) | Refuse to start without an evidence keyring |
| Data protection | `TRINETRA_ISOLATE_PARSING` | `true` | Parse files in a spawned, resource-limited process |
| Data protection | `TRINETRA_PARSE_MEMORY_MB`, `TRINETRA_PARSE_CPU_SECONDS` | `1024`, `120` | Parser limits |
| Limits | `TRINETRA_MAX_UPLOAD_BYTES`, `TRINETRA_MAX_RECORDS_PER_SOURCE`, `TRINETRA_MAX_COLUMNS` | 25 MiB, 250,000, 256 | — |
| Limits | `TRINETRA_CLIENT_RATE_PER_MINUTE`, `TRINETRA_LOGIN_RATE_PER_MINUTE`, `TRINETRA_API_RATE_PER_MINUTE` | 1200, 10, 120 | Per client / login / per credential |
| Workers | `TRINETRA_INGEST_WORKERS`, `TRINETRA_INGEST_QUEUE_SIZE` | 2, 16 | Bounded ingestion |
| Workers | `TRINETRA_ORCHESTRATION_WORKERS`, `TRINETRA_MAX_ACTIVE_WORKFLOWS`, `TRINETRA_MAX_ACTIVE_WORKFLOWS_PER_CASE`, `TRINETRA_TASK_TIMEOUT_SECONDS` | 2, 16, 4, 300 | Bounded agent execution |
| Identity | `TRINETRA_BOOTSTRAP_ADMIN_USERNAME` | — | First administrator |
| Identity | `TRINETRA_MFA_REQUIRED_ROLES` | `ADMIN,SUPERVISOR,LEGAL_OFFICER,AUDITOR` | Add `INVESTIGATOR` for phishing-sensitive units |
| Identity | `TRINETRA_SESSION_IDLE_MINUTES`, `TRINETRA_SESSION_ABSOLUTE_HOURS` | 30, 12 | — |
| Identity | `TRINETRA_LOGIN_MAX_FAILURES`, `TRINETRA_LOGIN_LOCKOUT_MINUTES`, `TRINETRA_PASSWORD_MIN_LENGTH` | 5, 15, 12 | — |
| Retention | `TRINETRA_ASSISTANT_RETENTION_DAYS`, `TRINETRA_CONTEXT_RETENTION_DAYS`, `TRINETRA_APPROVAL_TTL_HOURS` | 30, 365, 72 | Purged by `POST /security/maintenance` |
| AI (optional) | `TRINETRA_LOCAL_MODEL`, `TRINETRA_OLLAMA_BASE_URL`, `TRINETRA_EMBEDDING_MODEL`, `TRINETRA_MODEL_TIMEOUT_SECONDS` | unset | Local model via the `ai` profile (`http://ollama:11434`); embeddings must be local |
| AI (optional) | `TRINETRA_HOSTED_MODEL_PROVIDER`, `_URL` (https), `_NAME`, `_API_KEY_ENV` | unset | A hosted provider. It receives evidence **only** if listed in `TRINETRA_APPROVED_EXTERNAL_MODEL_PROVIDERS`, and only with the egress override. |
| Demo | `TRINETRA_DEMO_MODE` | `false` | Only for `docker-compose.demo.yml` / the demo launcher; refused by the production entry point |

## AI model deployment (M17.06)

TRINETRA works **without any AI model**. The agents are deterministic, and the assistant answers in deterministic
mode.

**Local model:**
1. `docker compose --profile ai up -d`
2. `docker compose exec ollama ollama pull <model>`
3. Set `TRINETRA_LOCAL_MODEL=<model>` and `TRINETRA_OLLAMA_BASE_URL=http://ollama:11434`, then restart the API.

Hardware: an 8B-parameter quantized model needs about 6–8 GB RAM, more for larger models; CPU inference works but
is slow, and a GPU needs the NVIDIA container toolkit and a `deploy.resources` reservation in Compose.

**Hosted provider:** configure the five `HOSTED_MODEL_*` settings, put its key in a secret, list the provider in
`TRINETRA_APPROVED_EXTERNAL_MODEL_PROVIDERS` (a legal and organisational decision), and add
`docker-compose.egress.yml`. Without the approval, evidence is never sent (M04/M14 gateway, audited).

Unverified here: no model was available on the validation host. Model-assisted answers were tested with scripted
providers only.
