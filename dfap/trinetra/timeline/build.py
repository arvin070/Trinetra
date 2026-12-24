"""Timeline extraction and construction (program Module 09).

1. Extraction: one event per accepted record (communication, financial, network, device and other case
   records), attributed to resolved entities (M05). M02 duplicates are kept as linked observations.
2. Chronology: events ordered by normalized UTC start; ``[earliest, latest]`` intervals give a partial
   order. Events whose intervals overlap form an *unordered group*: their relative order is not
   established by the evidence (``OrderingBasis.UNRESOLVED``).
3. Duplicates and conflicts: events from different sources with the same content signature (domain,
   acting and target identifiers, amount, duration) are paired. A time difference within the tolerance
   is a DUPLICATE report of one event; a larger difference within the conflict window is a
   CONFLICTING_TIMESTAMP, and both times are kept as alternatives.
4. Source clocks: when the pairs between two sources show a consistent offset, a CLOCK_OFFSET finding is
   raised (with a note when the offset matches a time-zone offset) and an alternative timeline with
   that source shifted is preserved as a hypothesis. Original timestamps are never changed.
5. Groups (configurable: entity sessions, entity days, entity-pair days) and evidence-supported
   temporal relationships between events that share parties. Proximity is not treated as causation.
"""
from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from datetime import timedelta

from dfap.investigation.temporal_sequence import OrderingBasis
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text
from dfap.trinetra.resolution.core import identifier_unit
from dfap.trinetra.timeline.model import CATEGORY, event_id, iso, parse_utc, time_model

TZ_OFFSET_MINUTES = 15  # real-world zone offsets are multiples of 15 minutes


def _gid(case_id, *parts):
    return f"TLG-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, *map(str, parts)))).hex[:20].upper()}"


def _actor_entity(record, er_subject, assignment):
    sid = er_subject.get(record["record_id"])
    if sid:
        return sid
    for i in record["identifiers"]:
        if i["role"] == "ACTOR" and assignment.get(identifier_unit(i, record)):
            return assignment[identifier_unit(i, record)]
    return None


def extract(case_id: str, records: list[dict], er: dict | None, zones: dict, sources: dict) -> list[dict]:
    from dfap.trinetra.behaviour.features import attribution
    subject_of, assignment = attribution(er) if er else ({}, {})
    labels = {e["entity_id"]: e.get("canonical_name") or e.get("canonical_value") for e in (er or {}).get("entities", [])}
    owners = {}  # identifier entity -> the one person/organization the ER run attributes it to
    for ent in (er or {}).get("entities", []):
        if ent["entity_type"] in {"PERSON", "ORGANIZATION"}:
            for ident in ent.get("identifiers", []):
                if ident.get("entity_id") and not ident.get("shared_with"):
                    owners.setdefault(ident["entity_id"], set()).add(ent["entity_id"])
    owner = {k: next(iter(v)) for k, v in owners.items() if len(v) == 1}
    events = []
    for r in records:
        if r["case_id"] != case_id or r["occurred_at"] is None:
            continue
        actor = _actor_entity(r, subject_of, assignment)
        targets = {assignment.get(identifier_unit(i, r)) for i in r["identifiers"]
                   if i["role"] == "TARGET" and assignment.get(identifier_unit(i, r))}
        counterparts = sorted({owner.get(t, t) for t in targets} - {None, actor})
        amount = r.get("amount") or {}
        events.append({
            "event_id": event_id(case_id, r["record_id"]), "case_id": case_id, "event_type": r["event_type"],
            "category": CATEGORY.get(r["domain"], "OTHER"), "domain": r["domain"],
            "time": time_model(r, zones.get(r["evidence_id"])),
            "entities": {"actor": actor, "actor_label": labels.get(actor), "counterparts": counterparts,
                         "counterpart_labels": [labels.get(c) for c in counterparts]},
            "identifiers": {"actor": sorted(f"{i['type']}:{i['value']}" for i in r["identifiers"] if i["role"] == "ACTOR"),
                            "target": sorted(f"{i['type']}:{i['value']}" for i in r["identifiers"]
                                             if i["role"] == "TARGET")},
            "values": {k: v for k, v in (("amount", amount.get("value")), ("currency", amount.get("currency")),
                                         ("duration_seconds", r.get("duration_seconds"))) if v is not None},
            "evidence_ref": {"case_id": case_id, "evidence_id": r["evidence_id"], "record_id": r["record_id"],
                             "row_sha256": r["provenance"]["row_sha256"], "source_name": sources.get(r["evidence_id"]),
                             "pointer": r.get("pointer"), "record_index": r["record_index"]},
            "duplicate_of_record": r["quality"].get("duplicate_of"),
            "duplicate_kind": r["quality"].get("duplicate_kind")})
    events.sort(key=lambda e: (e["time"]["start_utc"], e["event_id"]))
    return events


