# Timeline Reconstruction Agent (program Module 09)

Agent `A11-TIMELINE-RECONSTRUCTION`, version `trinetra.timeline.v1`, capability `TIMELINE_RECONSTRUCTION`.
It declares `depends_on = [DIGITAL_FOOTPRINT_FUSION, ENTITY_RESOLUTION]` and pins the ER run version
handed to it by the upstream task (a newer ER run fails the task as stale rather than mixing inputs).

Code: `dfap/trinetra/timeline/{model,build,gaps,service,api,synthetic}.py`. Migration: `010_timeline.sql`.

Everything is deterministic. No model or LLM is used: placing records in time, comparing intervals and
pairing identical content are exact operations where a model would add error without adding information.

## 1. Audit (M09.01)

| Existing component | Finding | Decision |
|---|---|---|
| M02 `evidence/normalize.py` `normalize_timestamp` | Parses ISO-8601, epoch and common local formats. Converts naive times in the declared `source_timezone` (else assumed UTC, status `ASSUMED`). Keeps `{original, status, note, source_field}` on every record. Quarantines rows with a missing, invalid or ambiguous timestamp | **Reused as the single parser.** M09 does not parse timestamps a second time; it reads the stored original and the normalized UTC value |
| M02 `trinetra_records.quality.duplicate_of` | Within-source and cross-source exact duplicates are already marked | **Reused**: linked as `M02_WITHIN_SOURCE` / `M02_CROSS_SOURCE` duplicates |
| M02 `trinetra_quarantine` | Rejected rows with reason codes | **Reused**: the source of untimed events and MISSING_TIMESTAMP gaps |
| `dfap/investigation/temporal_sequence.py` `OrderingBasis` | TIMESTAMP, AUTHORITATIVE_SEQUENCE, UNRESOLVED | **Reused** as the ordering vocabulary |
| `dfap/schemas.py` `TemporalSemantics` | OBSERVED_TIMESTAMP, SEQUENCE_ORDER_SURROGATE, UNKNOWN_TIMESTAMP | **Reused** as the per-event semantics |
| `dfap/wp4/timeline.py` `TimelineService` (legacy M13) | Half-open window queries over pandas canonical events for one entity. No time-zone, precision, duplicate or conflict model | **Kept unchanged** (legacy API compatibility). Its "never mutate a timestamp" guarantee is carried over. It is not reused as the engine: it works on WP1 parquet events, which do not exist for TRINETRA records |
| M05 `resolution/core.py` `identifier_unit` | Canonical identifier normalization | **Reused** for content signatures and owner mapping |
| M04 `PENDING_AGENTS`, `COMPLETION_EVENTS` | A11 was pending; TIMELINE_RECONSTRUCTION → TIMELINE_UPDATED was already reserved | A11 is now operational; the reserved event is published |

Verification before starting: full regression **1151 passed** (M01–M08).

## 2. Temporal data model (M09.02)

Each accepted record becomes exactly one event (`TLE-…`, UUID5 of case and record). Its `time` object:

| Field | Meaning |
|---|---|
| `start_utc` | M02's normalized instant (UTC, `Z`) |
| `end_utc` | From `attributes.end_timestamp` or start + duration, when present |
| `earliest_utc`, `latest_utc` | The interval the true instant certainly lies in, after precision and zone uncertainty |
| `precision` | SUBSECOND, SECOND, MINUTE, HOUR or DAY, read from the original text |
| `certainty` | EXACT (offset known, precision ≤ 1 s) or APPROXIMATE. Rows with no usable time are UNKNOWN and kept apart (§4) |
| `original`, `original_field`, `original_offset` | The source text as received, its column, and its explicit offset (`Z`, `+05:30`, `EPOCH_UTC`) |
| `declared_source_timezone`, `zone_basis` | The zone declared at ingestion and how the instant was fixed: EXPLICIT_OFFSET, DECLARED_SOURCE_ZONE or UNDECLARED_ASSUMED_UTC |
| `normalization_status`, `normalization_note` | M02's status and note |
| `semantics`, `ordering_basis` | Reused legacy vocabularies |
| `flags` | TIMEZONE_UNDECLARED, AMBIGUOUS_LOCAL_TIME, NONEXISTENT_LOCAL_TIME, YEAR_ASSUMED, END_BEFORE_START |

Interval rules:

* **Precision:** a DAY-precision local date covers that whole local day; a MINUTE time covers its minute.
* **Undeclared zone:** a naive time read as UTC can be wrong by any real offset, so the interval widens by
  −14 h / +12 h (UTC+14 … UTC−12).
* **DST fold (AMBIGUOUS_LOCAL_TIME):** a local time that occurs twice (clocks going back) spans both instants.
* **DST gap (NONEXISTENT_LOCAL_TIME):** a local time that never occurred (clocks going forward) is told apart
  from a fold by a round-trip check and flagged; M02's conversion is kept.

The original record is never modified; the test suite compares every record before and after a run.

## 3. Construction (M09.03–M09.05)

