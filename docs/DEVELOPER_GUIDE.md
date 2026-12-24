# TRINETRA developer guide (release candidate 1.0.0-rc1)

## Set-up

```bash
scripts/ci_install.sh             # pinned environment in ./venv (torch CPU build from the PyTorch index)
scripts/quality_gate.sh            # lint, secret scan, frontend tests, full suite with coverage
AUDIT=1 scripts/quality_gate.sh    # adds pip-audit (needs network)
```

**Run tests the right way:**
* Always target `tests/`: `venv/bin/python -m pytest tests -q -p no:cacheprovider`.
* Some legacy suites write into the tracked `data/` directory. Restore it afterwards:
  `git checkout -- data && git clean -fdq data`.
* The preserved DFAP suites need the WP1/M3 pipeline outputs in `output/` (git-ignored). The quality gate
  builds them on a fresh clone; by hand: `for m in pipeline build-graph extract-features run-m3; do
  venv/bin/python main.py --mode $m; done`.
* Tests marked `requires_ollama` (19 DFAP tests using a live local LLM) run when an Ollama server answers at
  `OLLAMA_BASE_URL` (default `http://localhost:11434`) and are reported as SKIPPED otherwise. The gate prints
  every skip with its reason (`-rs`).
* Frontend: `cd "frontend/chandiger hackathon/dfap-prototype" && node --test tests/`. It needs no npm packages.

## Repository layout

| Path | What |
|---|---|
| `dfap/trinetra/` | TRINETRA (132 Python files, 29,189 lines). One package per module. |
| `dfap/trinetra/migrations/` | 17 numbered, checksummed SQL migrations, applied at start-up; edits to applied files are detected |
| `dfap/trinetra/serve.py`, `ops.py` | Production entry point; health and metrics |
| `dfap/trinetra/demo/` | Fictional fraud dataset (`fraud_case.py`), the HTTP client, the 21-step validation driver |
| `dfap/` (outside `trinetra/`) | The original DFAP code (WP1–WP4, the investigation layer, LDRM), preserved and still tested |
| `frontend/chandiger hackathon/dfap-prototype/` | Command Centre (`frontend/command-centre/`, native ES modules, no build step), Node gateway (`gateway.js`, `command-centre.js`), the legacy DFAP UI under `/legacy` |
| `tests/` | 96 Python test modules; `test_trinetra_*.py` hold the TRINETRA suites |
| `scripts/` | Launchers, admin, migration, backup, benchmarks, deployment validation, quality gate |
| `deploy/`, `docker-compose*.yml` | Container deployment ([DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)) |

## Rules the code base follows

1. **Case scope everywhere.** Every service method takes a credential and a `case_id` and calls
   `CaseGuard.require(...)` first. Never query another case's rows.
2. **Evidence is immutable.** Originals are sealed (`TRNENC1`, AES-256-GCM) and protected by SQLite triggers.
   Derived outputs are new versions with input and output SHA-256.
3. **Findings cite evidence.** Each finding carries `evidence_refs` (evidence id, record id, row hash), and the
   verification agent checks them. Do not emit a finding without references.
4. **No fabricated confidence.** Report `INSUFFICIENT_DATA`, with a note, when a method's minimums are not met.
5. **Humans decide consequential things.** Approvals, legal requests, report finalization and merges go through
   the approval services. Separation of duties is enforced in code.
6. **Nothing leaves by default.** No network calls from agents. A hosted model is used only if explicitly
   approved, and never receives evidence otherwise.
7. **Secrets** come from the environment or `*_FILE`, never from code or tests (the gate scans for them).
8. **Errors** use the hierarchy in `dfap/trinetra/errors.py`; the API maps it to status codes.

## Adding an agent

1. Implement the analysis as a service in its own package. Store versioned output with digests.
2. Wrap it in an `InvestigationAgent` (`orchestration/agent.py`), with typed parameters, capability, required
   permission, `health()` and findings with `evidence_refs`. Register it in `orchestration/__init__.py`.
3. Add it to a workflow in `orchestration/workflows.py` (the DAG is validated) and to `RUN_TABLES` in
   `custody/log.py`, so custody and reproducibility cover it.
4. Expose read endpoints in `<package>/api.py` and mount them in `api.py`.
5. Tests: unit tests, case isolation, determinism, an HTTP test, and an orchestration test. Extend
   `demo/final_validation.py` if it adds a workflow step.

## Database changes

Add a new numbered file in `dfap/trinetra/migrations/`; never edit an applied one. Production upgrades use
`scripts/trinetra_migrate.py apply`, which takes a verified backup first.

## Quality gate (what CI runs)

`.github/workflows/ci.yml` runs:
1. ruff and pyflakes;
2. the secret scan;
3. Node tests;
4. the full pytest suite under coverage;
5. compose validation, image build and the smoke test.

Results for this release are in [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md).