MATCH_TYPES = ("PHONE", "ACCOUNT", "IP_ADDRESS", "EMAIL", "SOCIAL_HANDLE", "USERNAME")


def _core(identifiers):
    """Identifiers every source of the domain records; device ids (IMEI, IMSI) are often absent in one export."""
    return [i for i in identifiers if i.split(":", 1)[0] in MATCH_TYPES]


def _signature(e):
    return sha256_text(canonical_json([e["domain"], _core(e["identifiers"]["actor"]), _core(e["identifiers"]["target"]),
                                       e["values"].get("amount"), e["values"].get("currency"),
                                       e["values"].get("duration_seconds")]))[:24]


def duplicates_and_conflicts(case_id, events, p):
    """Pair same-content events across sources; classify by time difference."""
    by_sig = defaultdict(list)
    for e in events:
        if e["duplicate_of_record"]:
            continue  # M02 exact duplicates are linked separately
        by_sig[_signature(e)].append(e)
    tol, window = p["duplicate_tolerance_seconds"], p["conflict_window_hours"] * 3600
    pairs = []
    for sig, group in by_sig.items():
        if len({e["evidence_ref"]["evidence_id"] for e in group}) < 2:
            continue
        used = set()
        group = sorted(group, key=lambda e: e["time"]["start_utc"])
        for a in group:
            if a["event_id"] in used:
                continue
            ta = parse_utc(a["time"]["start_utc"])
            best = None
            for b in group:
                if b["event_id"] in used or b["event_id"] == a["event_id"] or \
                        b["evidence_ref"]["evidence_id"] == a["evidence_ref"]["evidence_id"]:
                    continue
                d = (parse_utc(b["time"]["start_utc"]) - ta).total_seconds()
                if abs(d) <= window and (best is None or abs(d) < abs(best[1])):
                    best = (b, d)
            if best:
                b, d = best
                used.update({a["event_id"], b["event_id"]})
                pairs.append((a, b, d))
    duplicates, conflicts = [], []
    for a, b, d in pairs:
        first, second = sorted((a, b), key=lambda e: e["evidence_ref"]["evidence_id"])
        delta = d if first is a else -d
        item = {"events": [first["event_id"], second["event_id"]],
                "sources": [first["evidence_ref"]["evidence_id"], second["evidence_ref"]["evidence_id"]],
                "difference_seconds": round(delta, 3),
                "evidence_refs": [first["evidence_ref"], second["evidence_ref"]]}
        if abs(delta) <= tol:
            duplicates.append({"group_id": _gid(case_id, "dup", *item["events"]), "kind": "SAME_EVENT_TWO_SOURCES",
                               **item, "statement": f"The same {first['domain']} content is recorded by two sources "
                                                     f"{abs(delta):g} s apart (within the {tol} s tolerance)."})
        else:
            conflicts.append({"conflict_id": _gid(case_id, "conflict", *item["events"]),
                              "kind": "CONFLICTING_TIMESTAMP", **item,
                              "alternatives": [{"source": first["evidence_ref"]["evidence_id"],
                                                "start_utc": first["time"]["start_utc"],
                                                "original": first["time"]["original"]},
                                               {"source": second["evidence_ref"]["evidence_id"],
                                                "start_utc": second["time"]["start_utc"],
                                                "original": second["time"]["original"]}],
                              "statement": f"Two sources record the same {first['domain']} content "
                                           f"{_hm(abs(delta))} apart; the evidence does not establish which "
                                           "time is correct.", "explained_by": None})
    for e in events:  # M02 exact duplicates (identical content and time)
        if e["duplicate_of_record"]:
            duplicates.append({"group_id": _gid(case_id, "m02dup", e["event_id"]), "kind": f"M02_{e['duplicate_kind']}",
                               "events": [event_id(case_id, e["duplicate_of_record"]), e["event_id"]],
                               "difference_seconds": 0.0, "evidence_refs": [e["evidence_ref"]],
                               "statement": "Identical normalized content and time (detected at ingestion)."})
    return duplicates, conflicts


