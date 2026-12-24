"""Common TRINETRA evidence schema consumed by every downstream agent.

One ``EvidenceRecord`` is produced per accepted source record. It keeps the
original field strings (``raw_fields``) beside the normalized values, and
every normalization that relied on an assumption carries its status. The
record ID is deterministic: ``uuid5(evidence_id, record_index)``.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field

from dfap.trinetra.evidence import mappings as m
from dfap.trinetra.evidence import normalize as n

EVIDENCE_SCHEMA_VERSION = "trinetra.evidence.v1"
NAMESPACE_TRINETRA = uuid.UUID("1f6d3f0e-5d0a-5c4b-9e4a-7452494e4554")
RECORD_ID_FIELDS = {"call_id", "session_id", "transaction_id", "post_id", "item_id"}


def evidence_id_for(case_id: str, source_sha256: str) -> str:
    return f"EVD-{uuid.uuid5(NAMESPACE_TRINETRA, f'{case_id}:{source_sha256}').hex[:20].upper()}"


def record_id_for(evidence_id: str, index: int) -> str:
    return f"REC-{uuid.uuid5(NAMESPACE_TRINETRA, f'{evidence_id}:{index}').hex[:20].upper()}"


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IngestionOptions:
    declared_domain: str | None = None
    source_timezone: str | None = None
    day_first: bool | None = None
    reference_year: int | None = None
    default_country_code: str | None = None
    default_currency: str | None = None
    field_overrides: dict = field(default_factory=dict)

    def to_dict(self):
        return {"declared_domain": self.declared_domain, "source_timezone": self.source_timezone,
                "day_first": self.day_first, "reference_year": self.reference_year,
                "default_country_code": self.default_country_code,
                "default_currency": self.default_currency, "field_overrides": dict(self.field_overrides)}


@dataclass
class BuildOutcome:
    record: dict | None
    rejection: tuple[str, str] | None = None  # (reason_code, detail)


def build_record(*, raw, schema: m.DomainSchema, field_map: dict, case_id: str, evidence_id: str,
                 source_name: str, source_sha256: str, options: IngestionOptions, job_id: str,
                 ingested_at: str, mapping_status: str) -> BuildOutcome:
    """Validate and normalize one ``RawRecord`` into the common schema."""
    if raw.fields is None:
        return BuildOutcome(None, (raw.error.split(":", 1)[0], raw.error))
    fields = raw.fields
    row_sha256 = sha256_text(canonical_json({"source_sha256": source_sha256, "pointer": raw.pointer,
                                             "fields": fields}))
    warnings, missing_required, missing_optional = [], [], []
    identifiers, names, attributes, normalization = [], [], {}, {}
    occurred_at, ts_info, amount, duration = None, None, None, None
    currency_hint = None

    for spec in schema.fields:
        source = field_map.get(spec.name)
        value = fields.get(source) if source else None
        if n.is_missing(value):
            (missing_required if spec.name in schema.required else missing_optional).append(spec.name)
            continue
        if spec.kind == "TIMESTAMP":
            result = n.normalize_timestamp(value, options.source_timezone, options.day_first,
                                           options.reference_year)
            if result.status in {"INVALID", "AMBIGUOUS"}:
                if spec.name == "timestamp":
                    return BuildOutcome(None, ("INVALID_TIMESTAMP" if result.status == "INVALID"
                                               else "AMBIGUOUS_TIMESTAMP", f"{source}: {result.note}"))
                warnings.append(f"{spec.name}: {result.note}")
                continue
            if spec.name == "timestamp":
                occurred_at = result.value
                ts_info = {"original": value, "status": result.status, "note": result.note,
                           "source_field": source}
            else:
                attributes[spec.name] = result.value
        elif spec.kind in ("IDENT", "NAME"):
            values = n.split_multi(value) if spec.multi else [value]
            for item in values:
                result = n.normalize_identifier(spec.identifier, item, options.default_country_code)
                if result.status == "INVALID":
                    if spec.name in schema.required:
                        return BuildOutcome(None, ("INVALID_IDENTIFIER", f"{source}: {result.note}"))
                    warnings.append(f"{spec.name}: {result.note}")
                    continue
                entry = {"type": spec.identifier, "value": result.value, "original": item,
                         "field": spec.name, "source_field": source, "role": spec.role,
                         "status": result.status}
                if result.note:
                    entry["note"] = result.note
                (names if spec.kind == "NAME" else identifiers).append(entry)
                display = n.email_display_name(item) if spec.identifier == m.EMAIL_ADDR else None
                if display:
                    names.append({"type": m.PERSON, "value": display, "original": item,
                                  "field": f"{spec.name}_display_name", "source_field": source,
                                  "role": spec.role, "status": "OK",
                                  "note": "display name in address header; not verified identity"})
        elif spec.kind == "AMOUNT":
            result, currency_hint = n.normalize_amount(value, options.default_currency)
            if result.status == "INVALID":
                return BuildOutcome(None, ("INVALID_AMOUNT", f"{source}: {result.note}"))
            amount = {"value": result.value, "original": value, "note": result.note}
        elif spec.kind == "CURRENCY":
            result = n.normalize_currency(value, options.default_currency)
            normalization["currency"] = {"original": value, "value": result.value, "status": result.status,
                                         "note": result.note}
        elif spec.kind == "DURATION":
            result = n.normalize_duration(value)
            if result.status == "INVALID":
                return BuildOutcome(None, ("INVALID_DURATION", f"{source}: {result.note}"))
            duration = result.value
        elif spec.kind == "INTEGER":
            result = n.normalize_integer(value)
            if result.status == "INVALID":
                warnings.append(f"{spec.name}: {result.note}")
                continue
            attributes[spec.name] = result.value
        else:
            attributes[spec.name] = str(value).strip()

    if missing_required:
        return BuildOutcome(None, ("MISSING_REQUIRED_FIELD", ", ".join(missing_required)))

    if amount is not None:
        currency = normalization.pop("currency", None)
        if currency is None and currency_hint is not None:
            currency = {"original": None, "value": currency_hint.value, "status": currency_hint.status,
                        "note": currency_hint.note or "from amount symbol"}
        if currency is None:
            fallback = n.normalize_currency(None, options.default_currency)
            currency = {"original": None, "value": fallback.value, "status": fallback.status,
                        "note": fallback.note}
        amount.update({"currency": currency["value"], "currency_status": currency["status"],
                       "currency_note": currency.get("note", "")})
        if currency["status"] in {"MISSING", "AMBIGUOUS", "INVALID"}:
            warnings.append(f"currency {currency['status'].lower()}: amount kept without currency")

    if ts_info and ts_info["status"] == "ASSUMED":
        warnings.append(f"timestamp: {ts_info['note']}")

    # Exact-content fingerprint used for duplicate detection across sources.
    content = {"domain": schema.domain, "occurred_at": occurred_at,
               "ids": sorted((i["type"], i["role"], i["value"]) for i in identifiers),
               "names": sorted((x["type"], x["role"], x["value"].lower()) for x in names),
               "amount": amount and (amount["value"], amount["currency"]), "duration": duration,
               "attributes": {k: v for k, v in attributes.items() if k not in RECORD_ID_FIELDS}}
    record_index = raw.index
    record = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "record_id": record_id_for(evidence_id, record_index),
        "case_id": case_id, "evidence_id": evidence_id, "record_index": record_index,
        "pointer": raw.pointer, "domain": schema.domain, "event_type": m.EVENT_TYPES[schema.domain],
        "occurred_at": occurred_at, "timestamp": ts_info or {"status": "MISSING"},
        "duration_seconds": duration, "amount": amount,
        "identifiers": identifiers, "names": names, "attributes": attributes,
        "raw_fields": {k: v for k, v in fields.items()},
        "quality": {"missing_optional": missing_optional, "warnings": warnings, "duplicate_of": None,
                    "duplicate_kind": None},
        "provenance": {"source_name": source_name, "source_sha256": source_sha256, "row_sha256": row_sha256,
                       "mapping_status": mapping_status, "mapping_version": m.MAPPING_VERSION,
                       "field_map": field_map, "log_format": raw.log_format, "job_id": job_id,
                       "ingested_at": ingested_at},
        "interpretation": "OBSERVED_SOURCE_RECORD_NOT_VERIFIED_REAL_WORLD_FACT",
    }
    record["_content_hash"] = sha256_text(canonical_json(content))
    return BuildOutcome(record)
