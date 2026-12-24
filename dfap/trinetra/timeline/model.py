"""Forensic event schema and time-uncertainty model (program Module 09).

A timeline event is derived from one accepted evidence record (M02) and never changes it. It carries:

* ``time``: the normalized UTC instant (M02's ``occurred_at``) plus what is actually known about it:
  the original text, the field it came from, the explicit offset in the original (if any), the
  source time zone declared at ingestion (if any), the precision of the original text, and an
  ``[earliest, latest]`` interval that contains the true instant under the stated assumptions.
  ``certainty`` is EXACT (second precision with an explicit or declared, unambiguous zone),
  APPROXIMATE (coarser precision, an undeclared zone, or an ambiguous local time) or UNKNOWN
  (rows whose timestamp was missing or unparseable; they are listed but never placed in order).
* entities from the entity-resolution run (actor and counterparts), domain values, and an evidence
  reference with the record's row SHA-256.

Vocabulary reused from DFAP: ``dfap.investigation.temporal_sequence.OrderingBasis`` and
``dfap.schemas.TemporalSemantics``.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dfap.investigation.temporal_sequence import OrderingBasis
from dfap.schemas import TemporalSemantics
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA

TIMELINE_VERSION = "trinetra.timeline.v1"
CATEGORY = {"CDR": "COMMUNICATION", "EMAIL": "COMMUNICATION", "SOCIAL": "COMMUNICATION", "FINANCIAL": "FINANCIAL",
            "IPDR": "NETWORK", "NETWORK_LOG": "NETWORK", "DEVICE_LOG": "DEVICE", "CASE_EVIDENCE": "CASE"}
PRECISION_SECONDS = {"SUBSECOND": 0.0, "SECOND": 1.0, "MINUTE": 60.0, "HOUR": 3600.0, "DAY": 86400.0}
# A naive time read as UTC without a declared zone can be off by any real-world offset (UTC-12..UTC+14).
UNDECLARED_EARLY, UNDECLARED_LATE = timedelta(hours=14), timedelta(hours=12)
INTERPRETATION = ("Timeline events are source records placed in time. Their order is established only to the "
                  "precision and time-zone certainty stated for each event; chronological proximity does not "
                  "establish that one event caused another, and gaps describe missing evidence, not events.")
DEFAULTS = {"duplicate_tolerance_seconds": 120, "conflict_window_hours": 26, "clock_min_pairs": 3,
            "clock_max_spread_seconds": 120, "group_by": "entity_session", "session_gap_minutes": 60,
            "relation_window_hours": 6, "max_relations_per_pair": 20, "coverage_min_gap_days": 3,
            "coverage_gap_factor": 3.0, "entity_min_events": 20, "max_gap_findings": 200}
GROUP_MODES = {"entity_session", "entity_day", "entity_pair_day"}

_OFFSET = re.compile(r"(Z|[+-]\d{2}:?\d{2})$")
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$|^\d{1,2}[/.-]\d{1,2}[/.-]\d{4}$")
_MINUTE = re.compile(r"[T ]\d{1,2}:\d{2}(Z|[+-]\d{2}:?\d{2})?$")
_HOUR = re.compile(r"[T ]\d{1,2}(Z|[+-]\d{2}:?\d{2})?$")
_FRACTION = re.compile(r":\d{2}\.\d+")


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def event_id(case_id: str, record_id: str) -> str:
    return f"TLE-{uuid.uuid5(NAMESPACE_TRINETRA, f'{case_id}|{record_id}').hex[:20].upper()}"


def precision_of(original: str) -> str:
    text = str(original).strip()
    if re.fullmatch(r"\d{13}", text) or _FRACTION.search(text):
        return "SUBSECOND"
    if re.fullmatch(r"\d{10}(\.\d+)?", text):
        return "SECOND"
    if _DATE_ONLY.match(text):
        return "DAY"
    if _MINUTE.search(text):
        return "MINUTE"
    if _HOUR.search(text) and ":" not in text:
        return "HOUR"
    return "SECOND"


def explicit_offset(original: str) -> str | None:
    text = str(original).strip()
    if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}", text):
        return "EPOCH_UTC"
    m = re.search(r" ([+-]\d{4})$", text)  # common log format
    if m:
        return m.group(1)
    if _DATE_ONLY.match(text):
        return None
    m = _OFFSET.search(text)
    return m.group(1) if m else None


def _naive(original):
    try:
        dt = datetime.fromisoformat(str(original).strip().replace(" ", "T", 1))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo is None else None


def time_model(record: dict, declared_zone: str | None) -> dict:
    """What is known about one record's time (no change to the record)."""
    ts = record.get("timestamp") or {}
    original = ts.get("original")
    value = record["occurred_at"]
    start = parse_utc(value)
    precision = precision_of(original) if original is not None else "SECOND"
    width = timedelta(seconds=PRECISION_SECONDS[precision])
    offset = explicit_offset(original) if original is not None else None
    flags, notes = [], []
    earliest, latest = start, start + width
    zone_basis = "EXPLICIT_OFFSET" if offset else None
    if offset is None:
        if declared_zone:
            zone_basis = "DECLARED_SOURCE_ZONE"
            zone = ZoneInfo(declared_zone)
            local = _naive(original) or start.astimezone(zone).replace(tzinfo=None)
            a = local.replace(tzinfo=zone, fold=0).utcoffset()
            b = local.replace(tzinfo=zone, fold=1).utcoffset()
            exists = local.replace(tzinfo=zone).astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == local
            if precision != "DAY" and a != b:
                shift = abs(a - b)
                if exists:
                    flags.append("AMBIGUOUS_LOCAL_TIME")
                    notes.append(f"{local.isoformat()} occurs twice in {declared_zone} (clock change); the UTC "
                                 f"instant may differ by {shift.total_seconds() / 3600:g} h")
                else:
                    flags.append("NONEXISTENT_LOCAL_TIME")
                    notes.append(f"{local.isoformat()} does not exist in {declared_zone} (clock change gap); the "
                                 "source clock or zone is inconsistent")
                earliest, latest = earliest - shift, latest + shift
        else:
            zone_basis = "UNDECLARED_ASSUMED_UTC"
            flags.append("TIMEZONE_UNDECLARED")
            notes.append("No offset in the source and no source time zone declared; read as UTC. The true "
                         "instant may be up to 14 h earlier or 12 h later.")
            earliest, latest = earliest - UNDECLARED_EARLY, latest + UNDECLARED_LATE
    if "year" in (ts.get("note") or ""):
        flags.append("YEAR_ASSUMED")
    end = (record.get("attributes") or {}).get("end_timestamp")
    if end:
        end_dt = parse_utc(end)
        if end_dt < start:
            flags.append("END_BEFORE_START")
            notes.append(f"Recorded end {end} is before the start; the interval is inconsistent in the source.")
        else:
            latest = max(latest, end_dt + width)
    if record.get("duration_seconds") and not end:
        latest = max(latest, start + timedelta(seconds=float(record["duration_seconds"])))
    certainty = "EXACT" if precision in {"SECOND", "SUBSECOND"} and not (
        {"TIMEZONE_UNDECLARED", "AMBIGUOUS_LOCAL_TIME", "NONEXISTENT_LOCAL_TIME"} & set(flags)) else "APPROXIMATE"
    return {"start_utc": value, "end_utc": end, "earliest_utc": iso(earliest), "latest_utc": iso(latest),
            "precision": precision, "certainty": certainty, "original": original,
            "original_field": ts.get("source_field"), "original_offset": offset,
            "declared_source_timezone": declared_zone, "zone_basis": zone_basis,
            "normalization_status": ts.get("status"), "normalization_note": ts.get("note") or "",
            "semantics": TemporalSemantics.OBSERVED_TIMESTAMP, "flags": flags, "notes": notes}


def untimed_event(case_id: str, row: dict) -> dict:
    """A source row whose timestamp was missing or unparseable (M02 quarantine). Never placed in order."""
    return {"event_id": f"TLU-{uuid.uuid5(NAMESPACE_TRINETRA, f'{case_id}|{row['quarantine_id']}').hex[:20].upper()}",
            "case_id": case_id, "event_type": "UNTIMED_SOURCE_ROW", "domain": row.get("domain"),
            "time": {"certainty": "UNKNOWN", "semantics": TemporalSemantics.UNKNOWN_TIMESTAMP,
                     "ordering_basis": OrderingBasis.UNRESOLVED.value, "reason": row["reason_code"],
                     "detail": row["detail"]},
            "evidence_ref": {"case_id": case_id, "evidence_id": row["evidence_id"], "record_id": None,
                             "pointer": row.get("pointer"), "quarantine_id": row["quarantine_id"]},
            "note": "The source row was not accepted as a record because its timestamp is missing or unusable; "
                    "its content is not reconstructed and it is not placed in the chronology."}
