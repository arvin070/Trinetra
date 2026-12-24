# DFAP → TRINETRA migration plan

Principles: additive changes only; every phase ends with the full regression
suite (`venv/bin/python -m pytest tests`) and Node tests; failing tests are
fixed, never deleted; each phase records its results in
[BASELINE_TEST_REPORT.md](BASELINE_TEST_REPORT.md).

## Phase 0 — Foundation and branding (done, 2026-12-22)

* Central configuration (`TRINETRA_*` with `DFAP_*` fallbacks), structured
  logging with redaction, exception hierarchy with HTTP mapping, checksummed
  migrations, case guard, bootstrap composition, agent contracts and registry.
* User-facing branding changed to TRINETRA: frontend title, banner, splash,
  header, i18n titles (en/pa/hi), server log line; legacy API title; dossier
  headings in `case_export.py` and `forensic_case_packet.py`; copilot,
  orchestrator, explainer, regional-language and dataset-registry messages;
  investigation-console banners; `main.py` banners; LDRM demo sender name.
* **Deliberately unchanged:** the `dfap` package and class names, CLI entry
  points, `DFAP_*` environment variables (still honoured), case/entity/finding
  identifiers such as `CASE-DFAP-4DOMAIN-001`, the `DFAP Production Baseline`
  dataset label, research paper harness names, and the PROV agent label
  `DFAP Analytics Engine v1.0` (part of recorded provenance).
* **Compatibility note:** five existing tests asserted brand text and were
  updated to the new strings (not removed): `test_frontend_integration.py`,
  `test_m12_forensic_case_packet.py`, `test_m10_unsupervised_motif_discovery.py`,
  `test_real_data_foundation.py`, `investigation/test_provenance_and_integrity.py`.
  Clients that match these message strings must update them.
* M01 error classes now derive from `TrinetraError` while keeping their
  original bases (`PermissionError`, `ValueError`, `RuntimeError`); error
  bodies now include `error` and `error_id` beside `detail`.

## Phase 1 — Universal evidence ingestion (done)

Engine, common schema, mappings, normalization, quarantine, async jobs, API,
migration 001. New dependency: `openpyxl` (XLSX), declared in `requirements.txt`.
Legacy `/api/v1/ingest` and the WP1 parser stay for the frozen research pipeline.

## Phase 2 — Fusion and entity resolution agents (done)

Agents A12 and A03, migrations 002–003, services and API routes, labeled
synthetic evaluation and benchmark script. Follow-up (2026-12-23): fusion
calibration from investigator decisions (migration 004), run history, labeled
fusion benchmark with held-out calibration.

## Phase 3 — Identity and case authority (next: M15)

1. Implement a production `AuthAdapter` (OIDC/JWT verification against the
   host identity provider) and a persistent `CaseAdapter`; remove the need for
   mock adapters outside demo mode (already enforced by `bootstrap`).
2. Persist admission grants and cross-case authorizations with signatures.
3. Replace the hard-coded warrant in `api_workspace.py` with M26 approvals.

## Phase 4 — Orchestration and verification (M17–M20)

Done 2026-12-23 as program Module 04: orchestrator, registry, workflows, context, events, approvals
and the model gateway (`dfap/trinetra/orchestration/`, migration 005). Remaining in this phase: the
claim verifier (item 3) and migrating the legacy tools (item 2).

1. LLM gateway over `ollama_client.py`: one loaded model, bounded queue,
   timeouts, output limits, prompt-injection boundary (documents are data).
2. Master orchestrator over the `AgentRegistry`; migrate the 16 legacy tools
   from `ClosedDFAPToolRegistry`; remove the duplicate `_tool_adaptive_baseline`.
3. Independent claim verifier resolving every `EvidenceRef` against stored rows.

## Phase 5 — Migrate analytics onto the common schema (M04–M10)

Adapt graph, feature, baseline, anomaly and motif modules to read
`trinetra.evidence.v1` records and fusion/ER outputs, keeping the WP1.1
Parquet path for frozen reproductions. Consolidate the three fusion
implementations behind the A12 agent.

## Phase 6 — Memory, retrieval and multimodal evidence (M21–M25)

## Phase 7 — Unified UI and operations (M29–M30)

Serve the workspace from the TRINETRA API, replace `innerHTML` sinks with safe
DOM rendering, add browser end-to-end tests, move test fixtures out of tracked
`data/`, add CI that runs `pytest tests` and the Node suite.

## Rollback

Every TRINETRA table is new and lives behind its own migration ledger; the
legacy pipeline neither reads nor writes them. Disabling the TRINETRA app (not
mounting `dfap.trinetra.api`) restores previous behaviour. Branding changes
are text-only and can be reverted per file.
