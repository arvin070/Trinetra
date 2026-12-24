# Administrator guide (Module 17)

Administrators manage accounts, agents and the deployment. By design, administrators **cannot read evidence,
ingest, approve or sign** (least privilege; see [../security/ACCESS_CONTROL.md](../security/ACCESS_CONTROL.md)).

## First start

1. Run `deploy/setup.sh`, then `docker compose up -d --build`.
2. Sign in as `admin` with the bootstrap password (shown once by `setup.sh`). TRINETRA requires a new password,
   then TOTP enrolment.
3. Delete `deploy/secrets/bootstrap_admin_password`.
4. Create the unit's accounts (below). Each new account must change its temporary password at first sign-in. The
   approver, auditor and administrator roles must also enrol MFA.

## Accounts

| Task | API (MANAGE_USERS) | CLI |
|---|---|---|
| List | `GET /api/trinetra/v1/admin/users` | `docker compose exec api python scripts/trinetra_admin.py list-users` |
| Create | `POST /admin/users {username, display_name, role, password, must_change_password}` | `… trinetra_admin.py create-user --username u --role INVESTIGATOR --display-name "…"` (prompts for the password) |
| Change role | `POST /admin/users/{id}/role {role, reason}` | — |
| Disable / enable | `POST /admin/users/{id}/status {status, reason}` | — |
| Unlock after lockout | `POST /admin/users/{id}/unlock {reason}` | — |
| Reset MFA (lost device) | `POST /admin/users/{id}/reset-mfa {reason}` | — |
| Reset password | `POST /admin/users/{id}/password {password, reason}` | — |
| End sessions | `POST /admin/users/{id}/revoke-sessions {reason}`; `GET /admin/users/{id}/sessions` | — |

**Roles:**

| Role | Can do |
|---|---|
| INVESTIGATOR | Evidence work, drafting |
| LEGAL_OFFICER | Review and approval |
| SUPERVISOR | Evidence work, approvals, case management |
| AUDITOR | Read the audit trail, posture and privacy inventory |
| ADMIN | Accounts, agents and providers |

**Rules:**
* Every change needs a reason and is audited.
* Role changes, disabling and MFA resets end the user's sessions.
* You cannot change your own role or status, and the last active administrator cannot be removed.
* Accounts are disabled, never deleted, so their audit history stays linked.

Cases are created by supervisors (Command Centre → Cases), who assign members. Assignment never adds permissions.

## Agents

* **Monitoring:** the Command Centre's AI agents page (members of a case) and `GET /api/trinetra/v1/agents`.
* **Disable or enable an agent:** `POST /agents/{agent_id}/disable` or `/enable` with a reason. This is audited, and
  disabled agents are skipped by workflows and the assistant.

## Monitoring and maintenance

| Task | How |
|---|---|
| Health | `docker compose ps`; `/health/ready` |
| Logs | `docker compose logs -f api` (JSON; identifiers masked) |
| Metrics and alerts | See [DOCKER_DEPLOYMENT.md](DOCKER_DEPLOYMENT.md) |
| Security self-check (auditor/admin) | `GET /security/posture` |
| Privacy inventory | `GET /security/privacy` |
| Retention purge (sessions, login attempts, expired assistant conversations, context snapshots; legal holds respected) | `POST /security/maintenance`, daily |
| Audit log (auditor/admin) | `GET /audit`, or Command Centre → Audit & security |
| Backups | Daily: `docker compose --profile ops run --rm backup`; see [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md) |
| Upgrades | 1. Back up. 2. `git pull`. 3. Preview with `docker compose run --rm api --check` and `docker compose exec api python scripts/trinetra_migrate.py status`. 4. `docker compose up -d --build`. Migrations apply at start; roll back by restoring the pre-upgrade backup. |
| Dependency audit | `AUDIT=1 scripts/quality_gate.sh` (pip-audit) |

## Security operations

* Investigate `AUTH_ACCOUNT_LOCKED`, `AUTH_LOGIN_THROTTLED`, `CASE_ACCESS_DENIED`, `ASSISTANT_REQUEST_BLOCKED` and
  `EXTERNAL_MODEL_TRANSMISSION_BLOCKED` events in the audit log.
* Rotate keys as described in [CONFIGURATION_GUIDE.md](CONFIGURATION_GUIDE.md). Rotate the metrics token whenever
  someone with access leaves.
* Never enable `TRINETRA_DEMO_MODE` on a deployment that holds real evidence; the production entry point refuses it.
* Keep `TRINETRA_BIND=127.0.0.1` behind a TLS reverse proxy. Do not publish the API port.
