# M01 module report — first TRINETRA increment

Review date: 2026-12-20, Asia/Kolkata.

**Acceptance: PASS for the case-scoped ingestion adapter. Overall M01 product
migration: PARTIAL, not release-ready.** Production host integration and migration
of legacy callers remain open. No later module has been implemented as part of
this increment. The 30-module/23-agent platform is not complete.

## Audit and gaps

The existing IngestionParser already implements deterministic filename/row-based
event IDs, row-level SHA-256 references, domain normalization, rejection
accountability, and provenance metadata. The frozen schemas and parser were
reused without edits. Existing EntityResolver and Gate 1 tests were retained.

The legacy ingestion endpoint accepts input/output directory paths without a
case authorization boundary. The parser alone has no evidence-admission policy,
case binding, bounded request concurrency, or transactional ingestion audit.
The repository supplies reusable LDRM access, identity, case, SQLite, and journal
interfaces, but the shipped mock identities/cases are not a production authority.

## Proposed and implemented changes

| File | Change |
|---|---|
| `dfap/trinetra/__init__.py` | Product name and additive contract version |
| `dfap/trinetra/ingestion.py` | Authenticated case boundary, human admission grants, bounded parsing, immutable source identity, persistent evidence and atomic audit |
| `dfap/trinetra/api.py` | Opt-in TRINETRA POST/read endpoints, authentication, upload bounds, explicit failures |
| `tests/test_trinetra_m01.py` | 54 synthetic unit/integration/negative/regression cases |
| `scripts/benchmark_trinetra_m01.py` | Reproducible synthetic admission/parser/storage benchmark |
| `docs/benchmarks/trinetra_m01.json` | Actual measured results, versions and limitations |
| `docs/TRINETRA_ARCHITECTURE.md` | Proposed 30-module map, 23 specialist roles, one master, sequential acceptance ledger |
| `docs/TRINETRA_M01_API.md` | Versioned API, host trust contract, limits and deployment limitations |
| `dfap/wp4/workspace.py` | Missing `Set` import exposed by Python 3.13 test collection |
| `dfap/ldrm_subsystem/providers/sandbox/authorization.py` | Use the already imported enum alias in its annotation, preserving the exported compatibility alias |
| `requirements.txt` | Bound torch below 2.16 after observing torch-geometric 2.8.1 import failure with 2.16 |

No algorithms, original evidence IDs, UUID namespace, canonical columns, or
frozen artifacts were rewritten. No production evidence or external provider
was contacted. Dependencies were installed in an ignored project `venv/`.

## Acceptance evaluation

| Criterion | Evidence | Result |
|---|---|---|
| Reuse existing analytical implementation | Four-domain output comparison against original parser | PASS |
| Preserve evidence IDs and row hashes | Exact event/provenance/report equality plus existing hash/Gate 1 tests | PASS |
| Case and least-privilege checks | Invalid credential, foreign/closed case, revoked permission/membership, dual-member cross-case read | PASS |
| Human-controlled evidence admission | Wrong bytes/case/domain/name, missing/expired grant, nonhuman/unauthorized approver, revocation during parse | PASS |
| Untrusted input handling | Traversal, malformed CSV/JSON, duplicate keys, nested values, NaN, NUL, invalid UTF-8, instruction text treated only as data | PASS |
| Bounded local execution | Byte/row/column configuration, parser contention, concurrent HTTP upload, chunked-body limit | PASS |
| Transactional execution | Audit outage before and after journal insertion rolls back evidence and journal | PASS |
| Persistent case isolation and integrity | Restart, idempotent replay, conflicting source name, tampered stored bytes/result/domain and replay | PASS |
| Preserve current frozen inputs | All eight supplied artifact digests match their manifest before work and remain identical afterward | PASS |
| Integrate production identity/case/grant authority | Only explicit adapter injection exists; no production identity integration was configured or tested | OPEN |
| Migrate legacy ingestion callers and application deployment | Separate API factory exists; legacy application remains unchanged | OPEN |
| Entire laptop/LLM/multimodal product acceptance | Not exercised by M01 | NOT EVALUATED |

