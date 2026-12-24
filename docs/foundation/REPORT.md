# DFAP foundation validation and freeze

Review date: 2026-12-20 (Asia/Kolkata). Scope: existing architectural M01–M14.
No M15 implementation or expansion of the target agent architecture is included.

## Gate decision

Final regression execution is in progress. The research workflow has completed
its fresh synthetic pipeline and its first full live-model test run. Production
use remains blocked by the explicit limitations below. This document will record
the final measured totals before the gate is closed.

## What was inspected and preserved

The repository inventory records source, tests, research documentation and frontend
assets. Existing ingestion, resolution, schemas, graph, domain analytics, baseline,
anomaly, temporal, fusion, provenance, workspace, copilot and LDRM implementations
were reused. See [module inventory](MODULE_INVENTORY.md) for M01–M14 acceptance
scope and [compatibility contracts](COMPATIBILITY.md) for exact behavior changes.
No historical analytical algorithm or frozen artifact was replaced wholesale.

The original eight frozen Parquet hashes match `output/frozen_baseline_manifest.json`.
Their schemas and row counts are recorded in `manifest.json`. All 13 canonical
events have ledger references; all 13 source rows independently reproduce their
stored hashes. All 12 frozen findings resolve to original evidence without chain
issues. Historical research reports describe earlier baselines and are retained;
the current manifest is not silently replaced by those historical hashes.

## Repairs made

- Reject writes under frozen output directories; normal pipeline execution no
  longer generates or overwrites raw inputs.
- Carry confirmed aliases through graph, domain features, sequence analysis,
  anomaly provenance and fusion. Preserve uncertain identity status and frozen
  columns. Read retained source duration/byte aliases instead of silently using
  zero. Empty feature frames keep their schema.
- Enable the persistent graph's documented SQLite WAL mode with FULL durability.
- Repair the workspace Set import and sandbox enum annotation; retain the Torch
  version bound required by the installed PyG API.
- Disable the unauthenticated legacy research API by default. Explicit demo mode
  labels outputs; Node binds loopback. Remove random external identity telemetry.
- Replace invented risk/provenance/benchmark/translation fallbacks with existing
  engine results or explicit unavailable errors. LDRM list GET does not create a
  request; decision reads filter by case.
- Bound local model output, normalize timeout handling, clear stale tool cache,
  reject absent/unknown scope and keep unsupported model prose out of authoritative
  orchestrator answers. No independent semantic verifier is claimed.

Files changed are indexed in the manifest/source inventory. These repairs preserve
frozen evidence IDs and analytical methods while correcting integration and unsafe
fallback behavior. The API safety changes require explicit client handling,
described in COMPATIBILITY.md.

## Actual execution evidence

The initial full suite intentionally used an unreachable Ollama URL: **849 passed,
20 failed, 734 warnings, 283.73 seconds**. Nineteen failures depended on a live local
model; one was the 10k persistent graph benchmark (73.30 seconds against a 30-second
limit). These failures are retained, not described as a successful baseline.

After enabling WAL, the existing graph benchmark passed: **26.17 seconds for the
measured 10k event loop, 382.1 events/second**; complete targeted pytest took 27.12
seconds. This single-host observation is not a universal performance guarantee.
The assertion and synchronous FULL durability were not weakened.

The first complete live-model run passed **869 tests, 736 warnings in 547.39 seconds**
using local `qwen3-fast:8b`. This run preceded the final confirmed-alias repair and
foundation suite, so the final regression result is reported separately.

The final source has 19 dedicated foundation regression tests covering immutable
outputs, exact contracts, original-row provenance, API failure behavior, empty
requests, scoped decisions, model unavailability, unsupported prose, uncertain
identities, confirmed aliases, WAL durability and a fresh full pipeline. Existing
unit, integration, adversarial and regression suites are retained. Node has three
passing demo-boundary tests. Logs and JUnit results are retained under
`scratch/foundation/`, with portable result copies in this directory.

## Fresh four-domain benchmark and traceability

The generated CDR, IPDR, BANK and SOCIAL scenario used new raw/output directories:
**9 accepted rows, 4 rejected rows, 7 resolved entities, 71 baseline records,
7 anomaly records and 7 findings**. No motif or DTW match was observed in this small
scenario. Every finding resolves to canonical events and independently rehashed
original synthetic source rows. All feature references resolve. Timelines are
ordered by timestamp and event ID. Exact results are in `scenario_benchmark.json`.

| Stage | Observed seconds |
|---|---:|
| M01–M03 ingestion/resolution | 0.6092 |
| M04–M07 graph/domain features | 0.0380 |
| M08–M11 baseline/anomaly/sequence/fusion | 1.0132 |
| M12–M13 provenance/timeline verification | 0.0773 |

Process peak RSS was **339,804 KiB**. This excludes Ollama and is a single small
synthetic run, not a 12 GB laptop stress test. The original frozen sample and fresh
scenario are different datasets and are not claimed to produce identical scores.

The handcrafted investigation fixture separately exercises M10–M14, conflicts and
human review. Its pseudo source locations and hand-authored scores do not establish
original-file provenance. Valid, ambiguous, unknown, insufficient-evidence,
contradictory and foreign-case copilot paths are covered by the existing M14 and
identity-safety suites plus the new foundation tests.

## Security, integration and persistence decision

Read [known limitations](KNOWN_LIMITATIONS.md) before enabling the research demo.
The legacy API has mock actors, illustrative displays and incomplete isolation;
frontend HTML sinks and separate model narrative paths remain unsafe for untrusted
operational evidence. Workspace memory/JSONL is not production-grade durable case
storage. The authenticated LDRM subsystem is distinct from its legacy demo wrapper.
No external provider dispatch was performed. These are documented blockers to
production, not concealed as tested capabilities.

The API inventory records 63 documented legacy HTTP operations across 53 paths and
68 relative operations in the separate authenticated LDRM router. Static handlers
produce existing duplicate OpenAPI operation-ID warnings. Frontend HTTP integration
and Node boundary checks were run; browser interaction was not tested.

## Reproduction and continuation

Use `environment.lock.txt` and `local_runtime.json` for exact observed dependencies
and local model digest. The environment uses Python 3.13.18 and Torch CPU 2.15;
uvicorn was installed from the existing requirements during validation. No paid
service or new framework was introduced. See COMPATIBILITY.md for the isolated
runner and read-only audit commands. Full tests run in disposable repository copies
because historical tests may mutate fixture state.

This gate evaluates readiness for controlled incremental expansion only. Real
investigations require the documented production blockers to be resolved and
human approval for sensitive actions. M15 remains untouched.
