# Security report (release candidate 1.0.0-rc1, Module 18, M18.06)

This is an **internal self-assessment**. It is not a certification, penetration test or legal compliance
opinion. Those require an independent assessment.

Sources:
* the M15 assessment ([security/M15_SECURITY_ASSESSMENT.md](security/M15_SECURITY_ASSESSMENT.md)) and threat
  model;
* the M17 deployment validation;
* the M18 end-to-end validation on the fictional fraud case, in-process and in the container deployment.

## 1. Validation results (M18.06)

Each control below was exercised through the public API by `dfap/trinetra/demo/final_validation.py` (run by
`tests/test_trinetra_final_validation.py` and against the container stack). Unit and security suites cover the
remaining cases.

| Control | Verified behaviour (M18 run) | Also covered by |
|---|---|---|
| Authentication | Bootstrap administrator forced to change password and enrol TOTP; approver roles enrolled MFA; failed codes rejected; sign-in rate limit enforced through the gateway (429 with `Retry-After`) | `test_trinetra_security.py` (lockout, session expiry, revocation, token hashing) |
| Role-based permissions | Investigator refused case creation (403); uploader refused own evidence admission (403); auditor read the audit trail without evidence access | Permission-matrix tests, including incompatible permission pairs |
| Case-level isolation | A non-member auditor got 403 on case evidence; assistant answers under a prompt-injection question cited only this case's evidence | Cross-case tests in every module suite |
| AI security controls | Assistant in deterministic mode: every citation verified, claims classified, injection flags recorded, no evidence from other cases | `test_trinetra_assistant.py` (injection corpus, transmission policy, hosted-provider blocking) |
| Approval mechanisms | Self-approval refused for legal requests and reports (403); workflow `FINAL_REPORT` checkpoint refused before investigator review (409) and released only by legal approval; 4 ambiguous entity merges (same-name pairs) held as non-blocking approvals for a human; the two different people named Ravi Kumar were not proposed for merging | Orchestration, LDRA and reporting suites |
| Evidence integrity | Stored SHA-256 equals the uploaded bytes for all 5 files; all originals `VERIFIED`; sealed at rest (`TRINETRA_REQUIRE_ENCRYPTION_AT_REST=true`) | Tamper and quarantine tests (M11, M15) |
| Audit records | HMAC audit journal valid; custody chain valid (108 entries); report and legal-request version histories intact; manifest verifies | `test_ldrm_dispatch_security.py`, M11 suite, incremental-verification regression test |
| Authorized export controls | Legal-request export marked `DRAFT` until approved, then `APPROVED`, with document and content digests (after the M18 gateway fix); report export `FINALIZED` with redaction header; TRINETRA has no send route; manual issue recorded by a supervisor | LDRA tests (no send or dispatch route), reporting redaction tests |
| Network exposure (containers) | API container on an internal network: internet egress **blocked**; only the gateway port published, on loopback; `/metrics` requires a token or an auditor | `scripts/deploy_smoke_test.sh`, `test_trinetra_deployment.py` |

**Defect found and fixed in M18.** The gateway's response-header allowlist dropped the legal-request export
headers (`X-Document-State`, `X-Request-Version`, `X-Document-SHA256`, `X-Content-SHA256`). Through the gateway,
an exported document's approval state and digests were therefore invisible to the client. The first container
run failed on this; the fix and a Node regression test are included, and the re-run passed.

## 2. Controls in place

| Layer | Controls |
|---|---|
| Identity | scrypt password hashing, lockout and throttling, TOTP MFA (required for administrators, supervisors, legal officers and auditors), revocable sessions with idle and absolute expiry, forced first-sign-in password change |
| Authorization | Least-privilege role matrix; separation of duties; case membership through `CaseGuard`; administrators cannot read evidence or approve |
| Data | AES-256-GCM sealing of originals (key ring, rotation); encrypted backups with signed manifests and fully verified restore; retention, legal holds, two-person disposition |
| Processing | Sandboxed, resource-limited parsing; upload, record and column limits; quarantine instead of failure |
| Application | Strict CSP and security headers; no `innerHTML` in the Command Centre; JSON log redaction; errors without internals; rate limits |
| AI | No evidence to unapproved providers (audited); grounding and citation verification; heuristic injection detection; proposed actions only |
| Deployment | Non-root, read-only containers with dropped capabilities; no egress; secrets as owner-only files; hash-pinned runtime dependencies |
| Supply chain | Secret scan and key-material check in the gate; dependency audit: pip-audit found no known vulnerabilities in the 80 installed packages (2026-12-24) |

## 3. Findings and residual risks

**M15 findings.**
* No critical findings.
* High and medium findings were remediated and retested
  ([M15 assessment §2](security/M15_SECURITY_ASSESSMENT.md)).

**Status of the M15 residual risks after M17–M18:**

| ID | Risk | Status |
|---|---|---|
| R1 | Legacy LDRM demo audit key in public git history | **Open.** Rotation and history rewriting need the owner's decision. |
| R2 | Records, analyses and audit journal not encrypted at the application level | Open. Use volume encryption. |
| R3 | An attacker with database write access plus the audit key can rebuild the chain | Open. Keep the key in a secret manager; export custody checkpoints off-host. |
| R4 | TOTP phishable; investigators not MFA-required by default | Open (configurable with `TRINETRA_MFA_REQUIRED_ROLES`) |
| R5 | Session tokens in `sessionStorage` | Open, mitigated by CSP and the no-`innerHTML` rule |
| R6 | Lock file without hashes | **Resolved for deployment:** `requirements-runtime.txt` is hash-pinned and installed with `--require-hashes` (M17). The development lock remains unhashed. |
| R7 | Parser libraries run on attacker input under rlimits only | **Reduced:** containers are read-only, have no network and drop all capabilities (Docker's default seccomp profile applies). A custom seccomp profile has not been written. |
| R8 | In-memory rate limits; no WAF | Open. Put a reverse proxy or WAF in front (sample nginx configuration provided). |
| R9 | Heuristic prompt-injection detection | Accepted: containment does not rely on it (verified in M18) |
| R10 | Fixed mock tokens in offline benchmark harnesses | Accepted: not network-reachable; refused outside demo mode |

**New in M18:**
* WebSocket upgrade fails in containers (no WebSocket library), so clients fall back to SSE. This is not a
  security issue.
* The legacy demo UI still uses `innerHTML`. It is disabled in production images.

## 4. Statement

The implemented controls operated as designed in the M18 validation, and no critical issue is known. TRINETRA has
**not** been independently assessed, penetration-tested or evaluated against any legal framework. Before any use
with real evidence, R1 should be resolved and the risks above accepted by the responsible organisation.
