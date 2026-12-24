# M15 security assessment

Date: 2026-12-24.

Environment: a developer workstation with synthetic data only. All tests ran in a controlled, local
environment against the project's own code; no external systems were tested.

Assessor: the development team (an internal assessment).

**This is not a certification or a compliance attestation.** The findings come from an internal review
plus automated tests. An independent penetration test and an independent compliance review are still
required before production use with real investigative data.

## 1. Scope and method

* **Scope:** the M01–M14 TRINETRA backend, the Command Centre and gateway, storage, ingestion, the agents
  and the assistant. The legacy DFAP workspace was reviewed only where scans flagged it.
* **Methods used:**
  1. code review of every trust boundary in [THREAT_MODEL.md](THREAT_MODEL.md);
  2. an automated route-wide authorization sweep;
  3. targeted unit and integration tests;
  4. a repository secrets scan;
  5. a dependency CVE scan (pip-audit, OSV and PyPI advisories);
  6. a manual browser walk-through of sign-in, MFA and sessions;
  7. a backup create, verify and restore run.

## 2. Vulnerabilities identified and remediation

Severity reflects impact for an evidence platform that has not yet been deployed.

| ID | Severity | Finding | Remediation | Retest |
|---|---|---|---|---|
| F1 | **High** | The legacy LDRM demo audit HMAC key (`data/ldrm/audit.key`) was **committed to git** (upstream commit `8f79fa7`, pushed to the public repository) and created world-readable (0644). Anyone can forge entries in that demo audit chain. | Removed from tracking; `*.key` and `data/ldrm/*.key` are git-ignored; the file is now 0600; `dfap/ldrm/gateway.py` creates the key exclusively with 0600 and repairs looser permissions. | The secrets scan and a tracked-file check pass; a test asserts no `*.key` file is tracked. **Residual:** the key remains in git history (see R1). |
| F2 | **High** | A hard-coded bearer token (`"0123…"`) in `dfap/ldrm/gateway.py` (legacy LDRM demo identity). | Read from `LDRM_DEMO_TOKENS`, otherwise a random per-process token. | The legacy LDRM tests pass; grep finds no literal. |
| F3 | **High** | No TRINETRA-native authentication. Deployments without a host identity provider had only mock tokens: no password storage, sessions, MFA, lockout or session expiry. | `security/identity.py`: scrypt, policy, TOTP MFA (required for privileged roles), sessions with idle and absolute expiry and revocation, lockout, throttling, generic errors, auditing; a sign-in UI; administration API and CLI. | 7 authentication tests and a manual browser run. |
| F4 | Medium | Evidence originals and held uploads were stored **unencrypted** in SQLite. | AES-256-GCM sealing bound to case, row and digest; keyring with rotation; 0600 key-file check; an optional startup guard. MFA secrets are sealed too. | Tests check that no plaintext appears in the database file, that swapped blobs are detected, and that rotation, wrong-key and missing-key cases behave correctly. |
| F5 | Medium | Mock role permissions are not least privilege (the administrator could read evidence), and there was no auditor role. | RBAC matrix with AUDITOR; ADMIN lost evidence and approval permissions under local identity. The mock adapter is unchanged for compatibility and is demo-only. | Matrix tests; an administrator or auditor assigned to a case is refused evidence. |
| F6 | Medium | Evidence **record reads** were not audited (only original reads were). | `EVIDENCE_RECORDS_READ` audit event with evidence id, page and count. | Audit test. |
| F7 | Medium | The API returned no security headers (CSP, frame options, no-store, HSTS); HTTPS could not be enforced. | `security/http.py` middleware; `TRINETRA_REQUIRE_HTTPS`; TLS options for the API and gateway. | Header, HTTPS-refusal and HSTS tests. |
| F8 | Medium | Untrusted files were parsed **in-process** with no memory or CPU limits. | `security/sandbox.py`: spawned child with an rlimited address space, CPU, no file writes and no keys; default on for environment configuration. | Tests: isolated parsing equals in-process parsing; a memory-limit breach and malformed input are contained; end-to-end isolated ingest. |
| F9 | Medium | **Server error on missing fields:** `POST /cases/{c}/entity-resolution/review` without `action` or `reason` raised a TypeError (HTTP 500). Found by the route sweep. | Missing fields default to `None`, so the service returns 422. | The route sweep test. |
| F10 | Low | Executables and archives disguised as text formats were rejected only incidentally (UTF-8 decode). | Explicit signature refusal: ELF, PE, Mach-O, wasm, shebang, gzip, bzip2, xz, zstd, 7z, RAR, tar. | File-processing tests. |
| F11 | Low | The prompt-injection scanner could be bypassed with zero-width or full-width characters. | NFKC folding, zero-width and bidirectional stripping, more patterns. | Normalization tests. |
| F12 | Low | The gateway had no TLS option and no forwarded client address, so login throttling would key on the gateway. | Gateway HTTPS; `X-Forwarded-For` and `X-Forwarded-Proto` set by the gateway, replacing client values; the API trusts them only when configured. | Gateway test (the spoofed value is not forwarded). |
| F13 | Low | No protected backup or verified restore. | `security/backup.py` and CLI. | Backup tests (signature, wrong keys, tampering, overwrite protection, mode 0600, no plaintext) and a CLI run. |
| F14 | Low | Dependencies were declared with `>=` only. | `requirements-lock.txt` pins the audited environment. | — (hashes not yet added; see R6) |
| F15 | Info | Two defects introduced *during* M15 and caught before release: a login-failure audit entry overwrote its own event name, and the demo launcher's seeding sessions were not revoked. | Fixed (the context key was renamed; seeding sessions are revoked after seeding). | Authentication test; a demo database check. |

