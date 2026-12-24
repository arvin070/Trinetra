"""Evidence gap detection (program Module 09).

Gaps describe *missing evidence*. No event is ever created to fill one.

* MISSING_TIMESTAMP     source rows rejected at ingestion because their timestamp was missing,
                        unparseable or ambiguous (M02 quarantine), per evidence source
* TIMEZONE_UNDECLARED   a source whose naive timestamps were read as UTC because no zone was declared
* SOURCE_COVERAGE_GAP   a run of days with no records inside a source's otherwise regular coverage;
                        reports whether another source of the same domain covers the days
* ENTITY_OBSERVATION_GAP  an entity with regular activity in a domain has no records for a period in
                        which the case's sources for that domain do have records (an incomplete
                        observed sequence)

Each gap can carry ``ldra_candidates`` shaped like the LDRA ``EvidenceGap`` contract (target type,
target value, dataset type, window, justification). ``provider_id`` is left empty: the evidence does
not establish the provider, and M10 or an investigator must supply it. Candidates are drafts for
human review, never requests.
"""
from __future__ import annotations

import statistics
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA

DATASET = {"CDR": "CDR", "IPDR": "IPDR", "FINANCIAL": "BANK", "SOCIAL": "SOCIAL"}
TARGET = {"PHONE": "PHONE_NUMBER", "ACCOUNT": "BANK_ACCOUNT", "IP_ADDRESS": "IP_ADDRESS", "IMEI": "IMEI",
          "IMSI": "IMSI", "EMAIL": "EMAIL", "SOCIAL_HANDLE": "SOCIAL_HANDLE"}
TIMESTAMP_REASONS = {"INVALID_TIMESTAMP", "AMBIGUOUS_TIMESTAMP"}


def _gap_id(case_id, *parts):
    return f"TLX-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, *map(str, parts)))).hex[:20].upper()}"


def _day(d: str) -> date:
    return date.fromisoformat(d)


def _bounds(first: date, last: date):
    start = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
    end = datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=1)
    return start.isoformat().replace("+00:00", "Z"), end.isoformat().replace("+00:00", "Z")


def _candidate(identifier: str, domain: str, start: str, end: str, justification: str):
    kind, _, value = identifier.partition(":")
    if kind not in TARGET or domain not in DATASET:
        return None
    return {"target_type": TARGET[kind], "target_value": value, "dataset_type": DATASET[domain], "provider_id": None,
            "start_time": start, "end_time": end, "justification": justification[:2000],
            "requested_categories": ["all"], "status": "NEEDS_PROVIDER_AND_HUMAN_REVIEW"}


def untimed(case_id, quarantine_rows, sources):
    by_source = defaultdict(list)
    for q in quarantine_rows:
        if q["reason_code"] in TIMESTAMP_REASONS or (q["reason_code"] == "MISSING_REQUIRED_FIELD"
                                                     and "timestamp" in q["detail"]):
            by_source[q["evidence_id"]].append(q)
    out = []
    for ev, rows in sorted(by_source.items()):
        reasons = Counter(r["reason_code"] for r in rows)
        out.append({"gap_id": _gap_id(case_id, "untimed", ev), "kind": "MISSING_TIMESTAMP", "evidence_id": ev,
                    "source_name": sources.get(ev), "rows": len(rows), "reasons": dict(reasons),
                    "pointers": [r["pointer"] for r in rows][:20], "quarantine_ids": [r["quarantine_id"] for r in rows][:50],
                    "statement": f"{len(rows)} row(s) of {sources.get(ev) or ev} have no usable timestamp "
                                 f"({', '.join(f'{k}: {v}' for k, v in reasons.items())}); they cannot be placed in the "
                                 "timeline. A corrected export from the source would place them.",
                    "ldra_candidates": []})
    return out


def undeclared_zones(case_id, events, sources):
    by_source = Counter(e["evidence_ref"]["evidence_id"] for e in events if "TIMEZONE_UNDECLARED" in e["time"]["flags"])
    return [{"gap_id": _gap_id(case_id, "tz", ev), "kind": "TIMEZONE_UNDECLARED", "evidence_id": ev,
             "source_name": sources.get(ev), "events": n,
             "statement": f"{n} event(s) from {sources.get(ev) or ev} carry naive timestamps and no source time zone "
                          "was declared at ingestion; each was read as UTC and its true instant is uncertain by up "
                          "to 26 h. Declaring the source time zone (re-ingestion with source_timezone) resolves this.",
             "ldra_candidates": []} for ev, n in sorted(by_source.items())]


