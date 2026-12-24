# TRINETRA platform threat model (Module 15, M15.02)

Scope: the TRINETRA backend (`dfap/trinetra`, FastAPI), the Command Centre (browser plus `gateway.js`),
the SQLite store, file ingestion, the agents and the AI assistant (M01–M14). The legacy DFAP workspace
(`dfap/api.py`, `/legacy/`) is out of scope, except where the scan touched it (the committed LDRM key and
the hard-coded demo token, both remediated).

Method: STRIDE per trust boundary, then the assets, threats, impact and the mitigations as implemented.
"Residual" names what remains, as listed in [M15_SECURITY_ASSESSMENT.md](M15_SECURITY_ASSESSMENT.md).

## 1. Sensitive assets

| Asset | Where | Why it matters |
|---|---|---|
| Evidence originals | `trinetra_evidence.raw` (BLOB) | Primary evidence; confidentiality and integrity |
| Normalized records, entities, graph, timeline, anomalies, reports | `trinetra_records`, `trinetra_*` runs | Personal data of subjects; investigative conclusions |
| Held uploads awaiting admission | `trinetra_admission_requests.content` | Unadmitted evidence bytes |
| Assistant conversations | `trinetra_assistant_messages` | Questions reveal investigative direction |
| Legal requests and approvals | `trinetra_ldra_*`, `trinetra_approvals` | Legal process; separation of duties |
| Credentials | password hashes, MFA secrets, session tokens | Account takeover |
| Keys | `TRINETRA_AUDIT_KEY`, evidence keyring, backup keyring, hosted-model API key | Forging audit history; decrypting evidence and backups; billing or exfiltration through models |
| Audit journal | `audit` (HMAC chain) | Accountability; chain of custody |
| Backups | sealed ZIP files | A complete copy of everything above |

## 2. Actors

* Authorized users: investigator, legal officer, supervisor, auditor, administrator.
* A malicious or curious insider holding one of those roles.
* An external attacker with network access to the gateway or API.
* A malicious evidence author. This person controls file contents, field values and free text that
  reaches agents and the language model.
* A compromised dependency or model provider.
* A local OS user on the host, other than the service account.

## 3. Trust boundaries and attack surface

```
 Browser ──(B1: HTTP/HTTPS, bearer token)──► gateway.js ──(B2: loopback/HTTPS)──► FastAPI (199 routes)
                                                                                   │
           untrusted file ──(B3: upload → admission → parser)──────────────────────┤
           untrusted text ──(B4: records → agents / assistant → model gateway)─────┤──(B5: hosted model, optional)
                                                                                   │
                                     SQLite file + key files ◄──(B6: host filesystem)
                                     backup files ◄──(B7: backup storage)
```

| Boundary | Surface |
|---|---|
| B1 browser ↔ gateway | Static files (CSP), `/api/trinetra/*` proxy, WebSocket and SSE event stream |
| B2 gateway ↔ API | 199 API routes, 152 of them case-scoped. Bearer tokens. JSON bodies at most 64 KB; uploads at most `max_upload_bytes`. |
| B3 file ingestion | CSV, TSV, JSON, JSONL, LOG, XLSX parsers; filenames; archive parts |
| B4 untrusted text | Agent statements, assistant retrieval, model prompts |
| B5 hosted model | Outbound HTTPS to an operator-configured endpoint |
| B6 host filesystem | Database file, key files, demo account file, logs |
| B7 backups | ZIP files leaving the host |

## 4. Threats, impact and mitigations

