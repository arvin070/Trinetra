# Module 09 test report: Timeline Reconstruction Agent

Date: 2026-12-23. Python 3.13.18. All data synthetic (`dfap.trinetra.timeline.synthetic`).

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_timeline.py` (new) | 12 passed on each of 3 separate runs (about 2 s each) |
| M04, M06, M07 and M08 suites (assertions updated: A11 is operational, so the pending example becomes forensic reporting and the BLOCKED step moves to findings verification) | passed |
| **Full regression** `pytest tests` | **1163 passed**, 0 failed (587.7 s); baseline before M09 was 1151 |
| Frontend `node --test` | 3 passed |
| pyflakes on `dfap/trinetra/timeline/`, the new test file and `orchestration/adapters.py` | clean |

The single warning is the existing Starlette deprecation for `httpx` in `fastapi.testclient`, unrelated to M09.

## Coverage of the M09 requirements

| Requirement | Test |
|---|---|
| Time-zone conversion (explicit offset, declared zone, undeclared zone), precision (minute, day), epoch, DST fold and gap, end before start | `test_time_zone_conversion_precision_and_ambiguity` |
| One event per accepted record, chronological order, originals unchanged, nothing invented | `test_unified_timeline_preserves_original_evidence` |
| Duplicates across sources, conflicting timestamps, clock offset (5 h 30 min), alternative timelines | `test_duplicates_conflicts_clock_offset_and_alternatives` |
| M02 exact duplicates linked, not counted twice | `test_exact_duplicates_from_ingestion_are_linked` |
| Partial ordering of overlapping intervals; untimed rows kept apart (UNKNOWN) | `test_partial_ordering_and_untimed_rows` |
| Missing timestamps, undeclared zone, coverage gap; LDRA candidates validated against `EvidenceGap` (with a placeholder provider) and never sent | `test_evidence_gaps_are_structured_and_ldra_shaped` |
| Entity association, configurable groups, relations stated as order only | `test_entity_association_groups_and_relationships` |
| Incremental runs: unchanged inputs, new evidence → new version with delta, group reuse, immutability triggers, audit, stale ER pin | `test_incremental_versions_and_revision_history` |
| Authentication, case membership, case isolation in both directions | `test_authorization_and_case_isolation` |
| M04 registration, STANDARD workflow order, TIMELINE_UPDATED event, findings, shared context | `test_orchestration_integration` |
| API: filters (entity, type, domain, certainty, flag, range), event detail with verified source record, sections, JSON and CSV exports with SHA-256 and audit, validation errors | `test_api_filters_details_and_exports` |
| Declared source zone preserved from ingestion options | `test_declared_zone_option_is_preserved` |

## Demonstration: unified timeline across five synthetic sources

Run on `synthetic.generate()` (seed 7: 6 people, 21 days). The sources are operator A CDR (UTC offsets),
operator B CDR (Asia/Kolkata), a handset log (no zone declared), a bank statement (Asia/Kolkata) and router
IPDR (Europe/London).

| Output | Result | Ground truth in the generator |
|---|---|---|
| Events placed | 289 (CDR 241, IPDR 43, FINANCIAL 5) | Every accepted record |
| Certainty | 277 EXACT, 12 APPROXIMATE | 6 handset (no zone), 3 minute and 2 day precision bank rows, 1 DST-ambiguous router row |
| Duplicates (same event, two sources) | 8 | 8 |
| Conflicting timestamps | 8, of which 6 explained by a clock offset | 6 handset calls + 2 injected operator B conflicts |
| Clock offset findings | 1: +5 h 30 min over 6 pairs, spread 0 s, consistent with a time-zone offset | Handset read as UTC while local time was IST |
| Alternative timelines | 3 (1 clock-offset hypothesis, 2 conflicting source times) | — |
| Untimed rows | 2 (MISSING_REQUIRED_FIELD 1, AMBIGUOUS_TIMESTAMP 1), not placed | 2 bank rows with a blank and an impossible date |
| Gaps | MISSING_TIMESTAMP 1, TIMEZONE_UNDECLARED 1, SOURCE_COVERAGE_GAP 1 (operator A, 2026-10-21 → 10-23, 5 LDRA candidates) | Days 10–12 removed from operator A |
| Flags | AMBIGUOUS_LOCAL_TIME 1, TIMEZONE_UNDECLARED 6 | 01:30 on 2026-10-25 in London occurs twice |
| Unordered groups | 7 | — |
| Relations (same parties, call then transfer) | 2 | 5 transfers follow a call between the same parties: the 2 date-only ones cannot be ordered after the call (correctly not reported); of the 3 minute-precision ones, one involves a party ER does not link (name only) |

## Performance

The timeline run only, after fusion and ER:

| Scenario | Events | Run | Unchanged re-run |
|---|---|---|---|
| 6 people, 21 days | 289 | 0.024 s | 0.004 s |
| 12 people, 42 days | 1,031 | 0.071 s | 0.018 s |
| 24 people, 60 days | 2,908 | 0.198 s | 0.048 s |

## Defects found and fixed during M09

| Defect | Fix |
|---|---|
| Spring-forward local times (which never occur) were flagged as ambiguous | Told apart by a round-trip existence check: NONEXISTENT_LOCAL_TIME |
| The duplicate signature included IMEI, which only some sources carry, so true duplicates were missed | The signature uses core identifiers only |
| Counterparts were identifier entities, so relations between people were never found | Counterparts are mapped to the owning person through unique ER identifiers |
| Date-only bank rows with no declared zone could never be ordered after a call | Correct behaviour, kept. The synthetic bank was given minute-precision local times with a declared zone so the relation path is exercised |
| M04 test expected INCREMENTAL_EVIDENCE_ANALYSIS to end COMPLETED_WITH_LIMITATIONS | Updated: all its optional agents now exist, so it completes |

## Limitations

* Synthetic data only. The thresholds (120 s duplicate tolerance, 26 h conflict window, 3 pairs and 120 s
  spread for clock offsets, coverage-gap factors) are validated on these data only.
* Duplicate and conflict pairing needs identical core identifiers.
* Sources without a declared zone produce wide (26 h) intervals and therefore wide unordered groups.
* Relations need ER links between both parties.
* LDRA candidates have no provider and need Module 10 and human review.
* A changed input rebuilds the version in full (the delta and group reuse are reported).
