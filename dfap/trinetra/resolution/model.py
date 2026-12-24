"""Unified entity data model of the Entity Resolution Agent (typed, validated contracts).

Separate representations, never conflated:

1. raw evidence records         -> ``EvidenceRef`` (pointer to a preserved, hashed source record)
2. observed identifiers         -> ``IdentifierObservation`` (original + normalized value, status, rules)
3. candidate entities           -> ``CandidateEntity`` (a merge proposal awaiting review; not an entity)
4. resolved entities            -> ``PartyEntity`` / ``IdentifierEntity``
5. verified relationships       -> ``Relationship`` with status VERIFIED_BY_INVESTIGATOR / VERIFIED_IN_FUSION_REVIEW
6. inferred relationships       -> ``Relationship`` with status INFERRED (algorithmic, unverified)
7. disputed associations        -> ``Relationship`` with status DISPUTED

An identifier entity records ``ownership = NOT_ESTABLISHED``: a shared identifier is never a shared
human identity, and no profile carries protected or demographic attributes.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EntityType(str, Enum):
    PERSON = "PERSON"
    ORGANIZATION = "ORGANIZATION"
    PHONE = "PHONE"
    EMAIL = "EMAIL"
    FINANCIAL_ACCOUNT = "FINANCIAL_ACCOUNT"
    DEVICE = "DEVICE"
    SIM_IDENTIFIER = "SIM_IDENTIFIER"
    IP_ADDRESS = "IP_ADDRESS"
    SOCIAL_ACCOUNT = "SOCIAL_ACCOUNT"
    NETWORK_SESSION = "NETWORK_SESSION"
    ACCOUNT_USERNAME = "ACCOUNT_USERNAME"
    CASE_IDENTIFIER = "CASE_IDENTIFIER"   # investigator-supplied case labels (mapped by review, not inferred)


class ResolutionStatus(str, Enum):
    SINGLE_MENTION = "SINGLE_MENTION"
    RESOLVED = "RESOLVED"
    CONTRADICTED = "CONTRADICTED"
    SHARED_IDENTIFIER = "SHARED_IDENTIFIER"


class VerificationStatus(str, Enum):
    UNVERIFIED = "UNVERIFIED"                      # algorithmic grouping; not an established identity
    INVESTIGATOR_VERIFIED = "INVESTIGATOR_VERIFIED"
    DISPUTED = "DISPUTED"


class Outcome(str, Enum):
    VERIFIED_ASSOCIATION = "VERIFIED_ASSOCIATION"
    HIGH_CONFIDENCE_CANDIDATE = "HIGH_CONFIDENCE_CANDIDATE"
    AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"
    CONFLICTING_EVIDENCE = "CONFLICTING_EVIDENCE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REJECTED_MATCH = "REJECTED_MATCH"


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class EvidenceRef(_Model):
    case_id: str
    evidence_id: str
    record_id: str
    row_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    field: str | None = None


class IdentifierObservation(_Model):
    kind: str
    original: str | None
    normalized: str | None
    status: Literal["OK", "ASSUMED", "AMBIGUOUS", "INVALID", "MISSING"]
    rules: list[str] = Field(default_factory=list)
    note: str = ""
    ownership: Literal["NOT_ESTABLISHED"] = "NOT_ESTABLISHED"


class Mention(EvidenceRef):
    mention_id: str = Field(pattern=r"^MEN-[0-9A-F]{20}$")
    name: str
    role: str
    domain: str
    occurred_at: str | None = None


class _EntityBase(_Model):
    entity_id: str = Field(pattern=r"^ENT-[0-9A-F]{20}$")
    case_id: str
    entity_type: EntityType
    canonical_attributes: dict
    alternative_attributes: dict
    evidence_ids: list[str]
    first_seen: str | None
    last_seen: str | None
    resolution_status: ResolutionStatus
    verification_status: VerificationStatus
    confidence: dict
    entity_version: int = Field(ge=1)
    created_in_run: int | None
    modified_in_run: int | None
    lineage: dict
    match_links: list[dict]


class PartyEntity(_EntityBase):
    entity_type: Literal[EntityType.PERSON, EntityType.ORGANIZATION]
    canonical_name: str
    name_variants: dict[str, int]
    mention_ids: list[str] = Field(min_length=1)
    mentions: list[Mention] = Field(min_length=1)
    identifiers: list[dict]
    contradictions: list[dict]
    disputes: list[dict]


class IdentifierEntity(_EntityBase):
    identifier_type: str
    canonical_value: str
    units: list[str] = Field(min_length=1)
    raw_variants: dict[str, int]
    source_refs: list[dict] = Field(min_length=1)
    linked_party_entities: list[str]
    ownership: Literal["NOT_ESTABLISHED"]


class CandidateEntity(_Model):
    candidate_entity_id: str
    would_merge: list[str] = Field(min_length=2)
    review_id: str
    status: Literal["CANDIDATE_NOT_RESOLVED"]


class Relationship(_Model):
    kind: str
    status: Literal["OBSERVED_IN_SOURCE", "INFERRED", "VERIFIED_BY_INVESTIGATOR", "VERIFIED_IN_FUSION_REVIEW",
                    "DISPUTED"]


class MatchDecision(_Model):
    pair: list[str] = Field(min_length=2, max_length=2)
    outcome: Outcome
    rule: str
    model_posterior: float = Field(ge=0, le=1)
    probability_basis: Literal["MODEL_POSTERIOR_UNCALIBRATED", "CALIBRATED"]
    calibrated_probability: float | None
    features: list[dict]
    matching_attributes: list[str]
    conflicting_attributes: list[str]
    evidence_refs: list[EvidenceRef]
    explanation: str


def validate_output(output: dict) -> dict:
    """Validate every entity, candidate, relationship and decision of a resolution output."""
    counts = {"entities": 0, "decisions": 0, "relationships": 0, "candidates": 0}
    for e in output["entities"]:
        (PartyEntity if e["entity_type"] in {"PERSON", "ORGANIZATION"} else IdentifierEntity).model_validate(e)
        counts["entities"] += 1
    for d in output["pair_decisions"]:
        MatchDecision.model_validate(d)
        counts["decisions"] += 1
    for layer in output["relationships"].values():
        for r in layer:
            Relationship.model_validate(r)
            counts["relationships"] += 1
    for c in output.get("candidate_entities", []):
        CandidateEntity.model_validate(c)
        counts["candidates"] += 1
    return counts