| # | STRIDE | Threat | Impact | Mitigation (implemented) | Residual |
|---|---|---|---|---|---|
| T1 | S | Password guessing or credential stuffing against sign-in | Account takeover | scrypt hashes; 12-character policy with a common-password list; lockout after 5 failures; per-client throttle; per-IP login rate limit; generic error with equal cost for unknown, locked and wrong; MFA (TOTP) required for approver, auditor and admin roles | Investigators are not MFA-required by default (configurable) |
| T2 | S | Stolen or replayed session token | Impersonation | 256-bit tokens, stored hashed; 30-minute idle and 12-hour absolute expiry; revoked on logout, password change, role change, disable and MFA reset; never in URLs or cookies | Token in browser sessionStorage can be read by XSS (strict CSP mitigates) |
| T3 | S | TOTP code replay or brute force | MFA bypass | Last-step replay protection; ±1 step window; failed codes count toward lockout | TOTP is phishable (no WebAuthn) |
| T4 | E | Investigator approves own legal request, report or merge | Separation of duties broken | Designated-approver checks and creator ≠ approver (M04, M10, M12, M13) | — |
| T5 | E | Administrator reads evidence | Privacy breach by a privileged insider | RBAC: ADMIN has no `VERIFY_EVIDENCE` or `INGEST`; an admin assigned to a case is still refused (tested) | Database and host access bypass the application |
| T6 | I | Cross-case data access by editing ids in URLs or bodies | Leakage between investigations | `CaseGuard` membership and permission on every route; 152 case-scoped routes swept with a non-member and an anonymous caller (0 leaks); assistant retrieval re-checked after search; SSE and WebSocket membership re-checked | New routes must keep using the guard (the sweep test catches omissions) |
| T7 | T | SQL injection through filters | Data theft or tampering | Parameterized queries everywhere; column names come only from fixed tuples; injection payloads tested on search filters | — |
| T8 | T/I | XSS in the Command Centre | Token theft | All text rendered via `textContent` (no `innerHTML`, test-enforced); strict CSP (`script-src 'self'`); API sends `nosniff` and `default-src 'none'` | — |
| T9 | S | CSRF | Unwanted actions | No cookie authentication: bearer header only, and cookies are dropped by the gateway (tested) | — |
| T10 | D | Request floods, upload floods | Outage | Per-client and per-credential rate limits; upload slots and queue; body limits | A single host; no WAF |
| T11 | T/E | Malicious file: decompression bomb, macros, path traversal, executable, parser exploit | Code execution, DoS | Filename allowlist; magic checks; executable and archive signatures refused; XLSX part, size, ratio, macro and path checks; in-memory parsing only; parser isolated in a spawned process with memory, CPU and file-write limits and no keys | Parser libraries (openpyxl) remain an attack surface inside the sandbox |
| T12 | T | Prompt injection in evidence | Assistant or agents follow attacker text | No tool executes evidence text; random data boundary for model input; NFKC and zero-width normalized injection scan; claims grounded in cited records; per-sentence output validation; consequential actions need human confirmation | Pattern scanning is heuristic |
| T13 | I | Evidence sent to an external model | Unauthorized transmission | `ModelGateway` refuses evidence to unapproved external providers and audits the attempt; https only; local-only embeddings | An approved provider receives what it is sent (operator decision) |
| T14 | I | Theft of the database file or disk | Evidence disclosure | AES-256-GCM sealing of originals, held uploads and MFA secrets, bound to their row; keys outside the database; key files must be 0600 | Normalized records and analysis tables are not encrypted at the application level; use full-disk or volume encryption |
| T15 | I | Key exposure (repository, logs, config output) | Decryption; audit forgery | Keys only from the environment or 0600 files; never logged or returned (`public_dict` reports configured or not); secrets scan in tests; `*.key` git-ignored | **The legacy LDRM demo audit key is in public git history.** Rotation is required (see the assessment). |
| T16 | R/T | Audit log tampering or deletion | Accountability loss | HMAC chain verified on every append; database triggers forbid UPDATE and DELETE; dropping a trigger and editing is detected (tested); auditor role reads it | An attacker with both the key and database write access can rebuild the chain; ship checkpoints off-host (M11) |
| T17 | I | Sensitive data in logs | Leakage | Log redaction of e-mail addresses, digit runs, bearer tokens and credential-named fields; audit metadata only | — |
| T18 | T/I | Backup theft or tampering | Disclosure; poisoned restore | Backups sealed with a separate keyring and HMAC-signed manifest; restore verifies signature, digest, SQLite integrity, counts, the audit chain and every evidence hash before an atomic swap | Key escrow and off-site storage are operational duties |
| T19 | E | Spoofed `X-Forwarded-*` headers | Throttle or HTTPS bypass | Forwarded headers trusted only with `TRINETRA_TRUST_FORWARDED_PROTO`; the gateway replaces, never appends, client values | — |
| T20 | I | Plain-HTTP interception | Token theft | HTTPS supported for the API (uvicorn TLS) and the gateway; HSTS; `TRINETRA_REQUIRE_HTTPS` refuses non-loopback HTTP | Certificates and TLS configuration are the operator's responsibility |
| T21 | E | Mock or demo identities in production | Trivial access | `build_services` refuses mock adapters unless `TRINETRA_DEMO_MODE=true`; demo banner; generated demo credentials (0600) | — |
| T22 | T | Supply chain: vulnerable dependency | Compromise | pip-audit (0 known vulnerabilities across 79 packages, 2026-12-24); pinned `requirements-lock.txt`; the gateway uses only the Node standard library | Lock file without hashes; npm dependencies of the legacy `server.js` are not installed or audited |
