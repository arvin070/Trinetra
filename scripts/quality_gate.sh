#!/usr/bin/env bash
# TRINETRA automated quality gate (program Module 16, M16.13). Every step must pass; the script stops at the
# first failure. Used locally and by .github/workflows/ci.yml.
#
#   scripts/quality_gate.sh            # full gate
#   QUICK=1 scripts/quality_gate.sh    # skip the full test suite and coverage (lint + security + TRINETRA tests)
#   AUDIT=1 scripts/quality_gate.sh    # also run pip-audit (network: sends package names/versions to PyPI/OSV)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-venv/bin/python}
RUFF=${RUFF:-"uvx ruff"}
step() { printf '\n== %s\n' "$*"; }

step "lint: repository hard errors (syntax, undefined names)"
$RUFF check dfap scripts tests
step "lint: TRINETRA code (pyflakes + bugbear B017/B023/B039)"
$RUFF check dfap/trinetra scripts tests/test_trinetra_*.py --select F,E9,B017,B023,B039
step "security: repository secrets scan"
$PY scripts/security/scan_secrets.py
step "security: no key material tracked"
if git ls-files | grep -E '\.(key|pem)$|demo-tokens\.txt|demo-accounts\.txt'; then echo "tracked key material"; exit 1; fi
step "frontend: syntax and unit tests"
git ls-files -z -- 'frontend/chandiger hackathon/dfap-prototype/*.js' 'frontend/chandiger hackathon/dfap-prototype/frontend/command-centre/js/*.mjs' \
  | while IFS= read -r -d '' f; do node --check "$f"; done
# Explicit file list: Node >= 22 resolves a bare directory argument as a module, not a test folder.
(cd "frontend/chandiger hackathon/dfap-prototype" && node --test tests/*.test.js tests/*.test.mjs)
# The preserved DFAP suites (WP4, M13/M14 investigation layer) read the frozen WP1/M3 pipeline outputs in
# output/ (git-ignored, deterministic, seed 42). A fresh clone has none: build them once from data/.
if [[ ! -f output/canonical_events.parquet || ! -f output/frozen_baseline_manifest.json ]]; then
  step "fixtures: build the DFAP pipeline artifacts (output/)"
  for mode in pipeline build-graph extract-features run-m3; do $PY main.py --mode "$mode" > /dev/null; done
fi
if [[ "${QUICK:-0}" == "1" ]]; then
  step "tests: TRINETRA suites"
  $PY -m pytest tests/test_trinetra_*.py -q -p no:cacheprovider
else
  step "tests: full suite with coverage"
  rm -rf .coverage-data && mkdir -p .coverage-data
  $PY -m coverage run -m pytest tests -q -rs -p no:cacheprovider
  $PY -m coverage combine -q
  step "coverage: TRINETRA >= 90%, repository >= 78%"
  $PY -m coverage report --include='dfap/trinetra/*' --fail-under=90 | grep TOTAL
  $PY -m coverage report --fail-under=78 | grep TOTAL
  git checkout -- data 2>/dev/null && git clean -fdq data 2>/dev/null || true   # tests mutate tracked fixtures
fi
if [[ "${AUDIT:-0}" == "1" ]]; then
  step "security: dependency vulnerabilities (pip-audit)"
  uv pip freeze --python "$PY" > /tmp/trinetra-freeze.txt
  uvx pip-audit -r /tmp/trinetra-freeze.txt --no-deps --disable-pip
fi
step "quality gate passed"
