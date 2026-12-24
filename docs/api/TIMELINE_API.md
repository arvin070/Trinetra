# Timeline API (Module 09)

Base path: `/api/trinetra/v1/cases/{case_id}/timeline`. It is mounted by `create_app(..., timeline=…)`
and included automatically with `orchestration=` (from `orchestration.timeline`).

* **Authentication:** every route needs `Authorization: Bearer …` (401) and case membership (403).
* **Rate limit:** per credential (429).
* **Errors:** `{"error", "detail", "error_id"?}`. Validation errors return 422 and unknown ids return 404.
* **Version:** `version` defaults to the latest; every earlier version stays readable.
* **Pagination:** `offset` (≥ 0) and `limit` (1–1000, default 200).

| Method & path | Purpose |
|---|---|
| `POST /run` | Body `{"parameters": {...}}`, optional (keys of `DEFAULTS`, §Parameters). Builds a new version from the latest ER run, records and quarantine (201). Returns `unchanged: true` with the existing version when the inputs did not change |
| `GET /` | Events in chronological order (`start_utc`, then `event_id`). Filters: `entity_id` (resolved entity: actor or counterpart), `event_type`, `domain`, `certainty` (EXACT or APPROXIMATE), `flag`, `start`, `end` (ISO-8601). The range filter includes every event whose uncertainty interval overlaps `[start, end]` |
| `GET /summary` | The run record: version, parent, creator, ER run, output SHA-256, delta, interpretation |
| `GET /versions` | All versions (revision history) |
| `GET /events/{event_id}` | One event with its source record (`timestamp` as received, `raw_fields`, provenance, quality, interpretation), verified against its row SHA-256. Includes the related duplicates, conflicts, relations and groups |
| `GET /export?format=json\|csv&entity_id=` | Structured export (audited as TIMELINE_EXPORTED). Headers: `X-Timeline-Version`, `X-Content-SHA256`, `Content-Disposition` |
| `GET /conflicts` | CONFLICTING_TIMESTAMP findings, with both sources' original and UTC times and `explained_by` |
| `GET /duplicates` | SAME_EVENT_TWO_SOURCES and M02 duplicate links |
| `GET /clock-findings` | CLOCK_OFFSET findings per source pair |
| `GET /alternatives` | Alternative timelines (SOURCE_CLOCK_OFFSET_HYPOTHESIS, CONFLICTING_SOURCE_TIMES), each listing the changed event times |
| `GET /unordered` | Groups of events whose relative order the evidence does not establish |
| `GET /groups` | Configured groups (default `entity_session`) with digests |
| `GET /relations` | SAME_PARTIES_FOLLOWED_BY relations (temporal order only, never causation) |
| `GET /gaps` | Evidence gaps, with `ldra_candidates` where applicable (`provider_id: null`, status `NEEDS_PROVIDER_AND_HUMAN_REVIEW`) |
| `GET /untimed` | Rows quarantined for a missing or unusable timestamp (certainty UNKNOWN), never placed in the chronology |

Section routes (`/conflicts` … `/untimed`) return `{version, total, offset, limit, items, interpretation}`.

## Parameters

| Key | Default | Meaning |
|---|---|---|
| `duplicate_tolerance_seconds` | 120 | Same-content events from two sources within this difference are one event reported twice |
| `conflict_window_hours` | 26 | The largest difference still paired as a conflict (covers any time-zone error) |
| `clock_min_pairs` | 3 | Conflicts needed before a source clock offset is reported |
| `clock_max_spread_seconds` | 120 | The largest spread of those differences for a consistent offset |
| `group_by` | `entity_session` | One of `entity_session`, `entity_day`, `entity_pair_day` |
| `session_gap_minutes` | 60 | The gap that starts a new session |
| `relation_window_hours` | 6 | The longest gap for a SAME_PARTIES_FOLLOWED_BY relation |
| `max_relations_per_pair` | 20 | The cap per entity pair |
| `coverage_min_gap_days`, `coverage_gap_factor` | 3, 3.0 | Coverage and observation gap thresholds |
| `entity_min_events` | 20 | Events an entity needs before its silence is reported |
| `max_gap_findings` | 200 | The cap on gap findings per version |

