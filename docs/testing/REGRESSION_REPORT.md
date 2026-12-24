# Regression report (Module 16)

Command: `scripts/quality_gate.sh` (full) or `venv/bin/python -m pytest tests -q -p no:cacheprovider`. Every run
below used the full Python suite. Node tests: `node --test tests/` in `frontend/chandiger hackathon/dfap-prototype`.

## History against the DFAP baseline

| Point | Python tests | Failures | Node | Source |
|---|---:|---:|---:|---|
| DFAP baseline (before TRINETRA, 2026-12-22) | 888 passed | 0 | 3 | docs/BASELINE_TEST_REPORT.md |
| After the M01–M03 foundation | 1,010 passed | 0 | 3 | docs/BASELINE_TEST_REPORT.md |
| After M12 | 1,199 passed | 1, a concurrent-edit artefact that passed on re-run | 3 | tracker M12 |
| After M13 | 1,209 passed | 0 | 16 | docs/testing/M13_TEST_REPORT.md |
| After M14 | 1,239 passed | 0 | 17 | docs/testing/M14_EVALUATION_REPORT.md |
| After M15 | 1,264 passed | 0 | 17 | docs/security/M15_SECURITY_ASSESSMENT.md |
| M16 baseline (start of M16, under coverage) | 1,264 passed | 0 | 17 | this report |
| **M16 final** | **1,276 passed** | **0** | 17 | this report (764 s under coverage) |

No DFAP test was deleted, skipped or weakened at any point. Changed assertions are listed in each module's report. In
M16, four broad `pytest.raises(Exception)` assertions were narrowed to the specific exception, which makes them
stricter.

## Regressions found during M16

| # | Regression | Found by | Cause | Fix | Retest |
|---|---|---|---|---|---|
| R1 | `test_ldrm_dispatch_security.py` (2 tests) failed with `Audit integrity failure` | The first full M16 gate run | Incremental audit verification (B1) cached a head written inside a transaction that then rolled back | A cached head that no longer matches triggers a full verification instead of failing | The 2 tests pass; new test `test_incremental_audit_survives_rolled_back_appends` |

Defects found by the new static analysis (not regressions, but pre-existing):

| # | Defect | Fix |
|---|---|---|
| D1 | `dfap/investigation/temporal_sequence.py` used `re` without importing it, so `_is_canonical_entity_token` raised `NameError` on any call (reachable from sequence building) | `import re`; regression test `test_static_analysis_defect_fixed_in_temporal_sequence` |
| D2 | Loop-variable closures in two benchmark helpers (`resolution/benchmark.py`, `scripts/benchmark_trinetra_m01.py`) | Variables bound explicitly (behaviour unchanged) |
| D3 | 12 unused imports and 1 unused variable in TRINETRA code, scripts and tests | Removed |

## Coverage

| Scope | Statements | Coverage |
|---|---:|---:|
| `dfap` (whole repository package, excluding `dfap/experiments`) | 40,358 | **80.9 %** (80.8 % at M16 start) |
| `dfap/trinetra` (TRINETRA modules) | 17,778 | **93.4 %** (93.3 % at M16 start) |

The quality gate fails if TRINETRA coverage drops below 90 % or repository coverage below 78 %.

## Regression-prevention policy

1. Every change runs `scripts/quality_gate.sh` locally; CI (`.github/workflows/ci.yml`) runs the same gate with
   `AUDIT=1` on every push to `main` and on every pull request.
2. A change may not delete, skip or weaken a test to pass the gate. Changed assertions must be listed in the module
   report with the reason.
3. A defect fix comes with a test that fails before the fix.
4. Performance-sensitive paths have guard tests:
   * audit append cost must not grow with the journal;
   * hot queries must keep their index plans;
   * the entity summary must stay smaller than the full list.
5. Security tests (M15) are part of the default suite: the route sweep fails on any new case-scoped route that leaks.
6. Generated data in `data/` is restored after test runs (`git checkout -- data`), so fixtures cannot drift.
