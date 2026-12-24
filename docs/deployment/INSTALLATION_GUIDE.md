# TRINETRA installation guide (Module 17)

TRINETRA is a decision-support platform for authorized investigations. This guide covers five deployment profiles.
Nothing here constitutes a security certification; see [../security/M15_SECURITY_ASSESSMENT.md](../security/M15_SECURITY_ASSESSMENT.md).

## Profiles

| Profile | Use | How |
|---|---|---|
| Local development | Code changes, tests | Python venv + `node command-centre.js` (below) |
| Synthetic demonstration | Showing the platform with fictional data | `docker compose -f docker-compose.demo.yml up -d --build` |
| Single-server deployment | One investigation unit on one host | `deploy/setup.sh` + `docker compose up -d --build` ([DOCKER_DEPLOYMENT.md](DOCKER_DEPLOYMENT.md)) |
| On-premises restricted network | No internet access at run time | Single-server deployment with images built elsewhere or loaded from tarballs; no model, or the local Ollama profile |
| Multi-service | Not justified by the current architecture | See "Multi-service deployments" in DOCKER_DEPLOYMENT.md |

## Hardware

Measured on a 12-thread laptop CPU with 15 GB RAM; see [../testing/PERFORMANCE_BENCHMARKS.md](../testing/PERFORMANCE_BENCHMARKS.md).

| | Minimum | Recommended | Basis |
|---|---|---|---|
| CPU | 2 cores | 4+ cores | Two ingestion and two orchestration workers by default; parsing runs in its own process |
| RAM (API) | 2 GB | 4–8 GB | Peak process RSS 483 MB for a 4,133-record case; cases are analysed in memory, so memory grows with case size |
| RAM (local model, optional) | 8 GB | 16 GB+ | Model-dependent (an 8B-parameter quantized model needs about 6–8 GB) |
| Disk (images) | 1.4 GB | — | API image 1.12 GB, gateway image 194 MB (measured) |
| Disk (data) | — | about 25 KB per evidence record, plus backups | 97 MB for 4,133 records including analyses; multiply by the number of retained backups |
| OS | Linux x86-64 with Docker 24+ and Compose v2 | — | Tested with Docker 29.10 and Compose 5.8 |

No GPU is needed. The platform runs fully without any AI model, using deterministic agents and the assistant's
deterministic mode.

## External dependencies

| Dependency | When | Notes |
|---|---|---|
| Docker Engine + Compose | Container profiles | — |
| `python:3.13-slim`, `node:20-alpine` base images | Build time | Pulled from Docker Hub; mirror them for restricted networks |
| PyPI packages | Build time | 45 hash-pinned runtime packages (`requirements-runtime.txt`) |
| `ollama/ollama` image | Optional (`ai` profile) | Not pulled unless the profile is used |
| TLS certificate | Production | From your PKI; terminate at a reverse proxy (`deploy/nginx/trinetra.conf`) or at the gateway (`docker-compose.tls.yml`) |
| Internet at run time | Never required | The API container runs on an internal network without egress |

## Single-server installation

```bash
git clone <your TRINETRA repository> trinetra && cd trinetra
deploy/setup.sh                 # owner-only secrets, data directories, .env (shows the bootstrap admin password once)
$EDITOR .env                    # review bind address, port, HTTPS and limits
docker compose up -d --build    # build and start; the API applies migrations at start
scripts/deploy_smoke_test.sh    # health, connectivity, private metrics, egress blocked, protected backup
```

Then open `http://127.0.0.1:8080` (or your reverse proxy's HTTPS URL) and sign in as `admin` with the bootstrap
password. TRINETRA then requires two things:

1. **Change the password.**
2. **Enrol an authenticator app (TOTP).** This is required for administrators, supervisors, legal officers and
   auditors.

After that, create the accounts your unit needs; see [ADMINISTRATOR_GUIDE.md](ADMINISTRATOR_GUIDE.md). Delete
`deploy/secrets/bootstrap_admin_password` once the administrator has signed in.

### Restricted networks

Build on a connected machine, then load the images on the target:

```bash
docker compose build
docker save trinetra/api:1.0.0-rc1 trinetra/gateway:1.0.0-rc1 | gzip > trinetra-images.tar.gz
# on the target:
gunzip -c trinetra-images.tar.gz | docker load
```

`docker compose up -d` then uses the loaded images; set `pull_policy: never` if your Compose version pulls by default.
For a local model, pre-load the `ollama/ollama` image and the model files into the `ollama-models` volume.

## Synthetic demonstration

```bash
deploy/setup.sh   # only to create deploy/var/demo and the container user mapping
docker compose -f docker-compose.demo.yml up -d --build
```

The demo runs as a separate project with its own port (127.0.0.1:8090) and data directory (`deploy/var/demo`).
Every page shows a demonstration banner. Fictional accounts and passwords are written once to
`deploy/var/demo/demo-accounts.txt` (mode 0600).

The demo seeds a fictional case and runs ingestion, all agents and a gap analysis. Its admission decisions are
labelled as automated demo seeding, not as human reviews. `TRINETRA_DEMO_SIZE` selects small (289 records), medium
(1,031) or large (4,133).

## Local development

```bash
uv venv venv --python 3.13 && uv pip install --python venv/bin/python -r requirements-lock.txt -r requirements-dev.txt
scripts/quality_gate.sh                       # lint, secrets, frontend, tests with coverage
TRINETRA_DEMO_MODE=true venv/bin/python scripts/run_trinetra_command_centre.py --demo --local-identity --seed-synthetic --seed-complete
(cd "frontend/chandiger hackathon/dfap-prototype" && TRINETRA_API_URL=http://127.0.0.1:8100 node command-centre.js)
```

## Verifying an installation

| Check | Command | Expected |
|---|---|---|
| Configuration | `docker compose run --rm api --check` | `configuration OK` |
| Health | `docker compose ps` | Both services `healthy` |
| End-to-end | `venv/bin/python scripts/deploy_validate.py --admin-password-file deploy/secrets/bootstrap_admin_password` | `{"ok": true}` (only on a fresh installation: it activates the bootstrap administrator) |
| Backup and restore | `docker compose --profile ops run --rm backup` | `"valid": true`, `"audit_chain": true` |

The validation run recorded in [../testing/M17_DEPLOYMENT_REPORT.md](../testing/M17_DEPLOYMENT_REPORT.md) used exactly these steps.
