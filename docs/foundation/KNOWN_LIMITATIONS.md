# Foundation limitations and release restrictions

The acceptance scope is an isolated, synthetic research workflow. These findings
are explicit release blockers for real-evidence or multi-user deployment.

| Severity | Observed issue | Current containment / required expansion work |
|---|---|---|
| Critical | Legacy workspace API assumes mock identities, seeds synthetic fixtures, lacks consistent authorization/case isolation | Disabled by default. Explicit demo mode only. Implement trusted host identity and per-operation case policy before any real evidence |
| Critical | Some legacy dashboard, graph, temporal and conflict displays contain illustrative/static values | Persistent demo label and explicit API opt-in. Do not treat these routes as analytical evidence; replace and verify before operational use |
| Critical | Separate narrative/regional-language generation validates reference membership but does not independently prove semantic claims | Human review; M14 authoritative answer excludes raw model prose. Independent verifier is future work, not implemented here |
| High | Orchestrator context resolution takes the first recognized identifier/case and does not universally validate consistency of separately supplied valid case/entity/finding IDs | Existing copilot case checks are stronger but do not establish a universal boundary. Demo-only; require explicit unique scope and per-tool membership authorization before operational use |
| High | Frontend interpolates backend/model content with innerHTML | Local synthetic use only; escaping/safe DOM rendering and browser security tests required before untrusted material |
| High | Workspace cases largely in memory; decision JSONL lacks multi-writer locking and tamper-resistant transactional storage | No durable production case-memory claim; preserve separate existing LDRM SQLite/audit interfaces |
| High | Legacy LDRM wrapper uses fixed demonstration actors and mock approval flows | Default API disabled. No actual provider dispatch or production authorization tested; use authenticated subsystem with explicit human approvals |
| High | CLI/legacy ingestion accepts local filesystem directories; saved ML artifacts use pickle-style loading | Trusted local operator and generated artifacts only; secure admission, path policy and safe model registry required for production |
| Medium | Model availability, CPU/GPU memory pressure and generation latency affect live tests | Local model/version/digest recorded; bounded generation and explicit unavailable handling. Laptop RTX 3050/12 GB suitability not established |
| Medium | Saved sklearn artifact version differs from installed sklearn; deprecation/convergence warnings exist | Warnings retained in test log; passing functional tests do not establish cross-version model equivalence |
| Medium | Fresh scenario is small and has no motif matches | Existing motif/DTW synthetic suites test those algorithms separately; no real-world detection accuracy or false-positive claims |
| Low | OpenAPI static GET/HEAD handlers produce duplicate operation-ID warnings | API inventory preserves methods; generated client tooling should exclude static handlers or assign unique IDs in a future patch |

Two provenance layers must not be conflated. WP4 checks canonical/ledger lineage;
this gate additionally recomputes hashes from original raw source files. The
investigation workspace's registered-evidence DAG and self-hash checks establish
internal consistency, not independently authenticated source acquisition.
The handcrafted four-domain workspace fixture has pseudo source locations and
scores. Its copilot/conflict tests are fixture integration tests. Only the fresh
M01–M13 scenario is reported as a complete raw-input pipeline execution.

The original frozen dataset has 13 events, 12 resolved entities and 12 findings;
all entity rows are CONFIRMED. POSSIBLE/ambiguous identity behavior is established
by separate synthetic tests, not by claiming those cases exist in frozen data.
Scores remain observed outputs of existing algorithms, and conclusions remain
inferred, uncertain or contradicted according to their existing contracts. No
score establishes intent, guilt, identity certainty or legal admissibility.

No provider network action, paid API, production deployment, real-evidence
collection, browser interaction test, 12 GB stress test or GPU benchmark was
performed. No M15 module or 23-agent implementation was added.

Some legacy tool summaries and suggested actions also retain fixture-oriented wording.
Excluding raw model prose does not make every existing tool summary independently
verified. Treat `audit_verifiable` as an internal trace-completeness indicator, not
a certification of factual correctness, source authenticity or authorization.
