# Entity data model (Module 05)

Typed schemas: `dfap/trinetra/resolution/model.py` (pydantic; `validate_output(run)` checks every
entity, decision, relationship and candidate). Storage: migration `006_entity_resolution_store.sql`.

## Seven separate representations

| # | Representation | Where | Never confused with |
|---|---|---|---|
| 1 | Raw evidence record | `trinetra_records` (M02), referenced as `{case_id, evidence_id, record_id, row_sha256, field}` | Any derived value: the reference is all an entity holds |
| 2 | Observed identifier | identifier units `ID:<TYPE>:<value>` with raw variants, normalization statuses and per-observation refs; normalization engine output `IdentifierObservation` | Identity: `ownership = NOT_ESTABLISHED` |
| 3 | Candidate entity | `candidate_entities[]` (`CND-…`): a merge proposal from an ambiguous match, `status = CANDIDATE_NOT_RESOLVED` | A resolved entity |
| 4 | Resolved entity | `entities[]` (`ENT-…`): `PartyEntity` (PERSON, ORGANIZATION) or `IdentifierEntity` | A verified person: `verification_status` says whether a human verified it |
| 5 | Verified relationship | `relationships.verified[]`: investigator merges/accepts, fusion-review confirmations | Inferred links |
| 6 | Inferred relationship | `relationships.inferred[]`: algorithmic same-entity links (rule, model posterior) | Verified links |
| 7 | Disputed association | `relationships.disputed[]`, and `verification_status = DISPUTED` on the entity | — |

Also: `relationships.observed[]` holds `USES_IDENTIFIER` attributions stated by source records,
`shared_identifiers[]` holds identifiers used by several entities (`SHARED_IDENTIFIER_NOT_SHARED_IDENTITY`),
and `conflicts[]` holds detected conflicts.

## Entity types

`PERSON`, `ORGANIZATION`, `PHONE`, `EMAIL`, `FINANCIAL_ACCOUNT`, `DEVICE` (IMEI, MAC, device id,
hostname), `SIM_IDENTIFIER` (IMSI; ICCID normalizable), `IP_ADDRESS`, `SOCIAL_ACCOUNT`
(platform-qualified handle), `NETWORK_SESSION` (IPDR session ids: entities, never matching evidence),
`ACCOUNT_USERNAME`, and `CASE_IDENTIFIER` (investigator-supplied labels; type and normalizer defined).

## Entity fields

| Field | Person / organization | Identifier |
|---|---|---|
| `entity_id` | `ENT-` + 20 hex; stable across versions through lineage | same |
| `case_id`, `entity_type` | ✓ | ✓ |
| canonical attributes | `canonical_name`, `canonical_attributes {name, name_rule, identifiers}` | `canonical_value`, `canonical_attributes {value, value_rule}` |
| alternative attributes | `alternative_attributes {names, identifiers}`, `name_variants {name: count}` | `alternative_attributes {values, raw_variants}`, `raw_variants {raw: count}` |
| source evidence | `mentions[]` (mention id, name, role, domain, time + evidence ref), `evidence_ids` | `source_refs[]` (evidence ref, role, observed time), `evidence_ids` |
| first / last observed | `first_seen`, `last_seen` | same |
| resolution status | `SINGLE_MENTION`, `RESOLVED`, `CONTRADICTED` | `RESOLVED`, `SHARED_IDENTIFIER` |
| confidence | `confidence {method: MIN_LINK_POSTERIOR \| INVESTIGATOR \| SINGLE_MENTION, min_link_probability, basis}` | `confidence {method: EXACT_NORMALIZED_IDENTIFIER \| INVESTIGATOR}` |
| verification status | `UNVERIFIED`, `INVESTIGATOR_VERIFIED`, `DISPUTED` | `UNVERIFIED`, `INVESTIGATOR_VERIFIED` |
| version | `entity_version` (increments when members, canonical value, status or verification change) | same |
| creation / modification | `created_in_run`, `modified_in_run`, `lineage {change, predecessors}`, `content_digest` | same |
| other | `identifiers[]` (attributed identifier units + who else uses them), `match_links[]`, `contradictions[]`, `disputes[]` | `linked_party_entities`, `usage_patterns`, `ownership = NOT_ESTABLISHED`, `duplicate_records`, `normalization_statuses` |

Lineage `change` values: `CREATED`, `UPDATED`, `MERGED`, `SPLIT_OR_RENAMED`, `UNCHANGED`, and
`RETIRED` (recorded for an id that no longer exists, with its successors).

## Storage (migration 006)

| Table | Content | Integrity |
|---|---|---|
| `trinetra_er_runs` (003) | Immutable JSON of every run | UPDATE refused; SHA-256 checked on read |
| `trinetra_er_operations` (003) | MERGE, SPLIT, UNDO | append-only |
| `trinetra_er_review_actions` | ACCEPT, REJECT, REQUEST_EVIDENCE, CORRECT_ATTRIBUTE, DISPUTE: reviewer, case, entities, payload, supporting evidence, explanation, time, previous run version | append-only, no delete |
| `trinetra_er_action_applications` | the run version that first applied each decision (the updated version) | primary key |
| `trinetra_er_entities` | one row per entity per run version; indexed by type, folded display key, id | primary key (case, version, entity) prevents duplicates |
| `trinetra_er_entity_evidence` | entity → evidence references, indexed by entity and by record | — |
| `trinetra_er_candidates` | every non-trivial pair decision with outcome, rule, weights and features | primary key (case, version, pair) |
| `trinetra_er_lineage` | entity id × run version: version, change, predecessors, digest | append-only, no delete |
| `trinetra_er_review_tasks` | review id, kind, entities, status (OPEN, RESOLVED, REOPENED, OBSOLETE), feature digest, deciding action | primary key |
| `trinetra_er_executions` | mode, status, timings, mentions, rescored and reused pairs, process peak memory | append-only |

Retention: `EntityResolutionService(retention_versions=10)` deletes materialized rows (entities,
evidence, candidates) older than the last N versions. Run JSON, lineage, operations, actions and
executions are never pruned.
