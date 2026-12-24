# AI Investigation Assistant (Module 14)

The Investigation Assistant (id `A25-INVESTIGATION-ASSISTANT`, version `trinetra.assistant.v1`) is a
case-scoped, evidence-grounded conversational assistant in the Investigation Command Centre. It is
**decision support only**: it restates stored case evidence and analysis results with references. It
does not determine guilt, and it does not approve, issue or send legal requests.

Code: `dfap/trinetra/assistant/` · Migration: `015_assistant.sql` · Tests: `tests/test_trinetra_assistant.py` ·
GUI: `frontend/command-centre/js/pages/assistant.mjs` · Related: [RAG_PIPELINE.md](RAG_PIPELINE.md),
[../security/AI_ASSISTANT_SECURITY.md](../security/AI_ASSISTANT_SECURITY.md),
[../testing/M14_EVALUATION_REPORT.md](../testing/M14_EVALUATION_REPORT.md).

## M14.01 Architecture audit (what was reused)

| Existing piece | Module | How M14 uses it |
|---|---|---|
| `ModelGateway`, `ModelProvider`, `build_prompt`, `scan_for_injection` | M04 | Only path to a language model. Evidence goes in as untrusted data inside a random boundary. Responses must be JSON, match the schema and cite only supplied ids. Unapproved external providers are refused and audited. |
| `AgentCatalog.select` | M04 | Each tool names the capability whose agent produced its data. A tool whose agent is disabled, unhealthy or missing is not run. |
| `agent_outputs` + `aggregate` | M12 | Hash-checked latest agent findings, with duplicates removed, verification annotations folded in and conflicts found. These are indexed. |
| `CitationEngine`, `identifier_tokens`, `record_tokens` | M12 | Every claim is grounded. A reference must exist in the case and its evidence must pass integrity verification. Identifiers in a claim must occur in the cited records. |
| `FORBIDDEN`, `HEDGES` | M12 | Model sentences must avoid conclusive or accusatory wording, and hypotheses must be hedged. |
| `EvidenceVerificationService._check_ref` | M11 | Fresh integrity verification behind every citation. |
| Graph, timeline, anomaly, behaviour, LDRA, reporting services | M06–M12 | Called with the user's own credential, so each service's case checks still apply. |
| `CaseGuard`, `AccessPolicy`, HMAC audit journal | M01/M02 | Case access, permissions and audit. |
| Legacy DFAP copilot (`dfap/investigation/agentic_orchestrator.py`, `/workspace/copilot/investigate`) | DFAP | Kept unchanged for backward compatibility. It runs on the legacy DFAP backend and needs Ollama; the TRINETRA assistant is separate and works without a model. |

The assistant is deliberately **not registered as an executable workflow agent**. A workflow agent's
output is stored as case findings and flows into reports, and conversational output must never become a
finding.

## Components

```
question ─► security.screen ─► CaseIndex.ensure ─► QueryEngine
                                    │                 ├─ classify intents (rules)
                                    │                 ├─ find_entities (graph labels, fuzzy names, follow-up focus)
                                    │                 ├─ ToolRunner.run(tool, validated args)  ─► M04 registry + permission check
                                    │                 ├─ ground claims (M12 CitationEngine, M11 integrity)
                                    │                 ├─ contradictions / insufficient evidence
                                    │                 └─ optional model wording (M04 gateway) ─► per-sentence validation
                                    ▼
                         ConversationStore (case + owner scoped, hash-chained) ─► audit (metadata only)
```

| File | Responsibility |
|---|---|
| `index.py` | Case chunk index, freshness fingerprint, hybrid retrieval, isolation re-checks (see RAG_PIPELINE.md). |
| `engine.py` | Intent classification, tool plan per intent, grounding, contradictions, insufficient evidence, deterministic summary, model-assisted wording. |
| `tools.py` | The 17 approved tools: argument models, permissions, registry capabilities, consequential flag. |
| `security.py` | Question screening, decline texts, output sanitizing, claim validation, masking. |
| `conversations.py` | Conversations and messages, hash chain, follow-up focus, retention and legal hold. |
| `service.py` | Orchestrates a question; status, citations, proposed actions, streaming. |
| `api.py` | REST and SSE routes. |
| `evaluation.py` | Measurable evaluation (M14.12). |

## M14.03 Query types

| Intent | Example | Tools |
|---|---|---|
| CASE_SUMMARY | "Summarize the case" | `case_overview` |
| EVIDENCE_EXPLANATION | "Explain the integrity of the evidence", "Explain record REC-…" | `get_record`, `search_evidence` |
| ENTITY_RELATIONSHIP | "What is the relationship between A and B?" | `graph_path` (two entities), `graph_neighbours` (one), `search_evidence` (none) |
| TRANSACTIONS | "Show transactions involving A" | `transactions` |
| TIMELINE | "Show the timeline for A" | `timeline_events` |
| ANOMALIES / BEHAVIOUR | "Are there any anomalies?" | `anomalies`, `behaviour_findings` |
| EVIDENCE_GAPS | "What evidence gaps exist?" | `evidence_gaps` (proposes `run_gap_analysis` when none exists) |
| LEGAL_STATUS | "What is the status of legal requests?" | `legal_request_status` |
| REPORT_PREPARATION | "Is the case ready for a report?" | `report_status` (readiness checks) |
| CONFLICTS | "Which findings contradict each other?" | `conflicts` |
| DRAFT_LEGAL_REQUEST / GENERATE_REPORT / RUN_GAP_ANALYSIS | "Draft a legal request for the gaps" | proposals only (below) |
| GENERAL | anything else | `search_evidence` |