```mermaid
flowchart LR
  R[(records M02)] --> X[extract: one event per record,<br/>time model, actor, counterparts]
  Q[(quarantine M02)] --> U[untimed events]
  E[(ER run M05)] --> X
  X --> D[duplicates and conflicts]
  D --> C[source clock offsets]
  C --> A[alternative timelines]
  X --> P[partial order:<br/>overlapping intervals]
  X --> G[groups and relations]
  X --> GAP[evidence gaps → LDRA candidates]
  U --> GAP
  D & C & A & P & G & GAP --> V[(immutable version)]
```

* **Extraction (M09.04):** the domain gives the category (COMMUNICATION, FINANCIAL, NETWORK, DEVICE, CASE).
  * The actor is the M07 attribution subject, else the record's ACTOR identifier.
  * Counterparts are mapped to the owning ER person through its unique identifiers. An identifier shared by
    several people stays unmapped.
  * Each event keeps a full evidence reference: case, evidence, record, row SHA-256, source name, pointer and
    record index.
* **Duplicates and conflicts:** events from *different* sources with the same content signature are paired.
  * The signature covers domain, event type and core identifiers: phone, account, IP, email, social handle,
    username. IMEI is left out because not every source carries it.
  * A pair is formed with the nearest match within 26 h.
  * A time difference of 120 s or less makes it SAME_EVENT_TWO_SOURCES.
  * A larger difference makes it CONFLICTING_TIMESTAMP. Both times are kept as alternatives, and the agent
    does not choose one.
* **Source clock offsets:** for each pair of sources, the agent takes the median of the conflict differences.
  * With at least 3 pairs and a spread of 120 s or less, this gives a CLOCK_OFFSET finding.
  * The finding records whether the offset is a multiple of 15 minutes, which is consistent with a
    misdeclared time zone.
  * Conflicts it accounts for carry `explained_by`.
* **Alternative timelines:** a SOURCE_CLOCK_OFFSET_HYPOTHESIS timeline shifts the later source's events by the
  offset. Each unexplained conflict gets a CONFLICTING_SOURCE_TIMES timeline. The primary timeline keeps every
  record at its recorded time.
* **Partial ordering:** events whose uncertainty intervals overlap form unordered groups. A group is
  UNRESOLVED when it contains approximate events. The order inside such a group is not asserted.

## 4. Untimed rows and evidence gaps (M09.07)

Rows that M02 quarantined for a missing, invalid or ambiguous timestamp become `TLU-…` untimed events.
They have certainty UNKNOWN and ordering UNRESOLVED, and they are not placed in the chronology. Their content
is not reconstructed.

| Gap kind | Trigger | Statement offers |
|---|---|---|
| MISSING_TIMESTAMP | Quarantined rows of a source, by reason code | A corrected export |
| TIMEZONE_UNDECLARED | A source with naive times and no declared zone | Re-ingestion with `source_timezone` |
| SOURCE_COVERAGE_GAP | A regular source (records on ≥ 60 % of the days in its span) has no records for max(3 days, 3 × its median gap between record days) | `covered_by_other_sources` lists other sources that do have records in that window |
| ENTITY_OBSERVATION_GAP | An entity with ≥ 20 events in a domain is silent for max(3 days, 3 × its median gap) while the sources that record that entity continue (corrected in M10: a narrowly scoped source about other identifiers no longer counts) | — |

Coverage gaps carry `ldra_candidates` in the shape of M04's `EvidenceGap` contract for Module 10: target type
and value, dataset type, `start_time`/`end_time`, a justification and the requested categories.

They are **candidates, not requests**:

* `provider_id` is `null`.
* The status is `NEEDS_PROVIDER_AND_HUMAN_REVIEW`.
* Nothing is sent to a provider.

Module 10 and a human reviewer must add a provider and approve the request first (mission rule 13). No event
is ever invented to fill a gap.

## 5. Entity association and relationships (M09.06)

* **Entity links:** events are linked to resolved entities (actor and counterparts) in
  `trinetra_timeline_event_entities`, which serves the `entity_id` filter.
* **Groups:** event groups are configurable (`group_by`):
  * `entity_session` (default): a gap of 60 minutes or more starts a new session;
  * `entity_day`;
  * `entity_pair_day`.
  Each group has a content digest. Unchanged groups are reused in the next version.
* **Relations:** a SAME_PARTIES_FOLLOWED_BY relation needs all of the following:
  * the two events involve the same two resolved entities;
  * they come from different domains;
  * the first ends before the second can begin under both uncertainty intervals;
  * the gap is at most 6 hours.
  Every relation states: "Temporal order only: the first is not shown to cause the second."

## 6. Incremental reconstruction and versions (M09.08, M09.11)

* **Inputs:** a run reads the latest ER run (hash-checked), the records with their duplicate marks, and the
  quarantine rows.
* **Unchanged inputs:** identical inputs (same input digest) return the existing version with
  `unchanged: true`.
* **Changed inputs:** a new version is written with its `parent_version` and a `delta`:
  * events added and removed;
  * groups recalculated and groups reused.
  The audit records TIMELINE_VERSION_CREATED, and TIMELINE_UPDATED is published with `timeline_version`,
  `events`, `conflicts` and `gaps`.
