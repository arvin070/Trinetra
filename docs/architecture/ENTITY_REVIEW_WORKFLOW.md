# Entity conflict detection and review workflow (Module 05)

## Conflicts detected (`run.conflicts[]`, `GET …/entity-resolution/conflicts`)

| Kind | Meaning |
|---|---|
| `INCOMPATIBLE_ATTRIBUTES` | disagreeing names inside one entity (only possible through an investigator merge) |
| `SHARED_IDENTIFIER` | one identifier used by several entities at overlapping times |
| `REASSIGNED_IDENTIFIER` | one identifier used by different names in non-overlapping periods (possible reassignment) |
| `CONFLICTING_OWNERSHIP` | the identifier's ownership is not established (with either of the two above) |
| `CONTRADICTORY_TIMESTAMPS` | non-overlapping usage periods by different names |
| `DUPLICATE_PROFILE_CANDIDATES` | several person entities with one canonical name, not merged without evidence |
| `WEAK_EVIDENCE_ONLY` | candidate pairs supported only by weak evidence (IP only, partial name only) |
| `POTENTIAL_INCORRECT_MERGE` | an entity of more than two mentions held together by a link with posterior < 0.99 |
| `TRANSITIVE_MERGE_REFUSED` | a merge that would have joined disagreeing members transitively |
| `CONSTRAINT_CONFLICT` | an investigator merge that conflicts with a later split |
| `DISPUTED_ASSOCIATION` | an investigator disputed the entity or part of it |
| `FUSION_ATTRIBUTION_CONFLICT` | fusion (M03) found the identifier attributed to dissimilar names |

## Review queue and review tasks

The review queue (`run.review_queue[]`) is recomputed every run. It holds one item per
(kind, entity pair), with every supporting mention pair listed:
* `POSSIBLE_MATCH`;
* `SHARED_IDENTIFIER_CONFLICT` (blocking) and `SHARED_INFRASTRUCTURE`;
* `POSSIBLE_SAME_IDENTIFIER`;
* `CONSTRAINT_CONFLICT`.

Review ids are deterministic (`ERR-…`).

Review tasks (`trinetra_er_review_tasks`) persist across runs:

```mermaid
stateDiagram-v2
  [*] --> OPEN: item appears
  OPEN --> RESOLVED: a decision cites the review_id (first run that sees it)
  RESOLVED --> REOPENED: the item's feature digest changes after the decision
  REOPENED --> RESOLVED: a newer decision cites it
  OPEN --> OBSOLETE: the item disappears
  RESOLVED --> OBSOLETE: the item disappears
  REOPENED --> OBSOLETE: the item disappears
```

Investigator decisions are never silently overridden:
* A reviewed pair keeps the investigator's outcome (`rule = INVESTIGATOR_DECISION`), and the algorithm's current view is kept beside it (`algorithm_outcome`).
* When new evidence changes the picture, the task is reopened for a reviewer. The decision is not reversed.

## Investigator operations (`POST /cases/{case_id}/entity-resolution/review`)

| Action | Effect on the next run | Stored in |
|---|---|---|
| `ACCEPT` (two entities, or `review_id`) | must-link → `VERIFIED_ASSOCIATION`, entity `INVESTIGATOR_VERIFIED`, `relationships.verified` | `trinetra_er_review_actions` |
| `REJECT` | cannot-link → `REJECTED_MATCH`, never auto-merged | review actions |
| `REQUEST_EVIDENCE` | listed in `run.evidence_requests`; an optional `gap` in the LDRA format can be passed to the M04 `EVIDENCE_GAP_RESOLUTION` workflow | review actions |
| `MERGE` (same type) | must-links for all members (also `POST …/entities/merge`) | `trinetra_er_operations` |
| `SPLIT` (subset of one entity's mentions) | cannot-links between moved and remaining members (also `POST …/entities/split`) | operations |
| `CORRECT_ATTRIBUTE` (`canonical_name` only; needs supporting evidence from the entity's own records; protected traits refused) | canonical name overridden, `name_rule = INVESTIGATOR_CORRECTION` | review actions |
| `DISPUTE` (one entity, optionally some mentions) | entity `DISPUTED`, `relationships.disputed`, `DISPUTED_ASSOCIATION` conflict | review actions |
| `UNDO` (a MERGE or SPLIT) | the operation stops applying; entity ids are restored through lineage | operations |

Every decision records:
* the authenticated reviewer (human only), the case and the reviewed entity ids;
* the decision and its payload;
* supporting evidence references (validated to belong to the reviewed entities) and the explanation;
* the timestamp, the previous run version, and the updated run version that first applied it (`trinetra_er_action_applications`);
* an LDRM HMAC audit event (`ENTITY_MERGE`, `ENTITY_REVIEW_ACCEPT`, …).

Decisions are append-only (SQLite triggers).

## Integration with Module 04 approvals

* When the agent runs in a workflow, ambiguous matches become non-blocking `AMBIGUOUS_ENTITY_MERGE` approval requests, so the investigation continues with the ambiguity preserved.
* **Approve:** the engine records an ER `MERGE` as the approver's own operation.
* **Reject:** it records an ER `REJECT` decision. Both apply on the next resolution run.
* Conflicts appear as CONTRADICTED findings in the workflow results and the shared context.