A question can match several intents, and each matched intent runs. Entities named in the question are
matched against the case knowledge graph: exact labels, digits of phone numbers, accounts and IP
addresses, and trigram similarity of at least 0.72 for misspelt names. In a conversation, a follow-up
with a pronoun ("their timeline") reuses the previous answer's entities.

## M14.04 Graph integration

Only two bounded graph operations are exposed:

* `graph_neighbours`: depth 1–2, at most 100 nodes;
* `graph_path`: at most 4 relationships.

Both default to OBSERVED/VERIFIED edges. If no observed path exists, the path search is retried with
INFERRED edges, and every link in such a path is reported as a hypothesis.

The answer explains whether the two entities are directly associated or only indirectly, through
intermediate entities. It also states that an indirect association is not evidence of a relationship.
Every edge claim cites the edge's evidence records. Identifier attributions that come only from entity
resolution are reported as inferred.

There is no query language, raw SQL or Cypher tool. IDs must match `ENT-[A-F0-9]{8,40}`.

## M14.05 Tools, registry and approvals

| Tool | Permission | Capability (agent) | Consequential |
|---|---|---|---|
| case_overview, search_evidence, get_record, conflicts | VERIFY_EVIDENCE | — | no |
| find_entities, graph_neighbours, graph_path | VERIFY_EVIDENCE | LINK_ANALYSIS (A04) | no |
| transactions | VERIFY_EVIDENCE | DIGITAL_FOOTPRINT_FUSION (A12) | no |
| timeline_events | VERIFY_EVIDENCE | TIMELINE_RECONSTRUCTION (A11) | no |
| anomalies | VERIFY_EVIDENCE | ANOMALY_DETECTION (A10) | no |
| behaviour_findings | VERIFY_EVIDENCE | BEHAVIOUR_ANALYSIS (A09) | no |
| evidence_gaps | VIEW_REQUEST | EVIDENCE_GAP_IDENTIFICATION (A24) | no |
| legal_request_status | VIEW_REQUEST | LEGAL_REQUEST_DRAFTING (A07) | no |
| report_status | VERIFY_EVIDENCE | FORENSIC_REPORTING (A23) | no |
| draft_legal_request | CREATE_REQUEST | LEGAL_REQUEST_DRAFTING (A07) | **yes** |
| generate_report_draft | VERIFY_EVIDENCE (human) | FORENSIC_REPORTING (A23) | **yes** |
| run_gap_analysis | VERIFY_EVIDENCE | EVIDENCE_GAP_IDENTIFICATION (A24) | **yes** |

Every call goes through these checks in order:

1. The arguments are validated by a strict pydantic model.
2. The tool's agent is looked up in the M04 registry.
3. The caller's permission for the case is re-checked (`guard.require_principal`).

A consequential tool is never run by the assistant. It becomes a stored **proposed action**
(`trinetra_assistant_actions`, 24 h expiry). Only the human who received the proposal can confirm it,
and confirmation runs the existing service as that user. Downstream approvals still apply. For example,
a drafted legal request is `DRAFT` until a designated approver reviews it in the LDRA workflow.

## M14.06 Grounded answers

Each answer contains:

* `summary`
* `claims[]`: each claim has `classification`, `citation_ids`, `evidence_ids`, `source` and a
  `warning` when its source contains instruction-like text
* `citations{}`: from the M12 citation table, with integrity and row digest
* `contradictions[]`
* `insufficient_evidence` and `insufficient_reason`
* `excluded_claims[]`: with the flags that excluded them
* `proposed_actions[]`
* `tool_trace[]`
* `generation`
* `disclaimer`

Claim classes:

* **FACT**: stated by cited records or verified.
* **HYPOTHESIS**: an algorithmic inference (INFERRED/UNCERTAIN).
* **CONFLICT**: contradicted or conflicting findings.
* **GAP**: missing evidence.
* **STATUS**: system state, such as a request status or readiness check.

A FACT, HYPOTHESIS or CONFLICT claim without a verified citation is excluded. If a claim names an
identifier that its cited records do not contain, it is also excluded. If the question names a person,
account or number that does not exist in the case, only evidence that mentions it may answer. Otherwise
the answer says the evidence is insufficient.

## M14.07 Conversations

Conversations belong to one case and one owner. A wrong case, another user or an unknown id all return
404, and the attempt is audited.

Messages are append-only and hash-chained; database triggers forbid editing and deletion.