* **Revision history:** runs, events and entity links are immutable. SQLite triggers refuse UPDATE and
  DELETE. Every earlier version stays queryable with `?version=`.
* **Parameters:** a run takes optional `parameters` (the keys of `DEFAULTS`). Unknown keys and non-positive
  values return 422.

## 7. Orchestration (M09.09)

A11 runs after footprint fusion and entity resolution in the STANDARD workflow, before findings verification
and forensic reporting (both still pending). In INCREMENTAL_EVIDENCE_ANALYSIS it is optional, and it is
SKIPPED when its inputs are unchanged.

It turns the results into findings:

| Finding kind | Status | Review |
|---|---|---|
| TIMELINE_CLOCK_OFFSET | INFERRED | Required |
| TIMELINE_CONFLICTING_TIMESTAMP | CONTRADICTED | Required unless explained by a clock offset |
| TIMELINE_GAP_<kind> | OBSERVED | Required when the gap has LDRA candidates |
| TIMELINE_SAME_PARTIES_SEQUENCE | OBSERVED | — |

Artifacts: `timeline_version`, `output_sha256`, `er_run_version`, `ldra_gap_candidates` and the API link.
The shared context lists the finding ids under `timeline`.

## 8. Security (M09.11)

* Every read and run requires case membership through `CaseGuard`. Case isolation is tested both ways.
* Event details re-read the source record and verify its row SHA-256. A mismatch raises
  `EvidenceIntegrityError`.
* Exports are audited (TIMELINE_EXPORTED with the content SHA-256) and returned to the authorized caller
  only. The agent transmits nothing externally.

## 9. Demonstration (synthetic, seed 7)

`synthetic.generate()` builds five sources over 21 days:

* operator A CDR: offsets in `Z`; no records on days 10–12;
* operator B CDR: naive times, Asia/Kolkata declared; 8 duplicates of operator A plus 2 conflicts at +3 h 10 min;
* a handset call log: naive times, no zone declared, 6 calls that run 5 h 30 min late;
* a bank statement: Asia/Kolkata; minute- and date-precision rows, plus 2 rows with a missing or unparseable date;
* router IPDR: Europe/London, including 01:30 on 2026-10-25, which occurs twice.

Result of one run (`docs/testing/M09_TEST_REPORT.md` has the full figures):

* **Events:** 289 placed (CDR 241, IPDR 43, FINANCIAL 5): 277 EXACT and 12 APPROXIMATE.
* **Duplicates:** 8 detected.
* **Conflicts:** 8 detected. 6 are explained by one CLOCK_OFFSET finding (+5 h 30 min across 6 pairs,
  spread 0 s, consistent with a time-zone offset); the 2 injected +3 h 10 min conflicts remain unexplained.
* **Alternative timelines:** 3.
* **Untimed rows:** 2, kept apart from the chronology.
* **Gaps:**
  * MISSING_TIMESTAMP (bank);
  * TIMEZONE_UNDECLARED (handset);
  * SOURCE_COVERAGE_GAP (operator A, 2026-10-21 to 2026-10-23), with 5 LDRA candidates.
* **Flags:** AMBIGUOUS_LOCAL_TIME on 1 event.
* **Unordered groups:** 7.
* **Relations:** 2 call-then-transfer relations between the same parties. The generator has 5 such transfers: 2 are date-only and cannot be ordered after the call, and 1 involves a party ER does not link.

## 10. Performance

Timeline run only, after fusion and ER, on one CPU:

| Scenario | Events | Run time | Unchanged re-run |
|---|---|---|---|
| 6 people, 21 days | 289 | 0.024 s | 0.004 s |
| 12 people, 42 days | 1,031 | 0.071 s | 0.018 s |
| 24 people, 60 days | 2,908 | 0.198 s | 0.048 s |

## 11. Limitations

* **Duplicate and conflict pairing needs identical core identifiers.** Records whose content differs between
  sources (a reformatted number the normalizer does not reconcile, or a missing counterpart) are not paired.
* **Undeclared zones make wide intervals.** Events from sources without a declared zone get a 26-hour
  interval, which produces wide unordered groups. The gap statement says so and names the fix (declare the
  zone).
* **Relations need ER links.** A party that ER does not link (for example a beneficiary known only by name)
  does not appear in relations. In the demonstration, one minute-precision call-then-transfer pair is absent for
  this reason.
* **Ingestion rules apply first.** M09 only sees what M02 accepted. M02 quarantines an impossible date such
  as `31/31/2026` as AMBIGUOUS_TIMESTAMP, and it rejects any source whose malformed-row ratio exceeds 0.5.
* **LDRA candidates are incomplete.** They have no provider and need Module 10 and human review.
* **Thresholds are validated on synthetic data only.** This covers the 120 s duplicate tolerance, the
  26 h conflict window, the 3 pairs and 120 s spread for clock offsets, and the coverage-gap factors.
* **A changed input rebuilds the whole timeline.** Group reuse and the delta are reported, but the version
  is computed in full (quick at the sizes measured).
