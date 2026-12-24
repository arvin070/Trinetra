# TRINETRA security architecture (Module 15)

This document describes the controls as implemented. It is not a certification, and it does not claim
legal compliance; that needs an independent assessment. See [THREAT_MODEL.md](THREAT_MODEL.md),
[ACCESS_CONTROL.md](ACCESS_CONTROL.md), [PRIVACY_ARCHITECTURE.md](PRIVACY_ARCHITECTURE.md) and the
results in [M15_SECURITY_ASSESSMENT.md](M15_SECURITY_ASSESSMENT.md).

## Layers

```
Browser (Command Centre: CSP, textContent only, token in sessionStorage)
   │  HTTPS (TRINETRA_TLS_CERT/KEY on the gateway) · HSTS
gateway.js (Node std-lib: static files + same-origin proxy; drops cookies; sets X-Forwarded-For/Proto itself)
   │  loopback or HTTPS (uvicorn --ssl-certfile/--ssl-keyfile)
FastAPI ── security.http middleware: headers · HTTPS enforcement · per-client rate limit
   │      route limiters: per credential · per client for /auth/login
   │      security.api: sign-in, MFA, sessions, user administration, posture, privacy
   ├── CaseGuard → AccessPolicy → (LocalAuthAdapter + RBAC | host AuthAdapter) + CaseRegistry
   ├── services (M02–M14), each authorizing through CaseGuard first
   ├── evidence engine ── crypto.Cipher (AES-256-GCM, row-bound) ── sandbox (spawned, rlimited parser)
   ├── ModelGateway (data boundary, schema, approved external providers only)
   └── JournalAuditAdapter (HMAC chain, append-only triggers)
SQLite (WAL) + key files (0600) ── backup.py (sealed, signed, verified restore)
```

## Components added in M15 (`dfap/trinetra/security/`)

| Module | Purpose |
|---|---|
| `rbac.py` | Least-privilege role matrix shared by every service through the identity adapter |
| `passwords.py` | scrypt hashing, password policy, TOTP (RFC 6238) |
| `identity.py` | Accounts, sessions, MFA, lockout and throttling; `LocalAuthAdapter` (an `AuthAdapter`) |
| `crypto.py` | Keyring, AES-256-GCM sealing with associated data, key-file permission checks |
| `http.py` | Security headers, HTTPS enforcement, per-client rate limit |
| `sandbox.py` | Spawned, resource-limited parsing of untrusted files |
| `backup.py` | Sealed, signed backups and verified restoration |
| `privacy.py` | Data inventory, minimization rules, retention maintenance |
| `service.py`, `api.py` | Security API (sign-in, administration, posture, privacy) |
| `scripts/trinetra_admin.py`, `scripts/trinetra_backup.py`, `scripts/security/scan_secrets.py` | Operator tools |

## Data protection (M15.06)

**In transit.**
* The API can serve HTTPS (`run_trinetra_command_centre.py --ssl-certfile/--ssl-keyfile`, or any ASGI
  server with TLS).
* The gateway serves HTTPS when `TRINETRA_TLS_CERT` and `TRINETRA_TLS_KEY` are set (TLS 1.2 minimum),
  and talks HTTPS upstream when `TRINETRA_API_URL` is `https://…`.
* HSTS is sent on HTTPS responses.
* `TRINETRA_REQUIRE_HTTPS=true` refuses plain HTTP from anything but loopback. Behind a TLS-terminating
  proxy, set `TRINETRA_TRUST_FORWARDED_PROTO=true` only if that proxy overwrites the forwarded headers.
* Model endpoints must be https.

**At rest.** AES-256-GCM through `cryptography` (the only dependency added).

| Data | Associated data (binding) |
|---|---|
| Evidence originals | `evidence|case|evidence_id|sha256` |
| Held uploads | `admission|request_id|sha256` |
| MFA secrets | `mfa|user_id` |
| Backups | `backup|backup_id|sha256` |

* A sealed blob moved to another row or case fails authentication.
* Readers decrypt through one accessor (`engine.original_bytes`, `crypto.open_blob`). Integrity
  verification decrypts and re-hashes.
* Legacy plaintext rows stay readable, so enabling encryption needs no migration.
* `TRINETRA_REQUIRE_ENCRYPTION_AT_REST=true` makes startup fail without a keyring.
* Not encrypted at the application level: normalized records, analysis tables and the audit journal
  (they must stay queryable). Protect them with volume or disk encryption. The posture check reports
  this.

**Keys.**
* `TRINETRA_EVIDENCE_KEYS` or `_KEY_FILE` and `TRINETRA_BACKUP_KEYS` or `_KEY_FILE`, written as
  `id:base64` entries. The first key encrypts; all keys decrypt, which allows rotation.
* `TRINETRA_AUDIT_KEY` holds the audit HMAC key; the identity HMAC and attestation keys are derived from it.
* Key files must not be readable by group or others.
* Keys never enter the database, logs, API responses or backups. `public_dict` and `repr` report
  presence only.
* Evidence and backup keyrings are separate, so a backup operator need not hold evidence keys.
  Verifying a restore with evidence checks does need the evidence keyring.

**Credentials and configuration.** No credentials in code (secrets scan in the test suite); demo
credentials are generated at start and written with mode 0600.

## Application security (M15.07)

**Input.**
* Pydantic and explicit validation in every service.
* Case ids are pattern-checked before any lookup.
* JSON bodies are limited to 64 KB (streamed count); uploads to `max_upload_bytes`.
* Unknown fields are rejected on structured routes.

**SQL.** Parameterized queries only; dynamic column names come only from fixed tuples. No free-form
query surface (the assistant has a fixed tool allow-list).