## Actual test results

Main command (run from repository root):

```sh
venv/bin/python -m pytest -q \
  tests/test_trinetra_m01.py \
  tests/test_schema_and_hashing.py tests/test_validation_accountability.py \
  tests/test_header_contract.py tests/test_gate1.py \
  tests/test_m1_enterprise_hardening.py tests/test_m1_identity_ambiguity.py \
  tests/test_linkage_and_clustering.py tests/wp4/test_workspace_state.py
```

Result: **108 passed in 23.28 seconds**, including 54 new TRINETRA tests.
Twenty dependency deprecation warnings remain: Starlette's httpx test-client
transition and pandas' future removal of an inplace argument in existing linkage.

Additional existing `tests/test_ldrm_dispatch_security.py`: **4 passed in
2.78 seconds** after the dependency/annotation corrections. This run used the
repository on PYTHONPATH with working directory `scratch/trinetra` and an
LDRM_STORAGE_DIR under that scratch directory, so synthetic persistence and
audit logs did not write into the user's existing evidence directories.

After constraining torch, three existing graph regressions also passed in
13.66 seconds: `test_known_pair_uses_actual_model`,
`test_unknown_pair_is_unavailable`, and
`test_tgn_prediction_does_not_mutate_memory` in
`tests/test_graph_ml_ablation.py`. They used OMP_NUM_THREADS=2 and
MKL_NUM_THREADS=2. The dependency emitted 121 Python typing deprecation
warnings. This validates actual model inference, abstention for unknown nodes,
and TGN memory preservation under the tested dependency combination.

Total across these final targeted runs: **115 passed**, including **54 new
TRINETRA cases**. No failures remain in these selected tests.

Earlier attempts are not hidden: initial test collection failed on the missing
Set import; dispatch regressions first failed on missing SHAP/PyTorch, then
torch 2.16's missing `torch.jit.script`, then the enum forward annotation.
These were resolved and the affected tests rerun. One command referenced a
nonexistent `tests/wp4/test_workspace.py`, collected no tests, and was corrected
to `test_workspace_state.py`. No test assertions were weakened or skipped.

This is a targeted regression result, not a full-repository test certification.

## Actual benchmark

Command: `venv/bin/python -m scripts.benchmark_trinetra_m01`.
Raw results: [trinetra_m01.json](benchmarks/trinetra_m01.json).

| Synthetic rows | Raw bytes | Seconds | Rows/second | Process peak RSS (KiB) |
|---:|---:|---:|---:|---:|
| 1,000 | 37,918 | 0.338284 | 2,956.10 | 130,092 |
| 10,000 | 388,918 | 3.334161 | 2,999.26 | 167,664 |

One sample per size on the execution host, CPU only, Python 3.13.18, pandas
3.1.2, NumPy 2.5.5, Pydantic 2.14.4. Includes admission checks, parser,
SQLite evidence commit, and journal; excludes startup/import time from latency.
RSS is cumulative process peak including imports. These figures are not an
RTX 3050 benchmark, concurrent-load study, statistical latency distribution,
or power-loss durability test.

## Remaining limitations and next gate

M01 stores parser outputs and original bytes; entity resolution and canonical
Parquet publication remain the existing M02/M03 responsibilities. Production
authentication, case assignments, human grant provisioning, key custody and
revocation must be connected through the documented host interfaces. Merely
injecting mocks does not satisfy that production acceptance criterion.

The legacy server still exposes its original routes. The new app deliberately
does not mount those routes, but deployment/caller migration has not been done.
Journal verification scans history, storage is not encrypted by this slice,
and external audit checkpoints, upload deadlines, rate limits, retention and
hardware qualification remain open. There is no new LLM runtime, 23-agent
implementation, multimodal processing, memory service, or unified UI yet.

The next work is to close these M01 integration items before claiming the
module fully migrated, then evaluate M02 incrementally under the architecture
ledger. This report must not be read as completion of the full upgrade.