def _hm(seconds):
    m = round(seconds / 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{seconds:g} s" if seconds < 60 else f"{m} min"


def clock_findings(case_id, duplicates, conflicts, events_by_id, p):
    """Consistent offsets between two sources (time-zone misdeclaration or clock skew)."""
    by_pair = defaultdict(list)
    for item in duplicates + conflicts:
        if "sources" in item:
            by_pair[tuple(item["sources"])].append(item)
    findings, alternatives = [], []
    for (src_a, src_b), items in sorted(by_pair.items()):
        deltas = [i["difference_seconds"] for i in items]
        if len(deltas) < p["clock_min_pairs"]:
            continue
        med = statistics.median(deltas)
        spread = statistics.median([abs(d - med) for d in deltas])
        if abs(med) <= p["duplicate_tolerance_seconds"] or spread > p["clock_max_spread_seconds"]:
            continue
        minutes = med / 60
        tz_like = abs(minutes - TZ_OFFSET_MINUTES * round(minutes / TZ_OFFSET_MINUTES)) * 60 <= p["clock_max_spread_seconds"]
        later = src_b if med > 0 else src_a
        shift = -abs(med)
        affected = sorted({e for i in items for e in i["events"]
                           if events_by_id[e]["evidence_ref"]["evidence_id"] == later})
        fid = _gid(case_id, "clock", src_a, src_b)
        zone_note = [events_by_id[e]["time"]["zone_basis"] for e in affected[:1]]
        findings.append({
            "finding_id": fid, "kind": "CLOCK_OFFSET", "sources": [src_a, src_b], "later_source": later,
            "median_offset_seconds": round(abs(med), 3), "spread_seconds": round(spread, 3), "pairs": len(items),
            "consistent_with_timezone_offset": tz_like, "later_source_zone_basis": zone_note[0] if zone_note else None,
            "statement": f"Source {later} records matched events {_hm(abs(med))} later than the other source for "
                         f"{len(items)} same-content events (spread {spread:g} s)"
                         + ("; the offset matches a time-zone offset, so a misdeclared or undeclared source time "
                            "zone is likely." if tz_like else "; possible clock skew in one source."),
            "evidence_refs": [r for i in items[:10] for r in i["evidence_refs"]]})
        for i in conflicts:
            if tuple(i["sources"]) == (src_a, src_b) and abs(i["difference_seconds"] - med) <= p["clock_max_spread_seconds"]:
                i["explained_by"] = fid
        shift_events = [e for e in events_by_id.values() if e["evidence_ref"]["evidence_id"] == later]
        alternatives.append({
            "timeline_id": _gid(case_id, "alt", fid), "basis": "SOURCE_CLOCK_OFFSET_HYPOTHESIS", "finding_id": fid,
            "hypothesis": f"All events of source {later} shifted by {shift / 3600:+.2f} h to align with the other "
                          "source. This is a hypothesis for review; the recorded times are unchanged.",
            "changes": [{"event_id": e["event_id"],
                         "start_utc": iso(parse_utc(e["time"]["start_utc"]) + timedelta(seconds=shift))}
                        for e in shift_events][:5000], "events_affected": len(shift_events)})
    for c in conflicts:
        if c["explained_by"] is None:
            alternatives.append({
                "timeline_id": _gid(case_id, "alt", c["conflict_id"]), "basis": "CONFLICTING_SOURCE_TIMES",
                "finding_id": c["conflict_id"],
                "hypothesis": f"Source {c['sources'][1]}'s time is correct for this event (the primary timeline "
                              "keeps both records at their recorded times).",
                "changes": [{"event_id": c["events"][0], "start_utc": c["alternatives"][1]["start_utc"]}],
                "events_affected": 1})
    return findings, alternatives


def partial_order(events):
    """Assign unordered groups: maximal chains of overlapping [earliest, latest] intervals."""
    groups, current, current_end = [], [], None
    for e in sorted(events, key=lambda x: (x["time"]["earliest_utc"], x["event_id"])):
        if current and e["time"]["earliest_utc"] < current_end:
            current.append(e)
            current_end = max(current_end, e["time"]["latest_utc"])
        else:
            if current:
                groups.append(current)
            current, current_end = [e], e["time"]["latest_utc"]
    if current:
        groups.append(current)
    out = []
    for i, g in enumerate(groups):
        approx = [e for e in g if e["time"]["certainty"] != "EXACT"]
        basis = OrderingBasis.TIMESTAMP.value if len(g) == 1 or not approx else OrderingBasis.UNRESOLVED.value
        for e in g:
            e["ordering"] = {"order_group": i, "group_size": len(g), "ordering_basis": basis}
        if len(g) > 1 and approx:
            out.append({"order_group": i, "size": len(g), "earliest_utc": g[0]["time"]["earliest_utc"],
                        "latest_utc": max(e["time"]["latest_utc"] for e in g),
                        "approximate_events": len(approx), "events": [e["event_id"] for e in g][:200]})
    return out


def groups_and_relations(case_id, events, p, previous_groups=None):
    """Configurable event groups per entity, and same-party temporal relationships."""
    mode = p["group_by"]
    by_key = defaultdict(list)
    for e in events:
        actor = e["entities"]["actor"]
        if not actor:
            continue
        if mode == "entity_pair_day":
            for c in e["entities"]["counterparts"] or [None]:
                by_key[(actor, c, e["time"]["start_utc"][:10])].append(e)
        elif mode == "entity_day":
            by_key[(actor, e["time"]["start_utc"][:10])].append(e)
        else:
            by_key[(actor,)].append(e)
    previous = {g["digest"]: g for g in (previous_groups or [])}
    groups, reused = [], 0
    gap = timedelta(minutes=p["session_gap_minutes"])
    for key, evs in sorted(by_key.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        evs = sorted(evs, key=lambda e: (e["time"]["start_utc"], e["event_id"]))
        chunks = [evs]
        if mode == "entity_session":
            chunks, cur = [], [evs[0]]
            for e in evs[1:]:
                if parse_utc(e["time"]["start_utc"]) - parse_utc(cur[-1]["time"]["start_utc"]) > gap:
                    chunks.append(cur)
                    cur = []
                cur.append(e)
            chunks.append(cur)
        for chunk in chunks:
            ids = [e["event_id"] for e in chunk]
            digest = sha256_text(canonical_json([mode, list(map(str, key)), ids,
                                                 [e["time"]["start_utc"] for e in chunk]]))[:24]
            if digest in previous:
                groups.append(previous[digest])
                reused += 1
                continue
            groups.append({"group_id": _gid(case_id, mode, *map(str, key), ids[0]), "mode": mode,
                           "entity_id": key[0], "counterpart": key[1] if mode == "entity_pair_day" else None,
                           "start_utc": chunk[0]["time"]["start_utc"], "end_utc": chunk[-1]["time"]["start_utc"],
                           "events": ids[:500], "size": len(chunk),
                           "domains": sorted({e["domain"] for e in chunk}), "digest": digest})
    relations = []
    window = timedelta(hours=p["relation_window_hours"])
    by_pair = defaultdict(list)
    for e in events:
        a = e["entities"]["actor"]
        for c in e["entities"]["counterparts"]:
            if a:
                by_pair[tuple(sorted((a, c)))].append(e)
    for pair, evs in sorted(by_pair.items()):
        evs = sorted(evs, key=lambda e: e["time"]["start_utc"])
        count = 0
        for i, a in enumerate(evs):
            for b in evs[i + 1:]:
                if b["domain"] == a["domain"]:
                    continue
                gap_s = (parse_utc(b["time"]["earliest_utc"]) - parse_utc(a["time"]["latest_utc"])).total_seconds()
                if parse_utc(b["time"]["start_utc"]) - parse_utc(a["time"]["start_utc"]) > window:
                    break
                if gap_s <= 0:
                    continue  # order not established by the evidence
                relations.append({
                    "relation_id": _gid(case_id, "rel", a["event_id"], b["event_id"]),
                    "kind": "SAME_PARTIES_FOLLOWED_BY", "entities": list(pair),
                    "first": a["event_id"], "then": b["event_id"], "gap_seconds": round(gap_s, 3),
                    "basis": "Both events involve the same two resolved entities and the first ends before the "
                             "second can begin under each event's time uncertainty.",
                    "statement": f"A {a['domain']} event between these parties was followed {_hm(gap_s)} later by a "
                                 f"{b['domain']} event. Temporal order only: the first is not shown to cause the second.",
                    "evidence_refs": [a["evidence_ref"], b["evidence_ref"]]})
                count += 1
                if count >= p["max_relations_per_pair"]:
                    break
            if count >= p["max_relations_per_pair"]:
                break
    return groups, relations, reused
