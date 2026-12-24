"""Entity Resolution Agent (specialist A03, module M02)."""
from __future__ import annotations

from dfap.trinetra.agents.base import (
    AgentDescriptor, AgentResult, BaseAgent, Claim, EpistemicStatus, EvidenceRef,
)
from dfap.trinetra.resolution.core import ER_VERSION, resolve


class EntityResolutionAgent(BaseAgent):
    descriptor = AgentDescriptor(
        agent_id="A03-ENTITY-RESOLUTION", name="Entity Resolution Agent", version=ER_VERSION,
        capability="ENTITY_RESOLUTION", required_permission="VERIFY_EVIDENCE",
        description="Resolves people, organizations, phones, emails, accounts, IPs, devices and social accounts "
                    "within one case; ambiguous merges are routed to investigator review.",
        consumes="trinetra.evidence.v1 records of one case + investigator merge/split operations",
        produces="trinetra.entity-resolution.v1 document")

    def __init__(self, record_source):
        self.record_source = record_source

    def run(self, context, payload):
        records = self.record_source(context.case_id)
        extra = {k: payload[k] for k in ("previous", "run_version", "external_must", "external_conflicts",
                                          "calibrator", "should_stop", "progress", "review_actions") if k in payload}
        output = resolve(context.case_id, records, payload.get("operations") or [], payload.get("parameters"),
                         **extra)
        claims = []
        for entity in output["entities"]:
            if entity["entity_type"] not in {"PERSON", "ORGANIZATION"} or len(entity["mention_ids"]) < 2:
                continue
            refs = tuple(EvidenceRef(m["case_id"], m["evidence_id"], m["record_id"], m["row_sha256"])
                         for m in entity["mentions"][:50])
            status = EpistemicStatus.CONTRADICTED if entity["contradictions"] else EpistemicStatus.INFERRED
            claims.append(Claim(entity["entity_id"],
                                f"{len(entity['mention_ids'])} mentions resolved to {entity['canonical_name']}",
                                status, refs, entity["confidence"], bool(entity["contradictions"])))
        unit_refs = {}
        for entity in output["entities"]:
            for m in entity.get("mentions", []):
                unit_refs.setdefault(m["mention_id"], []).append(m)
            for unit in entity.get("units", []):
                unit_refs.setdefault(unit, []).extend(r for r in entity["source_refs"])
        for item in output["review_queue"]:
            refs = tuple(EvidenceRef(r["case_id"], r["evidence_id"], r["record_id"], r["row_sha256"])
                         for unit in item["units"] for r in unit_refs.get(unit, [])[:10])
            claims.append(Claim(item["review_id"], f"{item['kind']}: {' / '.join(item['units'])}",
                                EpistemicStatus.UNCERTAIN, refs, {"probability": item.get("probability")}, True))
        return AgentResult(self.descriptor.agent_id, self.descriptor.version, context.case_id, context.request_id,
                           output, claims, bool(output["review_queue"]), list(output["limitations"]))
