"""Digital Footprint Fusion Agent (specialist A12, module M11)."""
from __future__ import annotations

from dfap.trinetra.agents.base import (
    AgentDescriptor, AgentResult, BaseAgent, Claim, EpistemicStatus, EvidenceRef,
)
from dfap.trinetra.fusion.calibration import apply_calibration
from dfap.trinetra.fusion.core import FUSION_VERSION, fuse

_STATUS = {"CONFIRMED": EpistemicStatus.OBSERVED, "CONFIRMED_BY_REVIEW": EpistemicStatus.INFERRED,
           "INFERRED": EpistemicStatus.INFERRED, "CANDIDATE": EpistemicStatus.UNCERTAIN,
           "CONTRADICTED": EpistemicStatus.CONTRADICTED}


class DigitalFootprintFusionAgent(BaseAgent):
    descriptor = AgentDescriptor(
        agent_id="A12-DIGITAL-FOOTPRINT-FUSION", name="Digital Footprint Fusion Agent", version=FUSION_VERSION,
        capability="CROSS_DOMAIN_FUSION", required_permission="VERIFY_EVIDENCE",
        description="Correlates normalized multi-domain evidence into case-specific digital footprints with "
                    "confirmed, inferred, candidate, rejected and contradicted relationships.",
        consumes="trinetra.evidence.v1 records of one case + investigator fusion reviews",
        produces="trinetra.fusion.v1 document")

    def __init__(self, record_source, calibrator=None):
        # record_source(case_id) -> list of evidence records already scoped to that case
        self.record_source, self.calibrator = record_source, calibrator

    def run(self, context, payload):
        records = self.record_source(context.case_id)
        output = fuse(context.case_id, records, payload.get("reviews") or {}, payload.get("parameters"))
        apply_calibration(output, payload.get("calibrator", self.calibrator))
        claims = []
        for c in output["correlations"]:
            status = _STATUS.get(c["status"])
            if status is None or c["type"] in {"OBSERVED_WITH"}:
                continue
            refs = tuple(EvidenceRef(r["case_id"], r["evidence_id"], r["record_id"], r["row_sha256"])
                         for r in c["source_refs"][:50])
            claims.append(Claim(c["correlation_id"], f"{c['type']}: {c['source']} ~ {c['target']}", status, refs,
                                c.get("confidence"), bool(c.get("review_required"))))
        limitations = list(output["limitations"])
        if not records:
            limitations.append("No processed evidence records in this case; nothing was fused.")
        return AgentResult(self.descriptor.agent_id, self.descriptor.version, context.case_id, context.request_id,
                           output, claims, bool(output["review_queue"]), limitations)
