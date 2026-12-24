# Link Analysis Agent (program Module 06)

Agent `A04-LINK-ANALYSIS`, version `trinetra.graph.v1`, capability `LINK_ANALYSIS`,
`depends_on = [ENTITY_RESOLUTION, DIGITAL_FOOTPRINT_FUSION]`, permission `VERIFY_EVIDENCE`.
Code: `dfap/trinetra/orchestration/adapters.py` (`LinkAnalysisAgent`) over
`dfap/trinetra/graph/service.py`. The pending registration from Module 04 is replaced.

```mermaid
flowchart LR
  F[A12 Fusion run] --> L[A04 Link Analysis]
  E[A03 Entity Resolution run] --> L
  L -->|build_for: validated inputs, versioned| G[(graph version n)]
  G --> C[centrality / communities<br/>OBSERVED + VERIFIED only]
  L --> O[AgentOutput: findings, artifacts, limitations]
  O --> X[shared context graph_refs]
  O --> V[GRAPH_UPDATED event]
  O --> D[downstream: Behaviour Analysis, Timeline (pending)]
```

## Execution (M06.08)

1. Reads the upstream `ENTITY_RESOLUTION` artifact's `er_run_version`. The build is refused with `ValidationFailed` if that is no longer the latest ER run, so the graph never mixes stale and fresh inputs.
2. `GraphService.build_for` builds from the hash-verified ER and fusion runs. The build is incremental: unchanged inputs return the existing version, with `unchanged: true` in the summary.
3. Computes centrality (top 10) and communities on OBSERVED and VERIFIED edges.
4. Returns:
   * **findings:**
     * `STRUCTURAL_CENTRALITY`, status INFERRED, confidence method `GRAPH_CENTRALITY`, citing the evidence of incident factual edges;
     * `CONTESTED_NODE`, status CONTRADICTED, review required;
   * **artifacts:** graph version, content hash, ER and fusion run versions, delta counts, statistics, and the graph API link;
   * **limitations:** the interpretation statement and method limitations.
5. The orchestrator publishes `GRAPH_UPDATED`, folds `graph_refs` into the shared context, and applies retries, timeouts and cancellation; the cancellation token is checked between build stages.

When the graph is built directly through the API, the service publishes `GRAPH_UPDATED` itself
(`{graph_version, nodes, edges, delta_counts}`).

Workflows:
* `STANDARD_INVESTIGATION` now runs evidence → integrity → fusion → entity resolution → **link analysis**, and stops BLOCKED at behaviour analysis, which is pending.
* `FINANCIAL_EVIDENCE_ANALYSIS` runs `relationship_analysis` and stops at anomaly detection.

## What the agent never does

* It never treats centrality, community membership, a path, or indirect association as evidence of guilt or involvement.
* It never presents INFERRED or CANDIDATE relationships as facts, or includes them in default analytics.
* It never queries or links across cases.

## Changed M04 tests

Five M04 assertions encoded "Link Analysis is pending". They now expect it to be operational, and
use Behaviour Analysis as the example of a pending agent. No assertion was removed.
