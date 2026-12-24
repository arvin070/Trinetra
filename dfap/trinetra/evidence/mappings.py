"""Domain schema registry and deterministic field-mapping detection.

Each domain declares canonical fields, the header synonyms that map to them
(including every legacy DFAP column name accepted by ``dfap.validation``), the
identifier type a field carries and its role. Detection is a transparent
score over header matches; ambiguous or weak detection is reported, never
silently resolved, and an investigator-declared domain always wins.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

MAPPING_VERSION = "trinetra.mapping.v1"

DOMAINS = ("CDR", "IPDR", "FINANCIAL", "SOCIAL", "DEVICE_LOG", "NETWORK_LOG", "EMAIL", "CASE_EVIDENCE")
DOMAIN_ALIASES = {"BANK": "FINANCIAL", "BANKING": "FINANCIAL", "TRANSACTION": "FINANCIAL",
                  "DEVICE": "DEVICE_LOG", "NETWORK": "NETWORK_LOG", "MAIL": "EMAIL",
                  "CASE": "CASE_EVIDENCE"}
EVENT_TYPES = {"CDR": "CALL", "IPDR": "IP_SESSION", "FINANCIAL": "TRANSACTION", "SOCIAL": "SOCIAL",
               "DEVICE_LOG": "DEVICE_EVENT", "NETWORK_LOG": "NETWORK_EVENT", "EMAIL": "EMAIL_MESSAGE",
               "CASE_EVIDENCE": "CASE_ITEM"}

# Identifier kinds understood by normalization and downstream agents.
PHONE, EMAIL_ADDR, IP, DEVICE, IMEI, IMSI, ACCOUNT, HANDLE, USERNAME, MAC, CELL, HOST, MESSAGE = (
    "PHONE", "EMAIL", "IP_ADDRESS", "DEVICE_ID", "IMEI", "IMSI", "ACCOUNT", "SOCIAL_HANDLE",
    "USERNAME", "MAC_ADDRESS", "CELL_ID", "HOSTNAME", "MESSAGE_ID")
PERSON, ORG = "PERSON_NAME", "ORGANIZATION_NAME"
ACTOR, TARGET, ATTR = "ACTOR", "TARGET", "ATTRIBUTE"


@dataclass(frozen=True)
class FieldSpec:
    name: str
    synonyms: tuple[str, ...]
    kind: str = "TEXT"          # TIMESTAMP, DURATION, AMOUNT, CURRENCY, INTEGER, TEXT, IDENT, NAME
    identifier: str | None = None
    role: str = ATTR
    multi: bool = False         # value may list several identifiers (e.g. email To:)


@dataclass(frozen=True)
class DomainSchema:
    domain: str
    fields: tuple[FieldSpec, ...]
    required: tuple[str, ...]
    signature: tuple[str, ...] = ()  # fields that strongly indicate this domain

    def spec(self, name):
        return next(f for f in self.fields if f.name == name)


def _f(name, *synonyms, **kw):
    return FieldSpec(name, tuple(dict.fromkeys((name,) + synonyms)), **kw)


TS = _f("timestamp", "time", "datetime", "date_time", "event_time", "call_time", "txn_time", "created_at",
        "start_time", "start", "occurred_at", "logged_at", "sent_at", "date", "ts", "collected_at",
        kind="TIMESTAMP")
END = _f("end_timestamp", "end_time", "stop_time", "end", "session_end", kind="TIMESTAMP")
SRC_IP = _f("source_ip", "src_ip", "client_ip", "ip", "ip_address", "sender_ip", "login_ip", "remote_addr", "src",
            kind="IDENT", identifier=IP, role=ACTOR)
DST_IP = _f("destination_ip", "dst_ip", "dest_ip", "server_ip", "remote_ip", "dst", kind="IDENT", identifier=IP,
            role=TARGET)
DEVICE_F = _f("device_id", "device", "handset_id", "device_identifier", "asset_id", kind="IDENT",
              identifier=DEVICE, role=ACTOR)
IMEI_F = _f("imei", "handset_imei", kind="IDENT", identifier=IMEI, role=ACTOR)
IMSI_F = _f("imsi", kind="IDENT", identifier=IMSI, role=ACTOR)
SUBNET = _f("ip_subnet", "subnet")

SCHEMAS = {
    "CDR": DomainSchema("CDR", (
        TS, END,
        _f("caller", "caller_num", "calling_number", "a_party", "a_number", "caller_number", "source_phone",
           "from_number", "msisdn", "actor_id", kind="IDENT", identifier=PHONE, role=ACTOR),
        _f("callee", "receiver_num", "called_number", "b_party", "b_number", "callee_number",
           "destination_phone", "to_number", "target_id", kind="IDENT", identifier=PHONE, role=TARGET),
        _f("duration", "duration_sec", "call_duration", "duration_seconds", kind="DURATION"),
        _f("caller_name", "actor_name", "subscriber_name", kind="NAME", identifier=PERSON, role=ACTOR),
        _f("cell_id", "tower_id", "cell", "cgi", "lac_cell", kind="IDENT", identifier=CELL),
        IMEI_F, IMSI_F, DEVICE_F, _f("call_type", "direction", "service_type"), _f("call_id", "record_id"),
        SUBNET,
    ), required=("timestamp", "caller"), signature=("callee", "duration", "cell_id", "call_type")),
    "IPDR": DomainSchema("IPDR", (
        TS, END,
        _f("subscriber", "user_id", "msisdn", "subscriber_id", "actor_id", kind="IDENT", identifier=USERNAME,
           role=ACTOR),
        SRC_IP, DST_IP,
        _f("source_port", "src_port", "sport", kind="INTEGER"),
        _f("destination_port", "dst_port", "dport", "dest_port", kind="INTEGER"),
        _f("protocol", "proto"),
        _f("bytes_sent", "bytes_up", "uplink_bytes", "bytes_out", kind="INTEGER"),
        _f("bytes_received", "bytes_down", "downlink_bytes", "bytes_in", kind="INTEGER"),
        _f("subscriber_name", "actor_name", kind="NAME", identifier=PERSON, role=ACTOR),
        IMEI_F, DEVICE_F, _f("session_id", "record_id"), SUBNET,
    ), required=("timestamp", "source_ip"), signature=("destination_ip", "bytes_sent", "bytes_received",
                                                      "session_id", "destination_port")),
    "FINANCIAL": DomainSchema("FINANCIAL", (
        TS,
        _f("from_account", "sender_acc", "sender_account", "debit_account", "payer_account", "source_account",
           "account", "account_number", "actor_id", "upi_id", kind="IDENT", identifier=ACCOUNT, role=ACTOR),
        _f("to_account", "beneficiary_acc", "beneficiary_account", "credit_account", "payee_account",
           "destination_account", "target_id", kind="IDENT", identifier=ACCOUNT, role=TARGET),
        _f("amount", "transaction_amount", "txn_amount", "value", kind="AMOUNT"),
        _f("currency", "currency_code", "ccy", kind="CURRENCY"),
        _f("account_holder", "sender_name", "payer_name", "customer_name", "actor_name", kind="NAME",
           identifier=PERSON, role=ACTOR),
        _f("beneficiary_name", "payee_name", "receiver_name", kind="NAME", identifier=PERSON, role=TARGET),
        _f("institution", "bank_name", "bank", kind="NAME", identifier=ORG),
        _f("phone", "registered_mobile", "mobile", "phone_number", "customer_phone", kind="IDENT",
           identifier=PHONE, role=ACTOR),
        _f("email", "customer_email", "registered_email", kind="IDENT", identifier=EMAIL_ADDR, role=ACTOR),
        _f("channel", "payment_channel", "mode"), _f("transaction_id", "txn_id", "reference", "utr"),
        SRC_IP, DEVICE_F, SUBNET,
    ), required=("timestamp", "from_account", "amount"), signature=("to_account", "amount", "currency",
                                                                    "transaction_id")),
    "SOCIAL": DomainSchema("SOCIAL", (
        TS,
        _f("account_handle", "user_handle", "handle", "username", "screen_name", "profile", "actor_id",
           kind="IDENT", identifier=HANDLE, role=ACTOR),
        _f("target_handle", "mentioned_user", "recipient_handle", "reply_to", "target_id", kind="IDENT",
           identifier=HANDLE, role=TARGET),
        _f("platform", "network", "service"),
        _f("action", "activity", "interaction_type", "event"),
        _f("display_name", "actor_name", "profile_name", "full_name", kind="NAME", identifier=PERSON, role=ACTOR),
        _f("phone", "phone_number", "linked_phone", kind="IDENT", identifier=PHONE, role=ACTOR),
        _f("email", "linked_email", kind="IDENT", identifier=EMAIL_ADDR, role=ACTOR),
        _f("post_id", "record_id", "content_id"), SRC_IP, DEVICE_F, SUBNET,
    ), required=("timestamp", "account_handle"), signature=("platform", "target_handle", "post_id",
                                                            "display_name")),
    "DEVICE_LOG": DomainSchema("DEVICE_LOG", (
        TS, DEVICE_F,
        _f("hostname", "host", "computer_name", kind="IDENT", identifier=HOST, role=ACTOR),
        _f("username", "user", "account_name", "logon_user", kind="IDENT", identifier=USERNAME, role=ACTOR),
        _f("mac_address", "mac", kind="IDENT", identifier=MAC, role=ACTOR),
        _f("event", "event_type", "action", "message", "event_id"),
        _f("severity", "level", "priority"), _f("process", "program", "app", "application"),
        SRC_IP, IMEI_F,
    ), required=("timestamp",), signature=("hostname", "mac_address", "severity", "process")),
    "NETWORK_LOG": DomainSchema("NETWORK_LOG", (
        TS, SRC_IP, DST_IP,
        _f("source_port", "src_port", "sport", kind="INTEGER"),
        _f("destination_port", "dst_port", "dport", "dest_port", kind="INTEGER"),
        _f("protocol", "proto"), _f("action", "verdict", "disposition", "status"),
        _f("bytes", "bytes_total", "size", kind="INTEGER"),
        _f("url", "request", "uri", "path"), _f("user_agent", "agent"),
        _f("username", "user", "remote_user", kind="IDENT", identifier=USERNAME, role=ACTOR),
        _f("hostname", "host", kind="IDENT", identifier=HOST),
    ), required=("timestamp", "source_ip"), signature=("action", "url", "user_agent", "protocol")),
    "EMAIL": DomainSchema("EMAIL", (
        TS,
        _f("sender", "from", "from_address", "sender_email", "mail_from", kind="IDENT", identifier=EMAIL_ADDR,
           role=ACTOR),
        _f("recipients", "to", "to_address", "recipient", "rcpt_to", kind="IDENT", identifier=EMAIL_ADDR,
           role=TARGET, multi=True),
        _f("cc", "carbon_copy", kind="IDENT", identifier=EMAIL_ADDR, role=TARGET, multi=True),
        _f("bcc", kind="IDENT", identifier=EMAIL_ADDR, role=TARGET, multi=True),
        _f("message_id", "msg_id", "internet_message_id", kind="IDENT", identifier=MESSAGE),
        _f("subject", "title"),
        _f("sender_name", "from_name", "display_name", kind="NAME", identifier=PERSON, role=ACTOR),
        _f("attachment_count", "attachments", kind="INTEGER"),
        _f("size_bytes", "size", kind="INTEGER"), SRC_IP,
    ), required=("timestamp", "sender"), signature=("recipients", "message_id", "subject", "cc")),
    "CASE_EVIDENCE": DomainSchema("CASE_EVIDENCE", (
        TS,
        _f("item_id", "exhibit_id", "evidence_ref", "item", "exhibit"),
        _f("description", "notes", "summary"),
        _f("collected_by", "officer", "submitted_by"),
        _f("location", "seized_at", "place"),
        _f("person_name", "subject_name", "name", kind="NAME", identifier=PERSON, role=ACTOR),
        _f("organization", "company", "org", kind="NAME", identifier=ORG),
        # Identifiers listed on an exhibit are attributed to the exhibit's subject (ACTOR).
        _f("phone", "phone_number", "mobile", kind="IDENT", identifier=PHONE, role=ACTOR),
        _f("email", "email_address", kind="IDENT", identifier=EMAIL_ADDR, role=ACTOR),
        _f("account", "account_number", kind="IDENT", identifier=ACCOUNT, role=ACTOR),
        SRC_IP, DEVICE_F, IMEI_F,
    ), required=("item_id",), signature=("item_id", "description", "collected_by", "location")),
}


def normalize_header(header: str) -> str:
    text = re.sub(r"[^0-9a-z]+", "_", str(header).strip().lower())
    return text.strip("_")


def canonical_domain(domain: str | None) -> str | None:
    if domain is None:
        return None
    value = str(domain).strip().upper()
    value = DOMAIN_ALIASES.get(value, value)
    return value if value in SCHEMAS else None


@dataclass
class MappingResult:
    domain: str | None
    field_map: dict            # canonical field -> source header
    confidence: float
    status: str                # DECLARED, DETECTED, AMBIGUOUS, UNDETECTED
    candidates: list = field(default_factory=list)
    unmapped_headers: list = field(default_factory=list)
    missing_required: list = field(default_factory=list)

    def to_dict(self):
        return {"domain": self.domain, "field_map": self.field_map, "confidence": round(self.confidence, 4),
                "status": self.status, "candidates": self.candidates,
                "unmapped_headers": self.unmapped_headers, "missing_required": self.missing_required,
                "mapping_version": MAPPING_VERSION}


def map_fields(schema: DomainSchema, headers: list[str], overrides: dict | None = None) -> tuple[dict, list]:
    """Map source headers to canonical fields: explicit overrides, then synonym order."""
    norm = {}
    for h in headers:
        norm.setdefault(normalize_header(h), h)
    field_map, used = {}, set()
    for canonical, source in (overrides or {}).items():
        if canonical in {f.name for f in schema.fields} and source in headers:
            field_map[canonical] = source
            used.add(source)
    for spec in schema.fields:
        if spec.name in field_map:
            continue
        for synonym in spec.synonyms:
            source = norm.get(synonym)
            if source is not None and source not in used:
                field_map[spec.name] = source
                used.add(source)
                break
    return field_map, [h for h in headers if h not in used]


def detect_mapping(headers: list[str], declared_domain: str | None = None,
                   overrides: dict | None = None) -> MappingResult:
    """Score every domain; explicit declaration short-circuits detection."""
    declared = canonical_domain(declared_domain)
    if declared_domain and declared is None:
        return MappingResult(None, {}, 0.0, "UNDETECTED", unmapped_headers=list(headers))
    scored = []
    for name, schema in SCHEMAS.items():
        if declared and name != declared:
            continue
        field_map, unmapped = map_fields(schema, headers, overrides)
        missing = [r for r in schema.required if r not in field_map]
        required_cov = 1 - len(missing) / len(schema.required)
        signature = (sum(1 for s in schema.signature if s in field_map) / len(schema.signature)
                     if schema.signature else 0.0)
        coverage = len(headers) and (len(headers) - len(unmapped)) / len(headers)
        score = 0.5 * required_cov + 0.3 * signature + 0.2 * coverage
        scored.append((score, name, field_map, unmapped, missing))
    scored.sort(key=lambda s: (-s[0], s[1]))
    candidates = [{"domain": s[1], "score": round(s[0], 4), "missing_required": s[4]} for s in scored[:3]]
    best = scored[0]
    if declared:
        status = "DECLARED"
    elif best[4] or best[0] < 0.55:
        status = "UNDETECTED"
    elif len(scored) > 1 and best[0] - scored[1][0] < 0.05:
        status = "AMBIGUOUS"
    else:
        status = "DETECTED"
    domain = best[1] if status in {"DECLARED", "DETECTED"} else None
    return MappingResult(domain, best[2] if domain else {}, best[0], status, candidates,
                         best[3] if domain else list(headers), best[4] if domain else [])