## Example event

Copied from a run on the synthetic case (`synthetic.generate()`, seed 7):
`GET /timeline?flag=TIMEZONE_UNDECLARED&limit=1`. The names and identifiers are fabricated.

```json
{"event_id": "TLE-A715FCF4BC33578DB6D0", "case_id": "CASE-2026-001", "domain": "CDR", "category": "COMMUNICATION",
 "event_type": "CALL",
 "entities": {"actor": "ENT-70D382DA7B455116AB49", "actor_label": "Sara Rao",
              "counterparts": ["ENT-6F87DE6C0DB0519B9C3C"], "counterpart_labels": ["Suresh Sato"]},
 "identifiers": {"actor": ["IMEI:359327100843947", "PHONE:+15556100005"], "target": ["PHONE:+15556100003"]},
 "values": {"duration_seconds": 600.0},
 "time": {"start_utc": "2026-10-17T13:49:47Z", "end_utc": null,
          "earliest_utc": "2026-10-16T23:49:47Z", "latest_utc": "2026-10-18T01:49:48Z",
          "precision": "SECOND", "certainty": "APPROXIMATE",
          "original": "2026-10-17 13:49:47", "original_field": "timestamp", "original_offset": null,
          "declared_source_timezone": null, "zone_basis": "UNDECLARED_ASSUMED_UTC",
          "normalization_status": "ASSUMED",
          "normalization_note": "naive timestamp assumed UTC (no source timezone declared)",
          "semantics": "OBSERVED_TIMESTAMP", "flags": ["TIMEZONE_UNDECLARED"],
          "notes": ["No offset in the source and no source time zone declared; read as UTC. The true instant may be up to 14 h earlier or 12 h later."]},
 "ordering": {"ordering_basis": "UNRESOLVED", "order_group": 65, "group_size": 17},
 "conflicts": ["TLG-63E04B79C45C5EA1A804"], "duplicate_of_record": null, "duplicate_kind": null,
 "evidence_ref": {"case_id": "CASE-2026-001", "evidence_id": "EVD-7ADB99DA463C53C5A81C",
                  "record_id": "REC-A9AEE9D113ED5FD5A091", "record_index": 4, "pointer": {"row": 5},
                  "row_sha256": "b1e36cfc8ead2642000922d95715ae15a417b2a03e3ea99f942c19cdae850ef2",
                  "source_name": "tl_handset.csv"}}
```

Its conflict, `GET /conflicts`, shortened by leaving out the `evidence_refs` field:

```json
{"conflict_id": "TLG-63E04B79C45C5EA1A804", "kind": "CONFLICTING_TIMESTAMP",
 "events": ["TLE-A715FCF4BC33578DB6D0", "TLE-4FB790951D1A55458AA0"],
 "sources": ["EVD-7ADB99DA463C53C5A81C", "EVD-9440D2860B0858E5A641"], "difference_seconds": -19800.0,
 "alternatives": [{"source": "EVD-7ADB99DA463C53C5A81C", "original": "2026-10-17 13:49:47", "start_utc": "2026-10-17T13:49:47Z"},
                  {"source": "EVD-9440D2860B0858E5A641", "original": "2026-10-17T08:19:47Z", "start_utc": "2026-10-17T08:19:47Z"}],
 "explained_by": "TLG-13CCF02C568252EEB702",
 "statement": "Two sources record the same CDR content 5 h 30 min apart; the evidence does not establish which time is correct."}
```

## Internal interface for Module 10

`TimelineService.ldra_gaps(case_id, version=None)` returns the gap findings that carry LDRA candidates.
It is internal and is not mounted as a route. The candidates follow `orchestration.adapters.EvidenceGap`
except `provider_id`, which Module 10 must supply. Each candidate also needs human approval before a request
is drafted.
