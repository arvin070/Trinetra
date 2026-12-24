# TRINETRA deployment guide (release candidate 1.0.0-rc1)

The deployment is a hardened single-server Docker Compose stack:
* an API container (agents, SQLite, sealed evidence) on an internal network with no egress;
* a gateway container serving the Command Centre, the only published port (loopback by default).

The detailed guides:

| Topic | Document |
|---|---|
| Profiles, hardware, external dependencies, installation, restricted networks, the demo | [deployment/INSTALLATION_GUIDE.md](deployment/INSTALLATION_GUIDE.md) |
| Services, hardening, health, logs, metrics and alerts, TLS and reverse proxy | [deployment/DOCKER_DEPLOYMENT.md](deployment/DOCKER_DEPLOYMENT.md) |
| Every setting, secrets and key rotation, AI model deployment | [deployment/CONFIGURATION_GUIDE.md](deployment/CONFIGURATION_GUIDE.md) |
| Accounts, agents, monitoring, upgrades | [deployment/ADMINISTRATOR_GUIDE.md](deployment/ADMINISTRATOR_GUIDE.md) |
| Backup, restore, disaster scenarios, recovery limits | [deployment/DISASTER_RECOVERY.md](deployment/DISASTER_RECOVERY.md) |
| What was validated, and how | [testing/M17_DEPLOYMENT_REPORT.md](testing/M17_DEPLOYMENT_REPORT.md), [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md) |

## Quick start

```bash
deploy/setup.sh                 # owner-only secrets, data directories and .env
docker compose up -d --build
scripts/deploy_smoke_test.sh    # health, connectivity, protected metrics, egress blocked, backup
# optional, on a fresh installation only (it activates the bootstrap administrator):
venv/bin/python -m dfap.trinetra.demo.final_validation --admin-password-file deploy/secrets/bootstrap_admin_password
```

## Requirements (measured)

| | Minimum | Recommended |
|---|---|---|
| CPU | 2 cores | 4+ cores |
| RAM | 2 GB | 4–8 GB (peak 505 MB RSS for a 4,133-record case in the benchmark) |
| Disk | 1.4 GB images | Plus about 25 KB per evidence record, plus backups |
| Software | Linux x86-64, Docker 24+ and Compose v2 | — |
| Network | None at run time | Build time: Docker Hub and PyPI, or mirrors |

## Verified (2026-12-24)

* Clean-environment build and installation: `ok: true` in 2 min 5 s.
* The 21-step fictional investigation through the container gateway: `ok: true`, 78 s, including about 60 s of
  sign-in rate-limit waits.
* Health checks.
* Egress blocked from the API container.
* Protected metrics.
* Backup, and verified restore of 5 evidence items.

## Not verified

* CI on hosted runners.
* TLS with real certificates.
* The local-model (Ollama) profile.
* A restricted-network installation.
* Alerting.
* A host-loss drill.
* High availability (not supported: SQLite has a single writer).

See [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).
