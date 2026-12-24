# TRINETRA investigation workflows

Code: `dfap/trinetra/orchestration/workflows.py`. Planning is deterministic. Edges follow data
dependencies, so steps that read the same records but not each other's output run in parallel.
Steps are AGENT, PRECONDITION (engine: processed evidence exists, optionally of one domain) or
IMPACT_ANALYSIS (engine: decides which dependents new evidence affects).

Legend: solid = operational today; dashed = capability pending implementation (the step is BLOCKED
if required, SKIPPED if optional).

## A. STANDARD_INVESTIGATION

```mermaid
flowchart TD
  I[evidence_ingestion<br/>PRECONDITION] --> V[integrity_validation<br/>A08]
  V --> F[footprint_fusion<br/>A12]
  F --> R[entity_resolution<br/>A03]
  F --> L[link_analysis]:::p
  R --> L
  L --> B[behaviour_analysis]:::p --> N[anomaly_detection]:::p
  F --> T[timeline_reconstruction]:::p
  R --> T
  N --> FV[findings_verification]:::p
  T --> FV
  FV --> RP[forensic_reporting<br/>approval: FINAL_REPORT]:::p
  classDef p stroke-dasharray: 5 5
```

Today it runs ingestion check → integrity verification → fusion → entity resolution, then ends
**BLOCKED**. Since Module 05, ER consumes fusion's reviewed decisions, so it follows fusion. The
summary lists every unavailable capability with its reason.

## B. FINANCIAL_EVIDENCE_ANALYSIS

```mermaid
flowchart TD
  P[financial_evidence<br/>PRECONDITION domain=FINANCIAL] --> V[integrity_validation<br/>A08]
  V --> F[data_fusion<br/>A12]
  F --> R[entity_resolution<br/>A03]
  F --> L[relationship_analysis]:::p
  R --> L
  L --> N[anomaly_detection]:::p --> EV[evidence_verification<br/>FINDINGS_VERIFICATION]:::p
  classDef p stroke-dasharray: 5 5
```

BLOCKED (not run) if the case has no processed FINANCIAL evidence.

## C. EVIDENCE_GAP_RESOLUTION

```mermaid
flowchart TD
  P[investigation_findings<br/>PRECONDITION] --> G[gap_identification<br/>optional]:::p
  G --> D[ldra_draft<br/>A07: DRAFT only<br/>approval: LEGAL_DATA_REQUEST]
  D --> H((designated approver<br/>not the initiator))
  H --> M[[manual issuance in LDRM<br/>outside TRINETRA]]
  classDef p stroke-dasharray: 5 5
```

While gap identification is pending, investigators supply gaps in `parameters.gaps`:
`target_type`, `target_value`, `dataset_type`, `provider_id`, `start_time`, `end_time` (timezone
required), `justification`, `requested_categories`. Without gaps the LDRA step fails ("nothing to
draft"). Approval completes the workflow as `COMPLETED_WITH_LIMITATIONS`. The LDRM request stays
**DRAFT**: legal review, authorization, signing and dispatch are done by people in LDRM.

## D. INCREMENTAL_EVIDENCE_ANALYSIS

```mermaid
flowchart TD
  P[additional_evidence<br/>PRECONDITION: new evidence scope] --> V[evidence_validation<br/>A08 on new evidence only]
  V --> F[incremental_fusion<br/>A12: new version + delta]
  F --> X[impact_analysis<br/>engine]
  X --> R[entity_resolution<br/>A03]
  X --> L[link_analysis<br/>optional]:::p
  R --> L
  X --> T[timeline_reconstruction<br/>optional]:::p
  classDef p stroke-dasharray: 5 5
```

* **Scope:** `parameters.evidence_ids`, or the processed evidence received since the latest earlier workflow whose fusion step completed. An empty scope is BLOCKED rather than reported as a re-analysis.
* **Impact analysis:** if the fusion delta is empty or the run is unchanged, every dependent is SKIPPED with `NOT_AFFECTED`. Otherwise dependents re-run, and `affected_findings` lists the changed correlation and footprint ids.
* **Results:** the shared context is updated with the new run versions.

## Outcomes

| Workflow status | When |
|---|---|
| COMPLETED (`outcome=COMPLETED`) | Every step completed or was skipped as not affected |
| COMPLETED (`outcome=COMPLETED_WITH_LIMITATIONS`) | All required steps completed; an optional step did not run (unavailable, failed or blocked) |
| WAITING_FOR_APPROVAL | A blocking approval is pending and nothing else can run |
| BLOCKED | A required step is blocked: capability unavailable, permission missing, approval rejected or expired, precondition unmet, or a dependency failed |
| FAILED | A required step failed after its retry policy |
| CANCELLED | Cancelled by a human case member |

## Custom workflows

```python
orchestration.library.add(WorkflowDefinition(name="QUICK_FUSION", version="1", description="...",
    steps=[StepDefinition(step_id="evidence", capability="EVIDENCE_INVENTORY", kind="PRECONDITION"),
           StepDefinition(step_id="verify", capability="EVIDENCE_INTEGRITY_VERIFICATION", depends_on=["evidence"]),
           StepDefinition(step_id="fuse", capability="DIGITAL_FOOTPRINT_FUSION", depends_on=["verify"],
                          approval="DISPUTED_EVIDENCE_INTERPRETATION", max_attempts=2, timeout_seconds=120)]))
```

`add` validates the DAG: unique ids, known dependencies, no self-loops, no cycles, and the step cap.
