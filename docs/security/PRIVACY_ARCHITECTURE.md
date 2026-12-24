# Privacy architecture (Module 15, M15.10)

TRINETRA processes personal data about investigation subjects and about its own users. This document
describes the technical privacy controls. Whether a deployment meets a particular law depends on its legal
basis, policies and an independent review; nothing here claims compliance.

## Data inventory

`GET /api/trinetra/v1/security/privacy` (needs SYSTEM_AUDIT) returns the live inventory, the retention
settings, the number of active legal holds and the minimization rules.

| Category | Store | Sensitivity | Protection | Retention |
|---|---|---|---|---|
| Evidence originals | `trinetra_evidence.raw` | High | AES-256-GCM sealed (row-bound); immutable; audited reads | M11 retention policy; disposition needs approval; blocked by legal hold |
| Normalized records | `trinetra_records` | High | Case-scoped; row SHA-256; immutable | With the evidence item |
| Analysis results | `trinetra_*` runs | High | Case-scoped; hash-checked; versioned | Case lifetime |
| Assistant conversations | `trinetra_assistant_*` | High | Owner and case scoped; hash-chained | `TRINETRA_ASSISTANT_RETENTION_DAYS` (30); purge keeps tombstones |
| Context snapshots | `trinetra_context_snapshots` | Medium | Case-scoped; hash-chained | `TRINETRA_CONTEXT_RETENTION_DAYS` (365) |
| Accounts | `trinetra_users` | Medium | scrypt hashes; sealed MFA secrets | Disabled, never deleted (audit linkage) |
| Sessions | `trinetra_sessions` | Medium | Token SHA-256 only; keyed client hash | 30 days after expiry |
| Login attempts | `trinetra_login_attempts` | Low | Keyed hashes only | 30 days |
| Audit journal | `audit` | Medium | HMAC chain; append-only; masked views | Permanent |

## Data minimization

* **Sign-in data.** Sign-in stores no IP addresses or user agents. Throttling and audit use keyed HMAC
  hashes of the username and client address; the key is derived from the audit key and never stored.
* **Logs.** Logs carry object ids, not content. E-mail addresses, phone-like digit runs, bearer tokens and
  credential fields are masked automatically.
* **Audit entries.** These hold metadata only. Assistant queries are audited without the question or
  answer; record reads without the records; backups without data.
* **Ingestion.** Only mapped fields become structured identifiers. The original bytes stay sealed and are
  reachable only through the audited original-read path.
* **Parsing.** The isolated parser receives only the bytes it must parse.
* **Assistant.** Assistant answers show source previews only to users with evidence permission; others
  see masked identifiers.

## Redaction

* **Reports (M12):** NONE, PARTIAL or FULL redaction, with floors by role (the policy a role is allowed
  to request). Redaction is applied before rendering, a leak check runs on the result, and exports
  record the redaction that was used.
* **Assistant (M14):** identifiers are masked for users without evidence permission.
* **Audit views:** identifiers in metadata are masked.

## Retention

The settings that drive retention:

* `TRINETRA_ASSISTANT_RETENTION_DAYS`
* `TRINETRA_CONTEXT_RETENTION_DAYS`
* `TRINETRA_APPROVAL_TTL_HOURS`
* `TRINETRA_SESSION_*`
* the M11 retention policies, which are versioned and approved

`POST /api/trinetra/v1/security/maintenance` (MANAGE_USERS, audited) runs the purges:

* old login attempts;
* dead sessions;
* expired assistant conversations, except under legal hold;
* context snapshots past retention.

Evidence is never purged automatically. Its disposition is a separately approved M11 workflow.

## Legal holds

* **Who:** placing a hold needs a designated approver with AUTHORIZE_REQUEST on the case, a reason of
  at least 10 characters and an authority reference. Release needs the same.
* **Recording:** holds are stored as append-only events.
* **Effect while active:**
  * no evidence disposition can be requested or approved;
  * assistant conversation purges are skipped for the case.

## Preventing unnecessary collection

* No telemetry, analytics or external calls, apart from an explicitly approved model provider.
* The embedding provider must be local.
* The demo launcher writes generated credentials only to 0600 files in the data directory.
* The gateway forwards no cookies and adds only the client address and scheme, for throttling.
