# Baseline and regression test report

Host: Linux x86-64, Python 3.13.18 (project `venv/`), torch 2.15 CPU,
local Ollama with `qwen3-fast:8b` reachable at `127.0.0.1:11434`. Node v20.18.0.
Command: `venv/bin/python -m pytest tests -q -p no:cacheprovider`
(always target `tests/`; a bare `pytest` also collects the repository copy under
`scratch/foundation/final-gate/` and stops with 199 collection errors).

## Baseline (before TRINETRA changes, 2026-12-22)

| Suite | Result |
|---|---|
| Python `tests/` | **888 passed**, 0 failed, 737 warnings, 584.16 s |
| Node `node --test tests/*.test.js` | 3 passed |

## Regression after all phases (2026-12-22)

| Suite | Result |
|---|---|
| Python `tests/` | **1010 passed**, 0 failed, 0 errors, 0 skipped, 738 warnings, 658.03 s |
| Node `node --test tests/*.test.js` | 3 passed, 0 failed |

The 122 new tests:

| Module | Tests | Covers |
|---|---:|---|
| `tests/test_trinetra_foundation.py` | 18 | settings validation and `DFAP_*` fallbacks, secret hiding, JSON log redaction, error mapping, legacy exception bases, migration idempotence and tamper detection, agent registry authorization and grounding, bootstrap safety |
| `tests/test_trinetra_ingestion_engine.py` | 65 | timestamp/identifier/amount/currency normalization, schema detection (incl. legacy DFAP headers), all formats and domains, malformed and missing values, duplicates within and across sources, quarantine with preserved originals, immutability triggers, XLSX macro/zip-bomb/formula handling, limits and filename validation, case isolation, admission grants, async queue and capacity, restart recovery, HTTP API |
| `tests/test_trinetra_fusion_agent.py` | 16 | confirmed vs inferred vs candidate vs rejected, source references resolve to stored rows, cross-source consistency, contradictions never bridge footprints, false correlations (shared NAT address, different country codes), competing hypotheses, missing records/timestamps, determinism, evidence untouched, incremental versions and deltas, reviews and alias acceptance, case scope, grounded claims, calibration, HTTP API |
| `tests/test_trinetra_entity_resolution.py` | 23 | name similarity levels, exact identifier entities and duplicate records, Fellegi-Sunter merges with canonical profiles, shared identifier ≠ shared identity (reassigned number, household handset), namesakes routed to review, organizations, reversible merge/split/undo, contradictory manual merges flagged, identifier variant review, determinism and versioning, cross-case authorization, grounded claims, labeled evaluation (seeds 7 and 23), metric self-check, HTTP API |

Existing tests changed: five assertions on brand text now expect "TRINETRA"
(listed in [MIGRATION_PLAN.md](MIGRATION_PLAN.md)); one frontend assertion was
strengthened to check the TRINETRA title and the preserved legacy case ID. No
test was deleted or skipped. The existing 54 M01 tests pass unchanged after the
M01 error classes moved into the central hierarchy.

Warnings are pre-existing: scikit-learn `InconsistentVersionWarning` (saved
model from 1.9.1 loaded on 1.10.0), library `FutureWarning`/`DeprecationWarning`,
and Starlette's `httpx` test-client deprecation.

## Entity resolution evaluation (synthetic, labeled)

`scripts/evaluate_trinetra_entity_resolution.py` →
[`benchmarks/trinetra_entity_resolution.json`](benchmarks/trinetra_entity_resolution.json)

| Seed | People | Precision | Recall (auto-merge) | Recall incl. review queue | Pairwise false merge rate | Seconds |
|---:|---:|---:|---:|---:|---:|---:|
| 7 | 60 | 1.000 | 0.480 | 0.946 | 0.0 | 0.27 |
| 11 | 60 | 1.000 | 0.485 | 0.944 | 0.0 | 0.20 |
| 23 | 60 | 1.000 | 0.410 | 0.970 | 0.0 | 0.18 |
| 7 | 150 | 1.000 | 0.453 | 0.928 | 0.0 | 0.50 |
| 31 | 300 | 1.000 | 0.456 | 0.936 | 0.0 | 1.50 |

Interpretation and caveats:

* The resolver is deliberately conservative: matches supported only by name,
  device or IP address are sent to investigators instead of being merged, which
  is why automatic recall is ≈0.45 while recall including the review queue is
  ≈0.94.
* Seed 23 initially produced false merges (precision 0.96): a phone reassigned
  within one family chained "S. Duarte" and "L. Duarte". The name rule was
  corrected (same surname with different given-name initials is a
  disagreement) and seed 23 is now a regression test, so it is no longer an
  independent measurement; seeds 11 and 31 and the 150-person run are.
* All data is synthetic with a simple noise model. These figures do not
  establish real-world accuracy.

## Known test-environment issues (unchanged)

* Several legacy tests write to tracked files under `data/`
  (`query_decision_events.jsonl`, `paper3_events_*.jsonl`). After a run, restore
  with `git checkout -- data && git clean -fdq data`.
* Nineteen legacy copilot tests need a reachable local model; with Ollama
  unavailable they fail (documented in `docs/foundation/REPORT.md`).