Retention: `TRINETRA_ASSISTANT_RETENTION_DAYS` (default 30) after the last activity. A purge nulls
message content and keeps the chain entries as tombstones. Cases under an active legal hold are never
purged. The owner can close a conversation, or purge it (`DELETE …?purge=true`).

## M14.08 Model providers

| Mode | Requirement | Behaviour |
|---|---|---|
| Deterministic (default) | none | Full functionality: retrieval, tools, grounding, summaries. |
| Local model | `TRINETRA_LOCAL_MODEL` (Ollama at `TRINETRA_OLLAMA_BASE_URL`) | Words a short summary from the supported claims only. |
| Hosted model | `TRINETRA_HOSTED_MODEL_PROVIDER`, `_URL` (https), `_NAME`, `_API_KEY_ENV` (the *name* of the environment variable that holds the key) **and** the provider name listed in `TRINETRA_APPROVED_EXTERNAL_MODEL_PROVIDERS` | Same as the local model. Without approval, evidence is never sent: the gateway refuses the request, audits `EXTERNAL_MODEL_TRANSMISSION_BLOCKED`, and the answer falls back to deterministic. |
| Embeddings (optional) | `TRINETRA_EMBEDDING_MODEL` (local Ollama `/api/embed` only) | Adds cosine similarity to retrieval. |

`HostedChatProvider` (in `orchestration/models.py`) implements the M04 `ModelProvider` interface for
OpenAI-compatible `/chat/completions` endpoints using only the standard library. The API key is read
at call time and is never stored or logged.

Any model failure falls back to the deterministic answer, and `generation.reason` names it:

* timeout or connection error → `MODEL_UNAVAILABLE`
* invalid JSON or unknown claim ids → `MODEL_RESPONSE_INVALID`
* no valid sentence → `NO_VALID_SENTENCE`
* unapproved external provider → `EXTERNAL_PROVIDER_NOT_APPROVED`

## M14.10 Chat interface

The **Assistant** page (Investigation group) has three columns:

* **Conversations**: the user's conversations in this case.
* **Chat**: an `aria-live` log; a labelled textbox where Enter sends and Shift+Enter adds a line;
  suggested questions; a mode selector (Auto or Deterministic only); and a live status line showing
  each streamed step ("Running tool: graph path", "Checking citations").
* **Source preview**: clicking a citation shows the record, source file, row, integrity status and
  the note that a citation does not prove the statement.

Each answer:

* groups claims by class, with badges;
* lists contradictions;
* shows proposed actions with Confirm and Reject buttons;
* has a "How this answer was produced" section listing intents, mode, provider, excluded claims, index
  version and tool trace.

Users without evidence-read permission, such as legal officers, see masked identifiers and get no
source previews. On narrow screens the layout collapses to one column.

## M14.11 API

All routes are under `/api/trinetra/v1`, need a bearer token and are rate limited per credential.

| Method | Path | Purpose |
|---|---|---|
| GET | `/assistant/providers` | Provider status (no secrets) |
| GET | `/cases/{case}/assistant` | Assistant, index, providers, tools available to the caller, permissions |
| POST | `/cases/{case}/assistant/index` | Rebuild the case index |
| POST/GET | `/cases/{case}/assistant/conversations` | Create / list own conversations |
| GET/DELETE | `/cases/{case}/assistant/conversations/{id}` | Read with integrity check / close (`?purge=true` purges) |
| POST | `/cases/{case}/assistant/conversations/{id}/messages` | Ask (JSON answer) |
| POST | `/cases/{case}/assistant/conversations/{id}/messages/stream` | Ask with server-sent events: `RECEIVED`, `INDEXING`, `INTENTS`, `TOOL_STARTED`, `TOOL_COMPLETED`, `GROUNDING`, `GENERATING`, `ANSWER`, then `answer` (or `error`) |
| POST | `/cases/{case}/assistant/query` and `/query/stream` | Stateless query |
| GET | `/cases/{case}/assistant/citations/{chunk_id}` | Citation with fresh verification and authorized preview |
| GET | `/cases/{case}/assistant/records/{record_id}` | Record citation and preview |
| GET | `/cases/{case}/assistant/actions` | Own proposed actions |
| POST | `/cases/{case}/assistant/actions/{id}` | `{"decision": "CONFIRM" or "REJECT"}` |

`mode` is one of `auto`, `deterministic` or `model`. `create_app(assistant=...)` mounts the routes.
`build_services(command_centre=True)` creates the assistant unless `assistant=False` is passed.

## Configuration added

* `TRINETRA_ASSISTANT_RETENTION_DAYS` (default 30, range 1–3650)
* `TRINETRA_EMBEDDING_MODEL`
* `TRINETRA_HOSTED_MODEL_PROVIDER`
* `TRINETRA_HOSTED_MODEL_URL`
* `TRINETRA_HOSTED_MODEL_NAME`
* `TRINETRA_HOSTED_MODEL_API_KEY_ENV`

No model name, endpoint or key is built in.
