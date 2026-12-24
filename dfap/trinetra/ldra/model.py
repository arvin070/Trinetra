"""Legal Data Request Agent (program Module 10): vocabulary, lifecycle and parameters.

LDRA prepares requests; it never sends one. Every request moves through the lifecycle below by an
identified human action, and issuance happens outside TRINETRA (``ISSUED_MANUALLY`` records that it did).
"""
from __future__ import annotations

import re
import uuid

from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA

LDRA_VERSION = "trinetra.ldra.v2"  # v1 = the Module 04 drafting-only adapter

DRAFT, UNDER_REVIEW, APPROVED, REJECTED = "DRAFT", "UNDER_REVIEW", "APPROVED", "REJECTED"
ISSUED_MANUALLY, RESPONSE_RECEIVED, CLOSED = "ISSUED_MANUALLY", "RESPONSE_RECEIVED", "CLOSED"
STATUSES = (DRAFT, UNDER_REVIEW, APPROVED, REJECTED, ISSUED_MANUALLY, RESPONSE_RECEIVED, CLOSED)
TRANSITIONS = {
    DRAFT: {UNDER_REVIEW, CLOSED},
    UNDER_REVIEW: {APPROVED, REJECTED, DRAFT},          # DRAFT = revision requested
    APPROVED: {ISSUED_MANUALLY, CLOSED},                 # CLOSED = withdrawn before issue
    REJECTED: {CLOSED},
    ISSUED_MANUALLY: {RESPONSE_RECEIVED, CLOSED},        # CLOSED = no response / withdrawn
    RESPONSE_RECEIVED: {RESPONSE_RECEIVED, CLOSED},      # further (partial) responses may follow
    CLOSED: set(),
}
# A document of a request in one of these states, at its approved version, is an approved document.
APPROVED_STATES = {APPROVED, ISSUED_MANUALLY, RESPONSE_RECEIVED, CLOSED}

# Minimal record categories per dataset. "all" is never offered and is flagged as excessive scope.
CATEGORIES = {
    "CDR": {"call_detail_records": "Voice and SMS records: time, parties, duration and serving cell",
            "subscriber_information": "Registered subscriber details for the identifier",
            "cell_site_location": "Serving cell identifiers and locations for the listed records"},
    "IPDR": {"ip_session_records": "IP session records: time, addresses, ports and volumes",
             "subscriber_information": "Registered subscriber details for the identifier"},
    "BANK": {"account_statement": "Account statement: dated transactions with counterparties and amounts",
             "kyc_information": "Account holder identification (KYC) details",
             "beneficiary_details": "Beneficiary account details for listed transactions"},
    "SOCIAL": {"account_activity_log": "Account activity log: dated logins and actions with IP addresses",
               "subscriber_information": "Registered account details"},
}
DOMAIN_DATASET = {"CDR": "CDR", "IPDR": "IPDR", "FINANCIAL": "BANK", "SOCIAL": "SOCIAL"}
DATASET_DOMAIN = {"CDR": "CDR", "IPDR": "IPDR", "BANK": "FINANCIAL", "SOCIAL": "SOCIAL"}
IDENTIFIER_TARGET = {"PHONE": "PHONE_NUMBER", "ACCOUNT": "BANK_ACCOUNT", "IP_ADDRESS": "IP_ADDRESS",
                     "IMEI": "IMEI", "EMAIL": "EMAIL", "SOCIAL_HANDLE": "SOCIAL_HANDLE", "USERNAME": "SOCIAL_HANDLE"}
TARGET_IDENTIFIER = {"PHONE_NUMBER": "PHONE", "PHONE": "PHONE", "BANK_ACCOUNT": "ACCOUNT", "IP_ADDRESS": "IP_ADDRESS",
                     "IP": "IP_ADDRESS", "IMEI": "IMEI", "EMAIL": "EMAIL", "SOCIAL_HANDLE": "SOCIAL_HANDLE",
                     "ACCOUNT_ID": "ACCOUNT"}

OBJECTIVES = {
    "COMPLETE_SOURCE_COVERAGE": "Complete the record of activity for a period in which a regular source has no "
                                "records",
    "COMPLETE_ENTITY_OBSERVATION": "Establish whether an entity's regular activity continued during an "
                                   "unobserved period",
    "RESOLVE_TIMESTAMP_CONFLICT": "Establish the correct time of an event that two sources record differently",
    "TRACE_FUNDS_ONWARD": "Establish how funds received by an account referenced in the evidence were used",
}

# Manual issuance methods TRINETRA can record (it performs none of them).
MANUAL_METHODS = {"REGISTERED_POST", "COURIER", "IN_PERSON", "MANUAL_PORTAL", "OFFICIAL_EMAIL_SENT_MANUALLY",
                  "GOVERNMENT_GATEWAY_MANUAL", "OTHER_MANUAL"}

DEFAULTS = {"max_window_days": 31, "conflict_margin_minutes": 60, "funds_follow_days": 7,
            "max_recommendations": 100, "max_questions": 100, "max_anomaly_questions": 20,
            "scope_slack_days": 1}

# Statutory-looking text. The agent never writes such text itself; in human text it is a warning
# (legal references belong in the legally reviewed template and the approver's authorization fields).
LEGAL_REFERENCE = re.compile(r"(\bsection\s+\d+|\bsec\.\s*\d+|\bu/s\b|§|\barticle\s+\d+|\bact,?\s+(of\s+)?\d{4}\b|"
                             r"\brule\s+\d+\b|\bclause\s+\d+)", re.IGNORECASE)

DISCLAIMER = ("TRINETRA prepared this document from case evidence. TRINETRA does not issue, sign or send legal "
              "requests and is not a legal authority. Any issue of this request is made by an authorized "
              "person outside TRINETRA, under the authority stated in the authorization section.")


def uid(prefix: str, *parts) -> str:
    return f"{prefix}-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join(str(p) for p in parts)).hex[:20].upper()}"
