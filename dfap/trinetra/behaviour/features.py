"""Behaviour feature extraction (program Module 07).

Input: the case's evidence records (M02), the latest entity-resolution run (M05) to attribute records
to resolved entities, and optionally the knowledge graph (M06) for relationship context.

Each record is attributed to one *subject* entity: the resolved person or organization of its acting
party, or, if the source names nobody, the identifier entity of its acting identifier. Counterparts
are the resolved entities of the record's target identifiers.

Features are computed per subject and per interval (day, week or month). Every feature cell keeps the
ids of the records it was computed from, so each value traces to evidence.

Coverage: an interval counts as observed for a domain only if the case holds evidence of that domain
in that interval. In an uncovered interval a value is *missing*, not zero, so a gap in collection is
never read as a change in behaviour.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from dfap.trinetra.resolution.core import identifier_unit

DOMAIN_GROUP = {"CDR": "communication", "EMAIL": "communication", "SOCIAL": "communication",
                "FINANCIAL": "financial", "IPDR": "network", "NETWORK_LOG": "network", "DEVICE_LOG": "network"}
COUNT_FEATURES = {
    "calls": ("CDR",), "emails_sent": ("EMAIL",), "social_interactions": ("SOCIAL",),
    "transactions": ("FINANCIAL",), "network_sessions": ("IPDR", "NETWORK_LOG", "DEVICE_LOG"),
}
DISTINCT_FEATURES = {"distinct_call_counterparts": ("CDR",), "distinct_beneficiaries": ("FINANCIAL",),
                     "distinct_email_recipients": ("EMAIL",), "distinct_ip_addresses": ("IPDR", "NETWORK_LOG",
                                                                                         "DEVICE_LOG", "FINANCIAL",
                                                                                         "SOCIAL", "EMAIL")}
MAX_REFS = 50


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def interval_key(dt: datetime, interval: str) -> str:
    if interval == "day":
        return dt.date().isoformat()
    if interval == "week":
        iso = dt.isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    if interval == "month":
        return dt.strftime("%Y-%m")
    raise ValueError("interval must be day, week or month")


def interval_range(first: datetime, last: datetime, interval: str) -> list[str]:
    keys, cursor, step = [], first, timedelta(days=1)
    while cursor <= last + step:
        key = interval_key(cursor, interval)
        if not keys or keys[-1] != key:
            keys.append(key)
        cursor += step
    return keys


def attribution(er: dict) -> tuple[dict, dict]:
    """record_id -> subject entity id, and identifier unit -> entity id."""
    subject = {}
    for e in er["entities"]:
        if e["entity_type"] in {"PERSON", "ORGANIZATION"}:
            for m in e.get("mentions", []):
                if m.get("role") == "ACTOR":
                    subject.setdefault(m["record_id"], e["entity_id"])
    for e in er["entities"]:
        if e["entity_type"] not in {"PERSON", "ORGANIZATION"}:
            for r in e.get("source_refs", []):
                if r.get("role") == "ACTOR":
                    subject.setdefault(r["record_id"], e["entity_id"])
    return subject, er["assignments"]


def extract(case_id: str, records: list[dict], er: dict, interval: str = "week") -> dict:
    subject_of, assignment = attribution(er)
    coverage = defaultdict(set)            # domain -> intervals with any case evidence
    day_coverage = defaultdict(set)        # domain -> days with any case evidence
    events = defaultdict(list)             # subject -> [event]
    undated = defaultdict(int)
    for r in sorted(records, key=lambda x: (x["occurred_at"] or "", x["record_id"])):
        if r["case_id"] != case_id or r["quality"].get("duplicate_of"):
            continue
        sid = subject_of.get(r["record_id"])
        if r["occurred_at"] is None:
            if sid:
                undated[sid] += 1
            continue
        dt = parse_ts(r["occurred_at"])
        key = interval_key(dt, interval)
        coverage[r["domain"]].add(key)
        day_coverage[r["domain"]].add(dt.date().isoformat())
        if sid is None:
            continue
        counterparts = sorted({assignment.get(identifier_unit(i, r)) for i in r["identifiers"]
                               if i["role"] == "TARGET" and assignment.get(identifier_unit(i, r))} - {None, sid})
        ips = sorted({i["value"] for i in r["identifiers"] if i["type"] == "IP_ADDRESS"})
        amount = r.get("amount") or {}
        try:
            value = Decimal(str(amount.get("value"))) if amount.get("value") is not None else None
        except InvalidOperation:
            value = None
        events[sid].append({"record_id": r["record_id"], "evidence_id": r["evidence_id"],
                            "row_sha256": r["provenance"]["row_sha256"], "domain": r["domain"], "at": r["occurred_at"],
                            "hour": dt.hour, "weekday": dt.weekday(), "day": dt.date().isoformat(), "interval": key,
                            "counterparts": counterparts, "ips": ips,
                            "duration": r.get("duration_seconds"), "amount": value,
                            "currency": amount.get("currency") or "UNKNOWN_CURRENCY"})
    all_keys = sorted(set().union(*coverage.values())) if coverage else []
    partial = {}
    for domain, days in day_coverage.items():  # edge intervals only partly covered by the evidence
        first, last = min(days), max(days)
        partial[domain] = sorted({interval_key(parse_ts(first + "T00:00:00+00:00"), interval),
                                  interval_key(parse_ts(last + "T00:00:00+00:00"), interval)}
                                 - _complete_edges(first, last, interval))
    features = {}
    for sid, evs in sorted(events.items()):
        features[sid] = _entity_features(evs, coverage, interval)
    return {"interval": interval, "coverage": {d: sorted(v) for d, v in sorted(coverage.items())},
            "day_coverage": {d: sorted(v) for d, v in sorted(day_coverage.items())},
            "partial_intervals": partial,
            "intervals": all_keys, "events": events, "features": features, "undated": dict(undated)}


def _complete_edges(first: str, last: str, interval: str) -> set:
    """Edge intervals that the evidence nevertheless covers from their first to their last day."""
    out = set()
    f, l = parse_ts(first + "T00:00:00+00:00"), parse_ts(last + "T00:00:00+00:00")
    if interval == "day":
        return {interval_key(f, interval), interval_key(l, interval)}
    if interval == "week":
        if f.weekday() == 0:
            out.add(interval_key(f, interval))
        if l.weekday() == 6:
            out.add(interval_key(l, interval))
    else:
        if f.day == 1:
            out.add(interval_key(f, interval))
        if (l + timedelta(days=1)).day == 1:
            out.add(interval_key(l, interval))
    return out


def _cell():
    return {"value": 0.0, "records": [], "n": 0}


def _add(cell, ev, amount=1.0):
    cell["value"] += float(amount)
    cell["n"] += 1
    if len(cell["records"]) < MAX_REFS:
        cell["records"].append(ev["record_id"])


def _entity_features(evs, coverage, interval) -> dict:
    """{feature: {interval: cell}} with coverage-aware zeros and evidence record ids."""
    out = defaultdict(dict)
    for name, domains in COUNT_FEATURES.items():
        covered = set().union(*(coverage.get(d, set()) for d in domains))
        if not any(e["domain"] in domains for e in evs):
            continue
        for key in covered:
            out[name][key] = _cell()
        for e in evs:
            if e["domain"] in domains:
                _add(out[name][e["interval"]], e)
    for name, domains in DISTINCT_FEATURES.items():
        relevant = [e for e in evs if e["domain"] in domains]
        if not relevant:
            continue
        covered = set().union(*(coverage.get(d, set()) for d in domains))
        seen = defaultdict(set)
        for key in covered:
            out[name][key] = _cell()
        for e in relevant:
            values = e["ips"] if name == "distinct_ip_addresses" else e["counterparts"]
            new = [v for v in values if v not in seen[e["interval"]]]
            seen[e["interval"]].update(values)
            if new:
                cell = out[name][e["interval"]]
                cell["value"] += len(new)
                cell["n"] += 1
                if len(cell["records"]) < MAX_REFS:
                    cell["records"].append(e["record_id"])
    calls = [e for e in evs if e["domain"] == "CDR" and e["duration"] is not None]
    if calls:  # mean per call: defined only in intervals with calls (no calls = missing, not zero)
        totals = defaultdict(_cell)
        for e in calls:
            _add(totals[e["interval"]], e, e["duration"])
        for key, cell in totals.items():
            out["mean_call_duration_seconds"][key] = {**cell, "value": cell["value"] / cell["n"]}
    for e in evs:
        if e["domain"] == "FINANCIAL" and e["amount"] is not None:
            name = f"amount_total:{e['currency']}"
            if name not in out:
                for key in coverage.get("FINANCIAL", set()):
                    out[name][key] = _cell()
            _add(out[name][e["interval"]], e, e["amount"])
            maxname = f"amount_max:{e['currency']}"
            cell = out[maxname].setdefault(e["interval"], _cell())
            cell["value"] = max(cell["value"], float(e["amount"]))
            cell["n"] += 1
            if len(cell["records"]) < MAX_REFS:
                cell["records"].append(e["record_id"])
    for cells in out.values():
        for cell in cells.values():
            cell["value"] = round(cell["value"], 4)
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def temporal_profile(evs: list[dict]) -> dict:
    hours, weekdays, days = [0] * 24, [0] * 7, defaultdict(int)
    for e in evs:
        hours[e["hour"]] += 1
        weekdays[e["weekday"]] += 1
        days[e["day"]] += 1
    n = len(evs)
    night = sum(hours[h] for h in range(0, 6))
    return {"events": n, "hour_histogram_utc": hours, "weekday_histogram": weekdays, "active_days": len(days),
            "night_share_utc": round(night / n, 4) if n else None,
            "first_seen": evs[0]["at"] if evs else None, "last_seen": evs[-1]["at"] if evs else None,
            "note": "Hours are UTC: the subject's local time zone is not established by the evidence."}