**XSS.** The Command Centre never uses `innerHTML` (test-enforced) and runs under a strict CSP. API
responses are JSON with `nosniff` and `default-src 'none'`.

**CSRF.** Not applicable, because there is no cookie authentication (see ACCESS_CONTROL.md).

**Headers** (API): `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
`Content-Security-Policy`, `Cross-Origin-Resource-Policy`, `Cross-Origin-Opener-Policy`,
`Permissions-Policy`, `Cache-Control: no-store`, and HSTS over HTTPS. The gateway adds a page CSP.

**Rate limits.**
* Per client: `TRINETRA_CLIENT_RATE_PER_MINUTE` (1200).
* Per credential per route family: 600 per minute.
* Login: `TRINETRA_LOGIN_RATE_PER_MINUTE` (10) per client.
* Plus the existing upload, ingestion-queue and workflow capacity limits.

**Errors.** Typed public messages; internal errors return an error id only.

## Secure file processing (M15.08)

* **Type checks.**
  * Filename allowlist: plain names with supported extensions; no path separators, `..`, NUL or
    leading dot.
  * Content checks: XLSX must be OOXML; text formats must be UTF-8 without NUL.
  * Executables (ELF, PE, Mach-O, wasm, shebang scripts) and other archives (gzip, bzip2, xz, zstd, 7z,
    RAR, tar) are refused.
* **Archives.** XLSX parts are read in memory only, never extracted to disk. Limits: 10,000 parts,
  uncompressed size, a compression ratio of 200 or less, no absolute or `..` paths, no macros, ActiveX
  or external links.
* **Limits.** Upload size, records per source, columns per source and the XLSX uncompressed limit.
* **Isolation.** With `TRINETRA_ISOLATE_PARSING` (default *on* for environment-configured deployments,
  off in the library default used by tests), parsing runs in a freshly spawned process. The child gets
  only the bytes: no database handle, keys or credentials. Its limits: address space
  (`TRINETRA_PARSE_MEMORY_MB`, 1024), CPU (`TRINETRA_PARSE_CPU_SECONDS`, 120), no core dumps, no file
  writes, and a wall-clock kill. Any breach quarantines the source as `InvalidSource`.

## AI and agent security (M15.09)

* **Centralized agent authorization.**
  * Workflows start only for case members who hold the permission.
  * Each task re-authorizes the principal for the agent's declared permission.
  * Disabled or unhealthy agents are never selected.
  * Agents get the model gateway only if they declare `uses_model`.
  * No agent may declare external transmission (the contract validator refuses it).
* **Tool restriction.** The assistant uses a fixed allow-list of 17 tools with strict arguments. The 3
  consequential tools only propose; the proposing human confirms.
* **Prompt injection.**
  * Evidence is never interpreted as instructions; model input goes inside a random boundary.
  * The scanner folds NFKC compatibility characters and strips zero-width and bidirectional controls,
    so obfuscated instructions are caught. M15 adds patterns: "forget instructions", "override safety",
    "developer mode", "print your prompt", role prefixes and exfiltration verbs.
  * Grounding checks and per-sentence output validation apply.
* **External models.** Evidence goes only to local providers or to providers approved by name. Refusals
  are audited. Hosted keys are read from a named environment variable.
* **Human approvals.** Designated approvers, creator ≠ approver, and approvals bound to the reviewed
  version (M04, M10, M12, M13).

## Audit and monitoring (M15.11)

* **Protection.** The HMAC chain is verified before every append, and triggers forbid UPDATE and DELETE.
  The auditor role reads it, with identifiers masked. M11 custody checkpoints allow off-host anchoring.
* **Events recorded.** Authentication events: login success or failure (keyed username and client
  hashes), lockout, throttling, logout, session revocation, MFA enrolment or reset, password change or
  reset. Also:
  * permission changes: user creation, role change, enable or disable, unlock, case assignment;
  * evidence access: originals and record pages (new in M15), citation reads;
  * exports of reports, bundles and timelines;
  * agent execution, workflow lifecycle and approvals;
  * assistant queries (metadata only);
  * backups and privacy maintenance;
  * security violations.
* **Masking.** Logs redact e-mail addresses, digit runs, bearer tokens and credential-named fields. Audit
  views mask identifiers in metadata.

## Dependencies and secrets (M15.12)

* `pip-audit` on 79 installed packages (2026-12-24): **0 known vulnerabilities**. The report is in
  `docs/security/pip-audit-2026-12-24.json`.
* `requirements-lock.txt` pins the tested environment.
* `scripts/security/scan_secrets.py` finds no unallowed matches; the test suite runs it.
* `*.key`, `*.pem` and `demo-tokens.txt` are git-ignored.

## Backup and recovery (M15.13)

```bash
venv/bin/python scripts/trinetra_backup.py create  /secure/trinetra-2026-12-24.zip
venv/bin/python scripts/trinetra_backup.py verify  /secure/trinetra-2026-12-24.zip
venv/bin/python scripts/trinetra_backup.py restore /secure/trinetra-2026-12-24.zip /srv/trinetra/trinetra.sqlite3
```

* **Create** takes a consistent online snapshot and seals it with the backup keyring. It writes an
  HMAC-signed manifest (digest, counts, migrations, audit head, evidence digests). The file is mode 0600
  and never overwritten. The backup is audited.
* **Verify and restore** check, in order: the signature; authenticated decryption; the database digest;
  `PRAGMA integrity_check`; row counts; the audit chain (with the audit key); every evidence original
  re-hashed. Only then is the database swapped in atomically, and the previous file is kept.
* **Keys** for backups and evidence must be escrowed separately from the backup files.
