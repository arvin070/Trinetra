# TRINETRA standard agent interface

Code: `dfap/trinetra/orchestration/agent.py`, `contracts.py`. Schema version `trinetra.orchestration.v1`.

## Lifecycle

```mermaid
sequenceDiagram
  participant R as AgentCatalog
  participant E as OrchestrationEngine
  participant A as InvestigationAgent
  R->>A: initialize(config)  (validated ConfigModel; persisted, admin-only)
  R->>A: health() -> HealthReport
  E->>E: claim task, re-authorize principal, build ExecutionContext
  E->>A: validate_input(payload) -> InputModel
  E->>A: execute(context, data) -> AgentOutput
  E->>A: validate_output(context, output)  (identity, case scope, grounding)
  E->>A: cleanup(context)  (always)
  E-->>A: context.cancel.cancel()  (timeout / workflow cancelled; cooperative)
```

## AgentSpec (declaration)

| Field | Meaning |
|---|---|
| `agent_id` | Unique id, `UPPER-KEBAB` (e.g. `A12-DIGITAL-FOOTPRINT-FUSION`) |
| `name`, `version`, `description` | Descriptive name, implementation version, purpose |
| `capabilities` | Capabilities it provides (`UPPER_SNAKE_CASE`) |
| `pending_capabilities` | Declared but not implemented; never selected |
| `depends_on` | Capabilities whose output it consumes (validated against the registry; cycles rejected) |
| `input_schema`, `output_schema` | JSON Schemas generated from the pydantic models |
| `resources` | `permission` the requester must hold on the case, `max_seconds`, `reads_evidence`, `writes` (`NONE`, `VERSIONED_ANALYSIS`, `DRAFT_LEGAL_REQUEST`), `uses_model`, `external_transmission` (must be false) |
| `availability` | `OPERATIONAL` or `PENDING_IMPLEMENTATION` (with `unavailable_reason`) |
| `legacy_implementation`, `target_module` | The DFAP code it adapts or will adapt, and the module that will implement it |
| `test_only` | True only for test doubles; production composition never registers one |

## ExecutionContext (built by the orchestrator, never by the agent)

`case_id`, `workflow_id`, `task_id`, `principal_id`, `is_human`, `correlation_id`, `deadline`, the
re-authorized host `user`, a `cancel` token, `progress(fraction, note)` and `record_access(evidence_ids)`.
`models` is set only when the spec declares `uses_model`. There is no registry or engine handle, so
an agent cannot invoke agents or start workflows.

## AgentInput

`case_id`, `workflow_id`, `task_id`, `objective`, `parameters` (step + allow-listed workflow
parameters), `upstream` (for every completed ancestor capability: `agent_id`, `status`, `summary`,
`artifacts`, and up to 200 finding stubs), `context_version`. Raw evidence is never placed in the
input; agents read the case store through their own authorized service.

## AgentOutput

| Field | Meaning |
|---|---|
| `agent_id`, `agent_version`, `case_id` | Must equal the executing agent and task |
| `status` | `COMPLETED` or `FAILED` (an agent-reported failure, e.g. integrity failure) |
| `summary` | Small structured summary |
| `findings[]` | `finding_id`, `kind`, `statement`, `status` (OBSERVED, VERIFIED, INFERRED, UNCERTAIN, CONTRADICTED, ABSTAINED), `evidence_refs[]` (case, evidence, record, row SHA-256, field, artifact), `confidence` (must name its `method`), `review_required`, `explanation` |
| `artifacts` | Versioned references (e.g. `fusion_run_version`, `er_run_version`, LDRM draft ids) |
| `explanation`, `confidence`, `limitations[]` | Reasoning summary, overall confidence/calibration block, stated limitations |
| `errors[]` | `code`, `message`, `retryable` |
| `approval_requests[]` | `kind`, `subject`, `reason`, `evidence_refs`, `blocking` |
| `evidence_accessed[]`, `metadata` | Evidence ids read; execution metadata |

Validation (`validate_agent_output`): wrong identity or case raises; any evidence reference outside
the case raises; a finding without evidence is downgraded to ABSTAINED with its confidence removed
and a limitation recorded. Confidence values are never invented by the orchestrator.

## Writing a new agent

```python
class TimelineReconstructionAgent(InvestigationAgent):
    spec = AgentSpec(agent_id="A11-TIMELINE-RECONSTRUCTION", name="Timeline Reconstruction Agent",
                     version="trinetra.timeline.v1", capabilities=["TIMELINE_RECONSTRUCTION"],
                     depends_on=["DIGITAL_FOOTPRINT_FUSION"],
                     description="Chronological reconstruction with ordering basis and uncertainty.")

    def __init__(self, engine):
        super().__init__()
        self.engine = engine

    def execute(self, context, data):
        records = self.engine.case_records(context.case_id)      # authorized internal read
        context.record_access({r["evidence_id"] for r in records})
        ...
        return self.output(context, status="COMPLETED", findings=[...], explanation="...")
```

Register it in `build_orchestration` with `catalog.register(...)` and delete its entry from
`PENDING_AGENTS`; a real registration also replaces a pending placeholder automatically.
Workflows that name its capability start using it without changes.