def coverage(case_id, events, sources, p):
    """Interrupted daily coverage inside a source's span."""
    days_by_source, domain_of = defaultdict(set), {}
    days_by_domain = defaultdict(set)
    ids_by_source = defaultdict(Counter)
    for e in events:
        ev = e["evidence_ref"]["evidence_id"]
        d = e["time"]["start_utc"][:10]
        days_by_source[ev].add(d)
        days_by_domain[e["domain"]].add((ev, d))
        domain_of[ev] = e["domain"]
        for i in e["identifiers"]["actor"]:
            ids_by_source[ev][i] += 1
    out = []
    for ev, days in sorted(days_by_source.items()):
        ordered = sorted(_day(d) for d in days)
        if len(ordered) < 7:
            continue
        span = (ordered[-1] - ordered[0]).days + 1
        if len(ordered) / span < 0.6:  # irregular source: absence of a day is not informative
            continue
        diffs = [(b - a).days for a, b in zip(ordered, ordered[1:])]
        typical = statistics.median(diffs)
        threshold = max(p["coverage_min_gap_days"], p["coverage_gap_factor"] * typical)
        for a, b in zip(ordered, ordered[1:]):
            missing = (b - a).days - 1
            if missing < threshold:
                continue
            first, last = a + timedelta(days=1), b - timedelta(days=1)
            start, end = _bounds(first, last)
            others = sorted({src for src, d in days_by_domain[domain_of[ev]]
                             if src != ev and first.isoformat() <= d <= last.isoformat()})
            just = (f"{sources.get(ev) or ev} ({domain_of[ev]}) has records on {len(ordered)} of {span} days but none "
                    f"from {first} to {last}; records for this period would complete the observed sequence.")
            cands = [c for c in (_candidate(i, domain_of[ev], start, end, just)
                                 for i, _ in ids_by_source[ev].most_common(5)) if c]
            out.append({"gap_id": _gap_id(case_id, "coverage", ev, first), "kind": "SOURCE_COVERAGE_GAP",
                        "evidence_id": ev, "source_name": sources.get(ev), "domain": domain_of[ev],
                        "start_utc": start, "end_utc": end, "missing_days": missing,
                        "source_active_days": len(ordered), "source_span_days": span,
                        "covered_by_other_sources": others,
                        "statement": f"No {domain_of[ev]} records from {sources.get(ev) or ev} between {first} and "
                                     f"{last} ({missing} days) inside a source that otherwise covers {len(ordered)} of "
                                     f"{span} days" + (f"; other sources ({len(others)}) do have records then."
                                                       if others else "; no other source covers these days."),
                        "ldra_candidates": cands})
    return out


def entity_observation(case_id, events, p):
    """An entity's regular activity stops for a period while the sources that record that entity continue.

    Only the entity's own sources count: a narrowly scoped source (for example a provider response about
    one other identifier) records nothing about this entity, so its records do not make the entity "silent".
    """
    by_entity = defaultdict(list)
    source_days = defaultdict(set)
    for e in events:
        source_days[e["evidence_ref"]["evidence_id"]].add(e["time"]["start_utc"][:10])
        if e["entities"]["actor"]:
            by_entity[(e["entities"]["actor"], e["domain"])].append(e)
    out = []
    for (eid, domain), evs in sorted(by_entity.items()):
        if len(evs) < p["entity_min_events"]:
            continue
        days = sorted({_day(e["time"]["start_utc"][:10]) for e in evs})
        span = (days[-1] - days[0]).days + 1
        if len(days) / span < 0.5:
            continue
        typical = statistics.median([(b - a).days for a, b in zip(days, days[1:])]) if len(days) > 1 else 1
        threshold = max(p["coverage_min_gap_days"], p["coverage_gap_factor"] * typical)
        ids = Counter(i for e in evs for i in e["identifiers"]["actor"])
        label = evs[0]["entities"]["actor_label"] or eid
        for a, b in zip(days, days[1:]):
            missing = (b - a).days - 1
            if missing < threshold:
                continue
            first, last = a + timedelta(days=1), b - timedelta(days=1)
            own_days = set().union(*(source_days[x["evidence_ref"]["evidence_id"]] for x in evs))
            covered = sum(1 for d in own_days if first.isoformat() <= d <= last.isoformat())
            if covered < missing * 0.5:
                continue  # the sources themselves are silent: a coverage gap, reported separately
            start, end = _bounds(first, last)
            just = (f"{label} has {domain} records on {len(days)} of {span} days but none from {first} to {last}, "
                    f"while the sources that record this entity have records on {covered} of those days.")
            out.append({"gap_id": _gap_id(case_id, "entity", eid, domain, first), "kind": "ENTITY_OBSERVATION_GAP",
                        "entity_id": eid, "entity_label": label, "domain": domain, "start_utc": start,
                        "end_utc": end, "missing_days": missing, "days_with_domain_records": covered,
                        "statement": just + " The absence may be ordinary inactivity or activity recorded elsewhere "
                                            "(another number, account or provider).",
                        "evidence_refs": [evs[0]["evidence_ref"], evs[-1]["evidence_ref"]],
                        "ldra_candidates": [c for c in (_candidate(i, domain, start, end, just)
                                                        for i, _ in ids.most_common(3)) if c]})
    return out


def detect(case_id, events, quarantine_rows, sources, p):
    gaps = (untimed(case_id, quarantine_rows, sources) + undeclared_zones(case_id, events, sources)
            + coverage(case_id, events, sources, p) + entity_observation(case_id, events, p))
    return gaps[:p["max_gap_findings"]]
