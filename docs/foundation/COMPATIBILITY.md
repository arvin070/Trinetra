# DFAP foundation compatibility contracts

Reviewed 2026-12-20, Asia/Kolkata. Architectural M01–M14 retain the `dfap` namespace;
work-package M1/M3/M4 naming in historical documents is unchanged.

## Frozen evidence

`output/frozen_baseline_manifest.json` remains authoritative for the eight existing
Parquet artifacts. Do not rewrite it to accommodate an implementation change.
`manifest.json` records exact Arrow schemas, column order, nullability, row counts
and hashes, plus source inventory and dependency versions. Existing canonical
UUIDs, evidence row hashing and finding identifiers remain unchanged. Original
raw source files are checked independently of embedded event attributes.

Writers now reject output directories containing a frozen manifest, including
children of such directories. Run new experiments in a new output directory.
`main.py --mode pipeline` no longer generates or overwrites raw source files;
use the explicit generation command for synthetic inputs.

Entity resolution retains one row per canonical entity. Newly generated CONFIRMED
clusters include their aliases in the existing JSON evidence field. Consumers
accept historical rows without that field and never expand POSSIBLE matches.
This repairs dropped cross-domain events without changing the Parquet schema or
relabeling uncertain identities as confirmed. Domain features are selected by
event domain rather than the representative entity's type. M3 sequences and
fusion resolve confirmed aliases; original event actor/target fields are retained.

Feature evidence references resolve to event IDs; finding references resolve to
provenance hashes. These are different namespaces. Time ordering is stable by
(timestamp, event_id). Existing graph inclusive boundaries and workspace
half-open boundaries retain their respective documented semantics.

## Intentional safety changes to the research API

The legacy FastAPI application defaults to HTTP 503 for `/api/v1/*`, except health.
`DFAP_DEMO_MODE=true` explicitly enables it for isolated synthetic demonstrations.
Responses carry `X-DFAP-Evidence-Mode: SYNTHETIC_DEMO` and `Cache-Control: no-store`.
This switch is **not authentication or case isolation**. Do not enable it on an
externally reachable service or with real case material. CORS credentials are
disabled; origins require `DFAP_ALLOWED_ORIGINS`. The Node demo binds loopback.
The separately injected TRINETRA M01 application factory is unchanged.

Risk uses existing ranked findings and returns unavailable when none exist.
Graph benchmark and translation errors return 503 instead of invented values.
Benchmark results are explicitly synthetic evaluation metrics, not predictions
about a case. LDRM list GET no longer manufactures requests. Provenance output
contains registered evidence metadata and explicitly disclaims independent raw
source verification by that endpoint. Decision log reads filter by case ID.
Clients must handle unavailable/empty responses and these explicit status fields.

M14 retains the closed deterministic tool registry. Unknown or absent scope returns
UNAVAILABLE with no evidence or claims. Tool cache resets between investigations.
Free-form model prose is not an authoritative answer: returned summaries come
from successful deterministic tools. Model output is bounded to 512 tokens by
default; timeout becomes an explicit unavailable error. Human review remains
required for unsupported/conflicting information. This is not an independent
semantic claim verifier and does not validate guilt or legal admissibility.

Persistent graph SQLite now uses the documented WAL mode with synchronous FULL;
no durability reduction or relaxed performance assertion was introduced.

## Regression execution

Use the recorded Python environment; do not replace dependencies during a run.
The lock file records this host, not a cross-platform compatibility promise.

```bash
venv/bin/python -m scripts.foundation_audit --report scratch/foundation/read-only.json
venv/bin/python -m scripts.foundation_audit --scenario scratch/foundation/new-scenario --report scratch/foundation/new-scenario.json
venv/bin/python -m scripts.run_foundation_gate --destination scratch/foundation/new-gate --ollama-model qwen3-fast:8b
```

Each destination must be new. The gate copies the repository and runs all Python
and Node tests there; potentially mutating historical tests never touch the
original frozen artifacts. Ollama must already serve the specified local model.
Set `--ollama-url http://127.0.0.1:59999` only for an intentional unavailable-model
exercise; the historical integration suite expects a live model and will fail.