**No critical findings.** All high and medium findings are remediated in code and retested; one residual
action (R1) needs your decision.

## 3. Security test outcomes (M15.14)

The new suite is `tests/test_trinetra_security.py`: **25 tests, all passing**. Results by area:

| Area | Tests | Result |
|---|---|---|
| Authentication: hashing, policy, RFC 6238 vectors, sessions, expiry, revocation, lockout, throttle, MFA enrolment and replay, first-login password change | 7 | Pass |
| Authorization: least-privilege matrix; consistent enforcement across services; administration rules | 2 | Pass |
| Cross-case isolation: **152 case-scoped routes × {non-member, anonymous} = 304 requests**, 0 successes and no case data returned; **198 API routes** refuse anonymous callers; real-time and assistant scoping | 3 | Pass |
| Input validation and app security: headers, CSRF (cookie ignored), 64 KB body limit, malformed JSON, SQL-injection payloads in filters, case-id traversal, HTTPS enforcement, rate limits | 2 | Pass |
| File processing: traversal, type checks, executables and archives, decompression bomb, macros, unsafe archive paths, NUL bytes, isolation, size limit | 3 | Pass |
| Data protection: sealed originals and held uploads, row binding, tamper detection, rotation, key-file permissions, secret hiding | 3 | Pass |
| Backup and restore: verify, restore, overwrite protection, wrong keys, tampered manifest and database | 1 | Pass |
| AI and agents: injection normalization; workflow authorization (administrator and non-member refused); agent resource contracts | 1 | Pass |
| Privacy, audit, secrets: inventory, maintenance purge, log masking, audit coverage, append-only triggers, chain tamper detection, posture check, secrets scan | 3 | Pass |

Existing security-relevant suites, all still passing, include:

* separation of duties (M04, M10, M12, M13);
* the external-model gate and assistant prompt injection (M14);
* the frontend unsafe-pattern scan and GUI route contract (M13);
* custody and integrity (M11).

**Full regression:** **1264 passed**, 0 failed (full run 645 s: 1263 passed; the M13 GUI-contract test then passed after its harness gained the M15 routes), plus Node 17/17.

