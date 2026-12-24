"""Anomaly input units built from evidence records (M02) and the entity-resolution run (M05).

Each record becomes one event attributed to its subject entity (the same attribution as the
Behaviour Analysis Agent). It carries its domain values: amount per currency, call duration, bytes
sent and received. FINANCIAL records are also indexed by account, so incoming and outgoing
transfers of one account can be paired.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from dfap.trinetra.behaviour.features import attribution, parse_ts
from dfap.trinetra.resolution.core import identifier_unit

VALUE_UNITS = {"call_duration_seconds": "s", "bytes_sent": "bytes", "bytes_received": "bytes"}


def build(case_id: str, records: list[dict], er: dict) -> dict:
    subject_of, assignment = attribution(er)
    events, accounts, day_coverage = defaultdict(list), {}, defaultdict(set)
    undated = 0
    for r in sorted(records, key=lambda x: (x["occurred_at"] or "", x["record_id"])):
        if r["case_id"] != case_id or r["quality"].get("duplicate_of"):
            continue
        if r["occurred_at"] is None:
            undated += 1
            continue
        dt = parse_ts(r["occurred_at"])
        day_coverage[r["domain"]].add(dt.date().isoformat())
        ref = {"case_id": case_id, "evidence_id": r["evidence_id"], "record_id": r["record_id"],
               "row_sha256": r["provenance"]["row_sha256"]}
        values = {}
        amount = r.get("amount") or {}
        currency = amount.get("currency") or "UNKNOWN_CURRENCY"
        try:
            if amount.get("value") is not None:
                values[f"amount:{currency}"] = float(Decimal(str(amount["value"])))
        except InvalidOperation:
            pass
        if r.get("duration_seconds") is not None and r["domain"] == "CDR":
            values["call_duration_seconds"] = float(r["duration_seconds"])
        for key in ("bytes_sent", "bytes_received"):
            if isinstance((r.get("attributes") or {}).get(key), (int, float)):
                values[key] = float(r["attributes"][key])
        sid = subject_of.get(r["record_id"])
        counterparts = sorted({assignment.get(identifier_unit(i, r)) for i in r["identifiers"]
                               if i["role"] == "TARGET" and assignment.get(identifier_unit(i, r))} - {None, sid})
        event = {"record_id": r["record_id"], "ref": ref, "domain": r["domain"], "at": r["occurred_at"],
                 "ts": dt.timestamp(), "hour": dt.hour, "weekday": dt.weekday(), "day": dt.date().isoformat(),
                 "values": values, "currency": currency, "counterparts": counterparts, "subject": sid}
        if sid is not None:
            events[sid].append(event)
        if r["domain"] == "FINANCIAL":
            for i in r["identifiers"]:
                if i["type"] != "ACCOUNT" or i["status"] != "OK":
                    continue
                slot = accounts.setdefault(i["value"], {"in": [], "out": [], "owner": None})
                slot["out" if i["role"] == "ACTOR" else "in"].append(event)
                if i["role"] == "ACTOR" and sid and slot["owner"] is None:
                    slot["owner"] = sid
    labels = {e["entity_id"]: (e.get("canonical_name") or e.get("canonical_value"), e["entity_type"])
              for e in er["entities"]}
    return {"events": dict(events), "accounts": accounts, "day_coverage": {k: v for k, v in day_coverage.items()},
            "labels": labels, "undated": undated}