**Dependency scan:** pip-audit on 79 packages found 0 known vulnerabilities
(`docs/security/pip-audit-2026-12-24.json`). **Secrets scan:** 0 unallowed findings.

## 4. Control verification across modules (M15.17)

| Module | Control verified |
|---|---|
| M01–M02 ingestion | Admission grant bound to the bytes; filename and type checks; sealed originals; isolated parsing; audited reads |
| M03–M05 fusion and entity resolution | Guarded routes (sweep); review input validation (F9) |
| M04 orchestration | Workflow and task re-authorization; disabled agents not selected; no external transmission; approvals |
| M06–M09 graph, behaviour, anomaly, timeline | Guarded routes (sweep); graph query audit |
| M10 LDRA | Designated approver; creator ≠ approver; never sends; guarded routes |
| M11 custody | Integrity verification decrypts sealed originals; legal holds; checkpoints; bundle export decrypts |
| M12 reporting | Redaction floors; separation of duties; guarded routes |
| M13 Command Centre | CSP, no `innerHTML`; cookies dropped; spoof-proof forwarded headers; HTTPS option; sign-in, MFA and sign-out UI |
| M14 assistant | Case-scoped retrieval re-check; tool allow-list; injection normalization; external-model gate |

The `GET /security/posture` self-check (auditor or administrator) reports encryption, sealing coverage,
HTTPS, identity mode, MFA coverage, audit chain validity, demo mode and parser isolation.

## 5. Residual risks

| ID | Risk | Recommendation |
|---|---|---|
| R1 | The legacy LDRM demo audit key is in **public git history** (F1). Untracking it does not remove it from history or from clones. | Treat it as compromised. Rotate it: delete `data/ldrm/audit.key` and re-initialize the legacy demo LDRM database. This is destructive to local legacy demo audit data, so I left it for your decision. Rewriting public history is optional and also needs your decision. |
| R2 | Normalized records, analysis tables and the audit journal are not encrypted at the application level. | Run on full-disk or volume encryption. Consider SQLCipher if a database-level encryption mandate applies. |
| R3 | An attacker with database write access **and** the audit key can rebuild the audit chain. | Keep the audit key in a secret manager. Export M11 custody checkpoints to off-host WORM storage. |
| R4 | TOTP can be phished. Investigators are not MFA-required by default. | Add WebAuthn or a host IdP with phishing-resistant MFA; set `TRINETRA_MFA_REQUIRED_ROLES` to include INVESTIGATOR. |
| R5 | Session tokens live in browser sessionStorage, where they are reachable by XSS. | The strict CSP and no-`innerHTML` rule mitigate this. Consider HttpOnly cookies with CSRF tokens behind a reverse proxy if the threat model requires it. |
| R6 | The lock file has no hashes. The legacy `server.js` npm dependencies are not installed, locked or audited. | Generate a hashed lock (`uv pip compile --generate-hashes`). Run `npm audit` if `server.js` is used (`command-centre.js` needs no npm packages). |
| R7 | Parser libraries (openpyxl) still run on attacker input inside the sandbox. The sandbox uses rlimits, not seccomp or containers. | Run TRINETRA in a container with a read-only filesystem, no network for workers, and seccomp. |
| R8 | Single-node rate limits are in memory, and there is no WAF or DDoS protection. | Put the gateway behind a reverse proxy or WAF with connection limits. |
| R9 | Prompt-injection detection is heuristic. | The architecture does not depend on it: there is no tool execution from evidence, outputs are grounded and validated, and consequential actions are human-confirmed. |
| R10 | The offline benchmark harnesses (`dfap/trinetra/*/evaluation.py`, `benchmark.py`) use fixed mock tokens in temporary databases. | Acceptable: they are not network-reachable and the mock adapter is refused outside demo mode. |
| R11 | No independent penetration test or compliance review has been done. | Commission both before handling real case data. |
