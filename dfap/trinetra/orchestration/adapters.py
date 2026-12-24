"""Adapters that expose existing TRINETRA/DFAP implementations through the standard agent interface.

Operational (implemented and tested):
* Digital Footprint Fusion Agent  -> FusionService (M03)
* Entity Resolution Agent         -> EntityResolutionService
* Evidence Verification Agent     -> deterministic re-verification of stored evidence and records
* Legal Data Request Agent (LDRA) -> LDRM RequestService, DRAFT creation only

Later modules added Link Analysis (M06), Behaviour Analysis (M07), Anomaly
Detection (M08), Timeline Reconstruction (M09), Evidence Gap Identification and
LDRA drafting (M10), findings verification (M11) and the Forensic Reporting
Agent (M12). No agent is registered as PENDING_IMPLEMENTATION any more; the
registry still supports pending registrations for future capabilities.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from dfap.trinetra.errors import ValidationFailed
from dfap.trinetra.orchestration.agent import InvestigationAgent, now_iso
from dfap.trinetra.orchestration.contracts import (
    AgentInput, AgentOutput, AgentSpec, ApprovalKind, ApprovalRequestSpec, EvidenceRefModel, Finding,
    FindingStatus, HealthReport, HealthStatus, ResourceRequirements,
)

_FUSION_STATUS = {"CONFIRMED": FindingStatus.OBSERVED, "CONFIRMED_BY_REVIEW": FindingStatus.INFERRED,
                  "INFERRED": FindingStatus.INFERRED, "CANDIDATE": FindingStatus.UNCERTAIN,
                  "CONTRADICTED": FindingStatus.CONTRADICTED}
_FUSION_ORDER = {"CONTRADICTED": 0, "CANDIDATE": 1, "INFERRED": 2, "CONFIRMED_BY_REVIEW": 3, "CONFIRMED": 4}
MAX_FINDINGS = 1000


def _ref(r: dict) -> EvidenceRefModel:
    return EvidenceRefModel(case_id=r["case_id"], evidence_id=r["evidence_id"], record_id=r.get("record_id"),
                            row_sha256=r.get("row_sha256"))


def _schema(model) -> dict:
    return model.model_json_schema()


# --------------------------------------------------------------------------- fusion
class DigitalFootprintFusionAgentAdapter(InvestigationAgent):
    spec = AgentSpec(
        agent_id="A12-DIGITAL-FOOTPRINT-FUSION", name="Digital Footprint Fusion Agent", version="unset",
        capabilities=["DIGITAL_FOOTPRINT_FUSION"], depends_on=["EVIDENCE_INTEGRITY_VERIFICATION"],
        description="Correlates normalized multi-domain evidence into versioned, case-specific digital "
                    "footprints with confirmed, inferred, candidate, rejected and contradicted relationships.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="dfap.trinetra.fusion (M03), reusing dfap.m3.fusion.dempster_shafer_combine")

    def __init__(self, fusion_service):
        super().__init__()
        from dfap.trinetra.fusion.core import FUSION_VERSION
        self.fusion = fusion_service
        self.spec = self.spec.model_copy(update={"version": FUSION_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        run = self.fusion.run_for(context.user, context.case_id)
        context.record_access({r["evidence_id"] for c in run["correlations"] for r in c["source_refs"]})
        chosen = sorted((c for c in run["correlations"]
                         if c["status"] in _FUSION_STATUS and c["type"] != "OBSERVED_WITH"),
                        key=lambda c: (_FUSION_ORDER[c["status"]], c["correlation_id"]))
        findings = [Finding(finding_id=c["correlation_id"], kind=c["type"],
                            statement=f"{c['type']}: {c['source']} ~ {c['target']}",
                            status=_FUSION_STATUS[c["status"]],
                            evidence_refs=[_ref(r) for r in c["source_refs"][:50]],
                            confidence=c["confidence"] if c["confidence"].get("belief") is not None else None,
                            review_required=bool(c.get("review_required")),
                            explanation=(c.get("explanation") or "")[:4000] or None)
                    for c in chosen[:MAX_FINDINGS]]
        limitations = list(run["limitations"])
        if len(chosen) > MAX_FINDINGS:
            limitations.append(f"{len(chosen) - MAX_FINDINGS} further correlations are in fusion run "
                               f"v{run['version']} and were not copied into the workflow")
        return self.output(
            context, status="COMPLETED", summary=dict(run["summary"]), findings=findings,
            artifacts={"fusion_run_id": run["run_id"], "fusion_run_version": run["version"],
                       "output_sha256": run["output_sha256"], "unchanged": run["unchanged"],
                       "delta": run["delta"], "record_digest": run["input"]["record_digest"]},
            explanation="Deterministic observation graph plus Dempster-Shafer combination of documented "
                        "evidence features; each correlation carries its own explanation.",
            confidence=run.get("calibration"), limitations=limitations,
            evidence_accessed=sorted(context.evidence_reads))


# --------------------------------------------------------------------------- entity resolution
class EntityResolutionAgentAdapter(InvestigationAgent):
    spec = AgentSpec(
        agent_id="A03-ENTITY-RESOLUTION", name="Entity Resolution Agent", version="unset",
        capabilities=["ENTITY_RESOLUTION"], depends_on=["DIGITAL_FOOTPRINT_FUSION"],
        description="Resolves people, organizations, phones, emails, financial accounts, devices, SIM identifiers, "
                    "IP addresses, social accounts and network sessions within one case, incrementally; ambiguous "
                    "merges and conflicts are routed to investigator review.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="dfap.trinetra.resolution, reusing dfap.linkage Fellegi-Sunter and Jaro-Winkler")

    def __init__(self, resolution_service):
        super().__init__()
        from dfap.trinetra.resolution.core import ER_VERSION
        self.resolution = resolution_service
        self.spec = self.spec.model_copy(update={"version": ER_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        fusion = data.upstream.get("DIGITAL_FOOTPRINT_FUSION")
        limitations = []
        if fusion is None:
            limitations.append("No fusion output in this workflow; fusion review decisions come from the latest "
                               "stored fusion run, if any.")
        mode = data.parameters.get("er_mode", "auto")
        run = self.resolution.resolve_for(context.user, context.case_id, mode=mode, workflow_id=context.workflow_id,
                                          should_stop=context.cancel.raise_if_cancelled,
                                          progress=lambda f, note: context.progress(f, note))
        if fusion and run.get("fusion_input") and \
                run["fusion_input"]["fusion_run_version"] != fusion["artifacts"].get("fusion_run_version"):
            limitations.append("Entity resolution read a different fusion run version than this workflow produced.")
        mentions, entity_mentions = {}, {}
        for entity in run["entities"]:
            for m in entity.get("mentions", []):
                mentions[m["mention_id"]] = m
            entity_mentions[entity["entity_id"]] = entity.get("mentions") or entity.get("source_refs") or []
        context.record_access({m["evidence_id"] for m in mentions.values()})
        findings = []
        for entity in run["entities"]:
            if entity["entity_type"] not in {"PERSON", "ORGANIZATION"} or len(entity["mention_ids"]) < 2:
                continue
            findings.append(Finding(
                finding_id=entity["entity_id"], kind=f"RESOLVED_{entity['entity_type']}",
                statement=f"{len(entity['mention_ids'])} mentions resolved to {entity['canonical_name']}",
                status=FindingStatus.CONTRADICTED if entity["contradictions"] else FindingStatus.INFERRED,
                evidence_refs=[_ref(m) for m in entity["mentions"][:50]],
                confidence=entity.get("confidence") if isinstance(entity.get("confidence"), dict)
                and entity["confidence"].get("method") else None,
                review_required=bool(entity["contradictions"])))
        approvals = []
        limit = int(data.parameters.get("max_merge_approvals", 10))
        candidates = sorted((i for i in run["review_queue"] if i["kind"] == "POSSIBLE_MATCH"
                             and len(i["entity_ids"]) == 2),
                            key=lambda i: (-(i.get("probability") or 0), i["review_id"]))
        for item in candidates[:max(0, min(limit, 50))]:
            refs = [_ref(mentions[u]) for pair in item["supporting_pairs"] for u in pair if u in mentions][:20]
            if not refs:
                continue
            approvals.append(ApprovalRequestSpec(
                kind=ApprovalKind.AMBIGUOUS_ENTITY_MERGE, blocking=False, evidence_refs=refs,
                reason=f"Possible match below the automatic merge rule (P={item.get('probability')}); "
                       "an investigator decides whether to merge.",
                subject={"review_id": item["review_id"], "entity_ids": item["entity_ids"],
                         "er_run_version": run["version"], "probability": item.get("probability"),
                         "explanation": (item.get("explanation") or "")[:1000]}))
            findings.append(Finding(
                finding_id=item["review_id"], kind="POSSIBLE_MATCH", statement=" ~ ".join(item["entity_ids"]),
                status=FindingStatus.UNCERTAIN, evidence_refs=refs, review_required=True,
                confidence={"method": "FELLEGI_SUNTER_POSTERIOR", "probability": item.get("probability")},
                explanation=(item.get("explanation") or "")[:4000] or None))
        for c in run.get("conflicts", [])[:500]:
            refs = []
            for eid in c["entity_ids"][:5]:
                for m in (entity_mentions.get(eid) or [])[:4]:
                    refs.append(_ref(m))
            if refs:
                findings.append(Finding(finding_id=c["conflict_id"], kind=f"ENTITY_{c['kind']}",
                                        statement=c["detail"][:2000], status=FindingStatus.CONTRADICTED,
                                        evidence_refs=refs[:20], review_required=True))
        return self.output(
            context, status="COMPLETED", summary=dict(run["summary"]), findings=findings[:MAX_FINDINGS],
            artifacts={"er_run_id": run["run_id"], "er_run_version": run["version"],
                       "output_sha256": run["output_sha256"], "unchanged": run["unchanged"],
                       "entity_interface": {
                           "schema": "trinetra.entity-resolution.v2",
                           "er_run_version": run["version"],
                           "entities": f"/api/trinetra/v1/cases/{context.case_id}/entities?version={run['version']}",
                           "relationships": "run.relationships (observed / inferred / verified / disputed)",
                           "consumer": "Link Analysis Agent (Module 06)"}},
            explanation="Exact identifier entities plus Fellegi-Sunter scoring of named mentions; only "
                        "high-confidence matches with strong identifiers merge automatically; shared and possibly "
                        "reassigned identifiers are reported as conflicts, never as identity.",
            limitations=limitations + list(run.get("limitations", [])), approval_requests=approvals,
            evidence_accessed=sorted(context.evidence_reads))


# --------------------------------------------------------------------------- evidence verification
class VerificationParameters(BaseModel):
    model_config = ConfigDict(extra="ignore")
    evidence_ids: list[str] | None = Field(default=None, max_length=10_000)


class EvidenceVerificationAgent(InvestigationAgent):
    """Evidence integrity and findings verification (no model, no network).

    ``EVIDENCE_INTEGRITY_VERIFICATION`` (Module 04, now through the Module 11 service): every original in
    scope still hashes (streamed) to its recorded SHA-256 and size; every record's row hash recomputes from
    its preserved raw fields; the records digest matches the ingestion report. A failure quarantines the
    evidence (it leaves every analysis input) and fails the step, so dependent steps do not run.

    ``FINDINGS_VERIFICATION`` (Module 11): every finding produced earlier in the workflow cites evidence and
    records that exist in the case, match their hashes and pass integrity verification; unsupported and
    contradicted findings are flagged. Factual accuracy is never claimed.
    """

    spec = AgentSpec(
        agent_id="A08-EVIDENCE-VERIFICATION", name="Evidence Verification Agent", version="trinetra.verify.v1",
        capabilities=["EVIDENCE_INTEGRITY_VERIFICATION", "FINDINGS_VERIFICATION"],
        description="Re-verifies original evidence hashes (streamed), per-record row hashes and ingestion record "
                    "digests, quarantining evidence that fails; verifies that agent findings cite existing, intact "
                    "evidence and flags unsupported and contradicted findings. It does not verify factual accuracy.",
        legacy_implementation="dfap.trinetra.evidence.engine hashes; dfap.provenance (WP1.1)",
        target_module="Evidence Verification and Chain of Custody (program Module 11)")

    def __init__(self, engine, verification=None):
        super().__init__()
        from dfap.trinetra.custody.service import VERSION, EvidenceVerificationService
        self.engine = engine
        self.verification = verification or EvidenceVerificationService(engine)
        self.spec = self.spec.model_copy(update={"version": VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        if data.capability == "FINDINGS_VERIFICATION":
            return self._findings(context, data)
        params = VerificationParameters(**{k: v for k, v in data.parameters.items() if k == "evidence_ids"})
        report = self.verification.verify_for(context.user, context.case_id, evidence_ids=params.evidence_ids,
                                              workflow_id=context.workflow_id,
                                              should_stop=context.cancel.raise_if_cancelled)
        findings = []
        for res in report["results"]:
            ok = res["result"] == "VERIFIED"
            context.record_access({res["evidence_id"]})
            findings.append(Finding(
                finding_id=f"VER-{res['evidence_id']}", kind="EVIDENCE_INTEGRITY",
                statement=(f"{res['source_name']}: integrity verified ({res['records_checked']} records)" if ok else
                           f"{res['source_name']}: integrity check failed: "
                           + "; ".join(p["message"] for p in res["problems"]) + " The evidence is quarantined."),
                status=FindingStatus.VERIFIED if ok else FindingStatus.CONTRADICTED,
                evidence_refs=[EvidenceRefModel(case_id=context.case_id, evidence_id=res["evidence_id"])],
                confidence={"method": "SHA256_RECOMPUTATION", "result": "PASS" if ok else "FAIL"},
                review_required=not ok))
        failures = report["failed"]
        processed = sum(1 for r in report["results"] if r["status"] == "PROCESSED")
        return self.output(
            context, status="COMPLETED" if not failures else "FAILED",
            summary={"evidence_checked": report["checked"], "processed_evidence": processed,
                     "records_checked": sum(r["records_checked"] for r in report["results"]),
                     "integrity_failures": failures},
            findings=findings,
            limitations=["Verifies stored integrity only; it does not establish that a source is authentic, truthful "
                         "or complete, or that it is legally admissible."],
            errors=([{"code": "EVIDENCE_INTEGRITY_FAILURE", "message": f"{failures} evidence item(s) failed and were "
                      "quarantined", "retryable": False}] if failures else []),
            artifacts={"evidence_ids": [r["evidence_id"] for r in report["results"]],
                       "quarantined": report["quarantined"], "check_ids": [r["check_id"] for r in report["results"]]},
            explanation="Streaming SHA-256 recomputation of originals and of every record's row hash.",
            evidence_accessed=sorted(context.evidence_reads))

    def _findings(self, context, data):
        report = self.verification.verify_findings_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                                       exclude_task=context.task_id)
        findings = []
        for r in report["results"]:
            if r["verification"] in {"REFERENCES_VERIFIED", "NO_EVIDENCE_CITED"}:
                continue
            findings.append(Finding(
                finding_id=f"FV-{r['finding_id']}"[:128], kind=f"FINDING_{r['verification']}"[:64],
                statement=f"Finding {r['finding_id']} ({r['kind']}, {r['agent_id']}): {r['verification']}"
                          + (f" ({', '.join(r['issues'])})" if r["issues"] else "") + ".",
                status=FindingStatus.CONTRADICTED if r["verification"] != "UNSUPPORTED" else FindingStatus.UNCERTAIN,
                review_required=True))
        for c in report["contradictions"][:200]:
            findings.append(Finding(finding_id=f"FVC-{c['finding_id']}"[:128], kind="CONTRADICTORY_EVIDENCE_FLAGGED",
                                    statement=f"{c['agent_id']} reported contradicting evidence: {c['statement']}",
                                    status=FindingStatus.CONTRADICTED, review_required=True,
                                    evidence_refs=[EvidenceRefModel(case_id=context.case_id, evidence_id=e)
                                                   for e in c["evidence_ids"] if e][:200]))
        counts = report["by_verification"]
        return self.output(
            context, status="COMPLETED",
            summary={"findings_checked": report["findings"], "report_version": report["report_version"],
                     "references_verified": counts.get("REFERENCES_VERIFIED", 0),
                     "unsupported": counts.get("UNSUPPORTED", 0),
                     "invalid_references": counts.get("INVALID_REFERENCES", 0),
                     "integrity_failed": counts.get("INTEGRITY_FAILED", 0),
                     "contradicted": len(report["contradictions"])},
            findings=findings[:MAX_FINDINGS],
            artifacts={"report_version": report["report_version"], "output_sha256": report["output_sha256"],
                       "by_verification": counts, "factual_accuracy": "NOT_VERIFIED"},
            explanation="Every cited evidence item and record is checked against the case store, its recorded hashes "
                        "and a fresh integrity verification.",
            limitations=["Verifies that findings cite existing, intact evidence. It does not verify that a finding is "
                         "correct (factual accuracy) or that the evidence is admissible."])


# --------------------------------------------------------------------------- LDRA
class EvidenceGap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: str
    target_value: str = Field(min_length=1, max_length=256)
    dataset_type: str
    provider_id: str = Field(min_length=1, max_length=128)
    start_time: datetime
    end_time: datetime
    justification: str = Field(min_length=10, max_length=2000)
    requested_categories: list[str] = Field(default_factory=lambda: ["all"], max_length=20)

    @field_validator("start_time", "end_time")
    @classmethod
    def _aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("timestamps need a timezone")
        return value


class LDRAInput(AgentInput):
    model_config = ConfigDict(extra="forbid")

    def gaps(self) -> list[EvidenceGap]:
        """Investigator-supplied gaps (parameters.gaps). Gaps found by A24 arrive as recommendation ids."""
        raw = self.parameters.get("gaps")
        if not raw:
            raise ValidationFailed("No evidence gaps were identified or supplied; LDRA has nothing to draft")
        if not isinstance(raw, list) or len(raw) > 20:
            raise ValidationFailed("Supply 1-20 evidence gaps")
        return [EvidenceGap(**g) for g in raw]


class EvidenceGapIdentificationAgent(InvestigationAgent):
    """Finds missing and conflicting evidence and unresolved questions in the agents' stored findings (Module 10)."""

    spec = AgentSpec(
        agent_id="A24-EVIDENCE-GAP-IDENTIFICATION", name="Evidence Gap Identification Agent", version="unset",
        capabilities=["EVIDENCE_GAP_IDENTIFICATION"], depends_on=["DIGITAL_FOOTPRINT_FUSION"],
        description="Reads the stored timeline, entity resolution, fusion and anomaly outputs and the case records; "
                    "reports evidence gaps, conflicting evidence and unresolved questions, and recommends "
                    "minimum-scope evidence requests (never sent) tied to an investigation objective.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        target_module="Evidence gap analysis (with LDRA)")

    def __init__(self, ldra_service):
        super().__init__()
        from dfap.trinetra.ldra.model import LDRA_VERSION
        self.ldra = ldra_service
        self.spec = self.spec.model_copy(update={"version": LDRA_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        run = self.ldra.run_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                should_stop=context.cancel.raise_if_cancelled)
        out = self.ldra.analysis_internal(context.case_id, run["version"])
        findings = []
        recs = {r["recommendation_id"]: r for r in out["recommendations"]}
        for g in out["gaps"]:
            refs = list(g.get("evidence_refs") or [])
            for rid in g["recommendations"]:
                refs += [x for x in recs[rid]["supporting_evidence"] if x not in refs]
            if not refs and g.get("evidence_id"):
                refs = [{"case_id": context.case_id, "evidence_id": g["evidence_id"]}]
            contradicted = g["kind"] in {"CONFLICTING_TIMESTAMP", "CONTRADICTORY_EVIDENCE"}
            findings.append(Finding(finding_id=g["gap_id"], kind=f"EVIDENCE_GAP_{g['kind']}"[:64],
                                    statement=g["statement"][:2000],
                                    status=FindingStatus.CONTRADICTED if contradicted else FindingStatus.OBSERVED,
                                    evidence_refs=[_ref(r) for r in refs][:200], review_required=True))
        for q in out["questions"]:
            findings.append(Finding(finding_id=q["question_id"], kind=f"UNRESOLVED_{q['kind']}"[:64],
                                    statement=q["question"][:2000], status=FindingStatus.UNCERTAIN,
                                    evidence_refs=[_ref(r) for r in q["evidence_refs"]][:200], review_required=True,
                                    explanation=(q["why"] or None) and q["why"][:4000]))
        for r in out["recommendations"]:
            findings.append(Finding(finding_id=r["recommendation_id"], kind="LEGAL_REQUEST_RECOMMENDATION",
                                    statement=f"{r['objective_text']}: {r['dataset_type']} for "
                                              f"{r['target']['target_type']} {r['target']['target_value']}, "
                                              f"{r['start_time']} to {r['end_time']} ({r['status']}).",
                                    status=FindingStatus.INFERRED,
                                    evidence_refs=[_ref(x) for x in r["supporting_evidence"]][:200],
                                    review_required=True,
                                    explanation=r["justification"][:4000]))
        draftable = [r["recommendation_id"] for r in out["recommendations"] if r["status"] in
                     {"DRAFTABLE", "NEEDS_SCOPE_REVIEW"}]
        return self.output(
            context, status="COMPLETED", summary={"gap_analysis_version": run["version"], **out["summary"],
                                                  "unchanged": run["unchanged"]},
            findings=findings[:MAX_FINDINGS],
            artifacts={"gap_analysis_version": run["version"], "output_sha256": run["output_sha256"],
                       "gaps": [{"gap_id": g["gap_id"], "kind": g["kind"], "statement": g["statement"][:300],
                                 "recommendations": g["recommendations"]} for g in out["gaps"]][:200],
                       "recommendation_ids": draftable[:100],
                       "ldra_api": f"/api/trinetra/v1/cases/{context.case_id}/ldra/recommendations?version={run['version']}"},
            explanation="Deterministic comparison of stored agent outputs and case records: coverage and conflict "
                        "gaps from the timeline, counterpart accounts with no records of their own, contradictions "
                        "and open review items. Recommendations are limited to the evidenced identifier, the gap "
                        "period and one record category.",
            limitations=out["limitations"])


class LegalDataRequestAgent(InvestigationAgent):
    """Drafts evidence requests for identified gaps (Module 10; Module 04 LDRM drafting kept for supplied gaps).

    The agent only creates DRAFT requests. It never submits, approves, records issue or sends: those steps
    belong to authorized people, and the workflow pauses for a designated approver before reporting completion.
    """

    InputModel = LDRAInput
    spec = AgentSpec(
        agent_id="A07-LEGAL-DATA-REQUEST", name="Legal Data Request Agent (LDRA)", version="trinetra.ldra.v1",
        capabilities=["LEGAL_REQUEST_DRAFTING"], depends_on=["EVIDENCE_GAP_IDENTIFICATION"],
        description="Creates DRAFT evidence requests from evidence-gap recommendations (TRINETRA LDRA) or from "
                    "investigator-supplied gaps (LDRM). It never issues a request.",
        resources=ResourceRequirements(permission="CREATE_REQUEST", reads_evidence=False,
                                       writes="DRAFT_LEGAL_REQUEST"),
        legacy_implementation="dfap.ldrm_subsystem.services.request_service.RequestService.create_request")

    def __init__(self, request_service=None, ldra=None):
        super().__init__()
        self.requests, self.ldra = request_service, ldra
        update = {"input_schema": _schema(LDRAInput), "output_schema": _schema(AgentOutput)}
        if ldra is not None:
            from dfap.trinetra.ldra.model import LDRA_VERSION
            update["version"] = LDRA_VERSION
        self.spec = self.spec.model_copy(update=update)

    def health(self):
        ok = self.requests is not None or self.ldra is not None
        detail = ("TRINETRA LDRA configured" if self.ldra is not None else
                  "LDRM request service configured" if self.requests is not None else
                  "Neither TRINETRA LDRA nor the LDRM request service is configured")
        return HealthReport(agent_id=self.spec.agent_id, status=HealthStatus.HEALTHY if ok else HealthStatus.UNHEALTHY,
                            detail=detail, checked_at=now_iso())

    def _ldrm_drafts(self, context, gaps):
        from dfap.ldrm_subsystem.domain.enums import DatasetType, TargetType
        from dfap.ldrm_subsystem.domain.models import RequestTarget
        drafts = []
        for gap in gaps:
            context.cancel.raise_if_cancelled()
            try:
                target_type, dataset = TargetType(gap.target_type), DatasetType(gap.dataset_type)
            except ValueError:
                raise ValidationFailed("Unknown target or dataset type") from None
            if gap.end_time <= gap.start_time:
                raise ValidationFailed("Evidence gap time window is empty")
            target = RequestTarget(target_type=target_type, target_value=gap.target_value,
                                   start_time=gap.start_time, end_time=gap.end_time,
                                   requested_categories=list(gap.requested_categories),
                                   justification=gap.justification)
            request = self.requests.create_request(context.case_id, gap.provider_id, dataset, [target],
                                                   context.principal_id)
            drafts.append({"request_id": request.id, "request_number": request.request_number,
                           "status": getattr(request.status, "value", str(request.status)),
                           "package_sha256": request.canonical_hash, "dataset_type": dataset.value,
                           "provider_id": gap.provider_id, "system": "LDRM"})
        return drafts

    def _ldra_drafts(self, context, recommendation_ids, analysis_version):
        drafts = []
        for rid in recommendation_ids[:20]:
            context.cancel.raise_if_cancelled()
            r = self.ldra.create_for(context.user, context.case_id, recommendation_ids=[rid],
                                     analysis_version=analysis_version, workflow_id=context.workflow_id)
            drafts.append({"request_id": r["request_id"], "request_number": r["request_number"], "status": r["status"],
                           "content_sha256": r["content_sha256"], "dataset_type": r["content"]["dataset_type"],
                           "recommendation_ids": r["content"]["recommendation_ids"],
                           "validation_errors": r["validation"]["errors"], "system": "TRINETRA_LDRA"})
        return drafts

    def execute(self, context, data):
        supplied = data.parameters.get("gaps")
        upstream = (data.upstream.get("EVIDENCE_GAP_IDENTIFICATION") or {}).get("artifacts", {})
        if supplied and self.requests is not None:
            drafts = self._ldrm_drafts(context, data.gaps())
        elif supplied and self.ldra is not None:
            gaps = data.gaps()
            drafts = []
            for gap in gaps:
                r = self.ldra.create_for(context.user, context.case_id, workflow_id=context.workflow_id, content={
                    "purpose": "Investigator-identified evidence gap: " + gap.justification[:500],
                    "justification": gap.justification, "dataset_type": gap.dataset_type,
                    "targets": [{"target_type": gap.target_type, "target_value": gap.target_value,
                                 "start_time": gap.start_time.isoformat(), "end_time": gap.end_time.isoformat(),
                                 "requested_categories": list(gap.requested_categories),
                                 "justification": gap.justification}],
                    "supporting_evidence": [], "recipient": {"name": None, "provider_id": gap.provider_id,
                                                             "address": None, "contact": None}})
                drafts.append({"request_id": r["request_id"], "request_number": r["request_number"],
                               "status": r["status"], "content_sha256": r["content_sha256"],
                               "dataset_type": gap.dataset_type, "validation_errors": r["validation"]["errors"],
                               "system": "TRINETRA_LDRA"})
        elif upstream.get("recommendation_ids") and self.ldra is not None:
            drafts = self._ldra_drafts(context, upstream["recommendation_ids"], upstream.get("gap_analysis_version"))
        else:
            data.gaps()  # raises the "No evidence gaps" validation error
            drafts = []
        return self.output(
            context, status="COMPLETED", summary={"drafts_created": len(drafts)},
            artifacts={"drafts": drafts},
            explanation="DRAFT requests were created. Review, approval, issue (outside TRINETRA) and response "
                        "import are performed by authorized people.",
            limitations=["Drafts are not issued. TRINETRA never transmits a legal request.",
                         "Drafts name no recipient unless one was supplied; a person must complete it."])


# --------------------------------------------------------------------------- link analysis (Module 06)
class LinkAnalysisAgent(InvestigationAgent):
    """Builds the versioned case knowledge graph from validated M05/M03 outputs and analyses its structure."""

    spec = AgentSpec(
        agent_id="A04-LINK-ANALYSIS", name="Link Analysis Agent", version="unset",
        capabilities=["LINK_ANALYSIS"], depends_on=["ENTITY_RESOLUTION", "DIGITAL_FOOTPRINT_FUSION"],
        description="Builds an evidence-backed, versioned knowledge graph of resolved entities and recorded "
                    "relationships, and reports centrality, communities, components and temporal structure as "
                    "investigative leads (never as evidence of guilt).",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="python-igraph (as dfap.graph); WP4 Cytoscape serializer reused for visualization")

    def __init__(self, graph_service):
        super().__init__()
        from dfap.trinetra.graph.build import GRAPH_VERSION
        self.graph = graph_service
        self.spec = self.spec.model_copy(update={"version": GRAPH_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        from dfap.trinetra.graph import analysis as GA
        context.cancel.raise_if_cancelled()
        er = data.upstream.get("ENTITY_RESOLUTION")
        expected = (er or {}).get("artifacts", {}).get("er_run_version")
        built = self.graph.build_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                     should_stop=context.cancel.raise_if_cancelled, expected_er_version=expected)
        context.progress(0.5, "graph built")
        g = self.graph._load(context.case_id, built["version"])
        view = GA.GraphView(g["nodes"], g["edges"])
        cent, comm = GA.centrality(view, top=10), GA.communities(view, max_listed=10)
        context.cancel.raise_if_cancelled()
        incident = {}
        for e in g["edges"].values():
            if e["status"] in GA.FACT_STATUSES:
                for end in (e["source"], e["target"]):
                    incident.setdefault(end, []).extend(e["evidence_refs"][:5])
        findings = []
        for row in cent["nodes"]:
            refs = [_ref(r) for r in incident.get(row["node_id"], [])[:20]]
            findings.append(Finding(
                finding_id=f"GRC-{built['version']}-{row['node_id']}", kind="STRUCTURAL_CENTRALITY",
                statement=f"{row['label']} ({row['node_type']}) has degree {row['degree']} and normalized "
                          f"betweenness {row['betweenness']} in the recorded relationships",
                status=FindingStatus.INFERRED, evidence_refs=refs, review_required=False,
                confidence={"method": "GRAPH_CENTRALITY", "betweenness": row["betweenness"],
                            "pagerank": row["pagerank"], "degree": row["degree"]},
                explanation=GA.INTERPRETATION))
        for node_id, node in g["nodes"].items():
            if node["contested"]:
                refs = [_ref(r) for r in incident.get(node_id, [])[:20]]
                if refs:
                    findings.append(Finding(
                        finding_id=f"GRX-{built['version']}-{node_id}", kind="CONTESTED_NODE",
                        statement=f"{node['label']} is attributed to dissimilar names; its relationships carry "
                                  "contradicting evidence", status=FindingStatus.CONTRADICTED, evidence_refs=refs,
                        review_required=True))
        return self.output(
            context, status="COMPLETED",
            summary={"graph_version": built["version"], "nodes": built["nodes"], "edges": built["edges"],
                     "communities": comm.get("total_communities"), "modularity": comm.get("modularity"),
                     "unchanged": built["unchanged"]},
            findings=findings[:MAX_FINDINGS],
            artifacts={"graph_version": built["version"], "content_sha256": built["content_sha256"],
                       "er_run_version": built["er_run_version"], "fusion_run_version": built["fusion_run_version"],
                       "delta_counts": built["delta_counts"], "stats": built["stats"],
                       "graph_api": f"/api/trinetra/v1/cases/{context.case_id}/graph?version={built['version']}"},
            explanation="Deterministic graph construction from resolved entities and source-stated relationships; "
                        "centrality and communities computed with python-igraph on OBSERVED/VERIFIED edges only.",
            limitations=[GA.INTERPRETATION] + cent.get("limitations", []) + comm.get("limitations", []),
            evidence_accessed=sorted({r["evidence_id"] for refs in incident.values() for r in refs}))


# --------------------------------------------------------------------------- behaviour analysis (Module 07)
_BEHAVIOUR_STATUS = {"INFERRED": FindingStatus.INFERRED, "UNCERTAIN": FindingStatus.UNCERTAIN}


class BehaviourAnalysisAgent(InvestigationAgent):
    """Recorded-activity features, baselines, changes, periodicity and recurring sequences per resolved entity."""

    spec = AgentSpec(
        agent_id="A09-BEHAVIOUR-ANALYSIS", name="Behaviour Analysis Agent", version="unset",
        capabilities=["BEHAVIOUR_ANALYSIS"], depends_on=["ENTITY_RESOLUTION", "LINK_ANALYSIS"],
        description="Extracts evidence-referenced activity features per resolved entity and reports baselines, "
                    "statistically tested changes, periodicity, recurring sequences and cross-domain co-variation, "
                    "with uncertainty and alternative explanations. No profiling or risk assessment.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="dfap.m3.baseline.EntityBaselineService (robust z), reused")

    def __init__(self, behaviour_service):
        super().__init__()
        from dfap.trinetra.behaviour.analysis import BEHAVIOUR_VERSION
        self.behaviour = behaviour_service
        self.spec = self.spec.model_copy(update={"version": BEHAVIOUR_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        er = data.upstream.get("ENTITY_RESOLUTION")
        expected = (er or {}).get("artifacts", {}).get("er_run_version")
        run = self.behaviour.run_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                     should_stop=context.cancel.raise_if_cancelled, expected_er_version=expected,
                                     interval=data.parameters.get("behaviour_interval"),
                                     progress=lambda f, n: context.progress(f, n))
        out = self.behaviour.output_internal(context.case_id, run["version"])
        findings = []
        for f in out["findings"][:MAX_FINDINGS]:
            findings.append(Finding(
                finding_id=f["finding_id"], kind=f"BEHAVIOUR_{f['kind']}", statement=f["statement"],
                status=_BEHAVIOUR_STATUS.get(f["status"], FindingStatus.UNCERTAIN),
                evidence_refs=[_ref(r) for r in f["evidence_refs"]],
                confidence={"method": f["method"], **{k: v for k, v in f["uncertainty"].items() if v is not None}},
                review_required=f["status"] == "UNCERTAIN",
                explanation=(" Alternatives: " + " | ".join(f["alternative_explanations"]))[:4000]))
        return self.output(
            context, status="COMPLETED", summary={"behaviour_version": run["version"], **run["summary"],
                                                  "unchanged": run["unchanged"]},
            findings=findings,
            artifacts={"behaviour_version": run["version"], "output_sha256": run["output_sha256"],
                       "er_run_version": run["er_run_version"], "graph_version": run["graph_version"],
                       "interval": run["interval"],
                       "behaviour_api": f"/api/trinetra/v1/cases/{context.case_id}/behaviour?version={run['version']}"},
            explanation="Deterministic feature extraction from evidence records attributed to resolved entities; "
                        "robust baselines, Poisson and Mann-Whitney tests with Bonferroni correction.",
            limitations=[out["interpretation"]] + out["limitations"],
            evidence_accessed=sorted({r["evidence_id"] for f in out["findings"] for r in f["evidence_refs"]}))


# --------------------------------------------------------------------------- anomaly detection (Module 08)
_ANOMALY_STATUS = {"INFERRED": FindingStatus.INFERRED, "UNCERTAIN": FindingStatus.UNCERTAIN}


class AnomalyDetectionAgent(InvestigationAgent):
    """Explainable multi-domain anomaly leads with detector-native scores; every anomaly needs review."""

    spec = AgentSpec(
        agent_id="A10-ANOMALY-DETECTION", name="Anomaly Detection Agent", version="unset",
        capabilities=["ANOMALY_DETECTION"], depends_on=["ENTITY_RESOLUTION", "LINK_ANALYSIS", "BEHAVIOUR_ANALYSIS"],
        description="Statistical, temporal, sequence, machine-learning and graph anomaly detection over resolved "
                    "entities, with scores that are not probabilities of misconduct, feature explanations, "
                    "alternative explanations, evidence references and an investigator review queue. Uses the "
                    "latest behaviour and graph versions when present.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="dfap.m3.anomaly.AnomalyEngine and dfap.investigation.detectors (robust z, "
                              "IsolationForest configuration), reused")

    def __init__(self, anomaly_service):
        super().__init__()
        from dfap.trinetra.anomaly.framework import ANOMALY_VERSION
        self.anomaly = anomaly_service
        self.spec = self.spec.model_copy(update={"version": ANOMALY_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        er = data.upstream.get("ENTITY_RESOLUTION")
        expected = (er or {}).get("artifacts", {}).get("er_run_version")
        run = self.anomaly.run_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                   should_stop=context.cancel.raise_if_cancelled, expected_er_version=expected,
                                   progress=lambda f, n: context.progress(f, n))
        out = self.anomaly.output_internal(context.case_id, run["version"])
        ranked = sorted(out["anomalies"], key=lambda a: (-a["severity_ratio"], a["anomaly_id"]))
        findings = [Finding(
            finding_id=a["anomaly_id"], kind=f"ANOMALY_{a['detector']}", statement=a["statement"],
            status=_ANOMALY_STATUS.get(a["status"], FindingStatus.UNCERTAIN),
            evidence_refs=[_ref(r) for r in a["evidence_refs"]],
            confidence={"method": f"{a['detector']} v{a['detector_version']} ({a['model_id']})",
                        "score": a["score"], "score_type": a["score_type"], "threshold": a["threshold"],
                        "score_is_probability": False},
            review_required=True,
            explanation=(" Alternatives: " + " | ".join(a["alternative_explanations"]))[:4000])
            for a in ranked[:MAX_FINDINGS]]
        return self.output(
            context, status="COMPLETED", summary={"anomaly_version": run["version"], **run["summary"],
                                                  "unchanged": run["unchanged"]},
            findings=findings,
            artifacts={"anomaly_version": run["version"], "output_sha256": run["output_sha256"],
                       "er_run_version": run["er_run_version"], "graph_version": run["graph_version"],
                       "behaviour_version": run["behaviour_version"],
                       "detectors": {k: v["status"] for k, v in run["detectors"].items()},
                       "review_queue_api": f"/api/trinetra/v1/cases/{context.case_id}/anomalies/review-queue",
                       "anomaly_api": f"/api/trinetra/v1/cases/{context.case_id}/anomalies?version={run['version']}"},
            explanation="Registered detectors (statistical, temporal, sequence, transient ML and graph) score units "
                        "against this case's own evidence; scores are detector-native and never probabilities of "
                        "misconduct.",
            limitations=[out["interpretation"]] + out["limitations"],
            evidence_accessed=sorted({r["evidence_id"] for a in out["anomalies"] for r in a["evidence_refs"]}))


# --------------------------------------------------------------------------- timeline reconstruction (Module 09)
class TimelineReconstructionAgent(InvestigationAgent):
    """Unified, evidence-backed case timeline with time uncertainty, conflicts and evidence gaps."""

    spec = AgentSpec(
        agent_id="A11-TIMELINE-RECONSTRUCTION", name="Timeline Reconstruction Agent", version="unset",
        capabilities=["TIMELINE_RECONSTRUCTION"], depends_on=["DIGITAL_FOOTPRINT_FUSION", "ENTITY_RESOLUTION"],
        description="Places every accepted record in a unified UTC timeline with its original timestamp, zone, "
                    "precision and uncertainty interval; detects duplicate and conflicting reports, source clock "
                    "offsets and ambiguous local times; keeps alternative timelines; groups events per entity; and "
                    "reports evidence gaps with LDRA-shaped candidates for human review.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS"),
        legacy_implementation="dfap.investigation.temporal_sequence (OrderingBasis) and dfap.schemas "
                              "(TemporalSemantics) vocabularies, reused")

    def __init__(self, timeline_service):
        super().__init__()
        from dfap.trinetra.timeline.model import TIMELINE_VERSION
        self.timeline = timeline_service
        self.spec = self.spec.model_copy(update={"version": TIMELINE_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        er = data.upstream.get("ENTITY_RESOLUTION")
        expected = (er or {}).get("artifacts", {}).get("er_run_version")
        run = self.timeline.run_for(context.user, context.case_id, workflow_id=context.workflow_id,
                                    should_stop=context.cancel.raise_if_cancelled, expected_er_version=expected,
                                    progress=lambda f, n: context.progress(f, n))
        out = self.timeline.output_internal(context.case_id, run["version"])
        findings = []
        for c in out["clock_findings"]:
            findings.append(Finding(finding_id=c["finding_id"], kind="TIMELINE_CLOCK_OFFSET", statement=c["statement"],
                                    status=FindingStatus.INFERRED, evidence_refs=[_ref(r) for r in c["evidence_refs"]][:200],
                                    confidence={"method": "median offset of same-content events across sources",
                                                "pairs": c["pairs"], "spread_seconds": c["spread_seconds"]},
                                    review_required=True))
        for c in out["conflicts"]:
            findings.append(Finding(finding_id=c["conflict_id"], kind="TIMELINE_CONFLICTING_TIMESTAMP",
                                    statement=c["statement"] + (" Explained by a source clock offset finding."
                                                                if c["explained_by"] else ""),
                                    status=FindingStatus.CONTRADICTED, evidence_refs=[_ref(r) for r in c["evidence_refs"]],
                                    review_required=c["explained_by"] is None))
        for g in out["gaps"]:
            refs = g.get("evidence_refs") or [{"case_id": context.case_id, "evidence_id": g["evidence_id"]}]
            findings.append(Finding(finding_id=g["gap_id"], kind=f"TIMELINE_GAP_{g['kind']}", statement=g["statement"],
                                    status=FindingStatus.OBSERVED, evidence_refs=[_ref(r) for r in refs],
                                    review_required=bool(g.get("ldra_candidates"))))
        for r in out["relations"][:max(0, MAX_FINDINGS - len(findings))]:
            findings.append(Finding(finding_id=r["relation_id"], kind="TIMELINE_SAME_PARTIES_SEQUENCE",
                                    statement=r["statement"], status=FindingStatus.OBSERVED,
                                    evidence_refs=[_ref(x) for x in r["evidence_refs"]]))
        candidates = [c for g in out["gaps"] for c in g.get("ldra_candidates", [])]
        return self.output(
            context, status="COMPLETED", summary={"timeline_version": run["version"], **run["summary"],
                                                  "unchanged": run["unchanged"]},
            findings=findings[:MAX_FINDINGS],
            artifacts={"timeline_version": run["version"], "output_sha256": run["output_sha256"],
                       "er_run_version": run["er_run_version"], "ldra_gap_candidates": len(candidates),
                       "ldra_candidates_need": "provider_id and human review before any LDRA draft",
                       "timeline_api": f"/api/trinetra/v1/cases/{context.case_id}/timeline?version={run['version']}"},
            explanation="Deterministic placement of source records in UTC with explicit uncertainty intervals; "
                        "content-signature pairing across sources; median-offset clock analysis.",
            limitations=[out["interpretation"]] + out["limitations"],
            evidence_accessed=sorted({e for e in out["input"]["declared_zones"]}))


# --------------------------------------------------------------------------- forensic reporting (Module 12)
class ReportParameters(BaseModel):
    model_config = ConfigDict(extra="ignore")
    report_template: str | None = Field(default=None, min_length=3, max_length=64)
    report_use_model: bool = False


class ForensicReportingAgent(InvestigationAgent):
    """Evidence-grounded draft report from the stored outputs of the workflow's agents, for human review."""

    spec = AgentSpec(
        agent_id="A23-FORENSIC-REPORTING", name="Forensic Reporting Agent", version="unset",
        capabilities=["FORENSIC_REPORTING"], depends_on=["FINDINGS_VERIFICATION"],
        description="Aggregates the workflow's agent findings (duplicates merged, conflicts kept), ties every "
                    "statement to validated evidence citations, excludes unsupported statements, builds figures and "
                    "an evidence-grounded summary (deterministic, or model-assisted and validated), and stores a "
                    "DRAFT report for investigator review and designated-approver approval.",
        resources=ResourceRequirements(writes="VERSIONED_ANALYSIS", uses_model=True),
        legacy_implementation="dfap.investigation.forensic_case_packet.ForensicCasePacketEngine (legacy workspace "
                              "cases; its canonical-JSON digest approach is reused through the TRINETRA schema "
                              "helpers)",
        target_module="Forensic Reporting (program Module 12)")

    def __init__(self, reporting):
        super().__init__()
        from dfap.trinetra.reporting.model import REPORT_VERSION
        self.reporting = reporting
        self.spec = self.spec.model_copy(update={"version": REPORT_VERSION, "input_schema": _schema(AgentInput),
                                                 "output_schema": _schema(AgentOutput)})

    def execute(self, context, data):
        context.cancel.raise_if_cancelled()
        params = ReportParameters(**{k: v for k, v in data.parameters.items()
                                     if k in {"report_template", "report_use_model"}})
        report = self.reporting.generate_for(context.user, context.case_id, template_id=params.report_template,
                                             workflow_id=context.workflow_id, task_id=context.task_id,
                                             use_model=params.report_use_model, models=context.models)
        v = report["validation"]
        content = self.reporting._version(report["report_id"])["content"]
        findings = []
        for e in content["excluded_statements"][:200]:
            refs = [content["citations"][c] for c in e.get("citations", []) if c in content["citations"]]
            findings.append(Finding(
                finding_id=f"RPX-{e['statement_id']}-{report['report_id']}"[:128], kind="REPORT_STATEMENT_EXCLUDED",
                statement=f"Excluded from the report ({', '.join(e['flags'])}): {e['text'][:1500]}",
                status=FindingStatus.UNCERTAIN, review_required=True,
                evidence_refs=[EvidenceRefModel(case_id=context.case_id, evidence_id=r["evidence_id"],
                                                record_id=r.get("record_id"), row_sha256=r.get("row_sha256"))
                               for r in refs if r.get("evidence_id")][:200]))
        context.record_access({c["evidence_id"] for c in content["citations"].values() if c.get("evidence_id")})
        return self.output(
            context, status="COMPLETED",
            summary={"report_id": report["report_id"], "report_number": report["report_number"],
                     "report_version": report["current_version"], "status": report["status"],
                     "statements": v["statements"], "facts": v["facts"], "hypotheses": v["hypotheses"],
                     "conflicts": v["conflicts"], "excluded": v["excluded"], "citations": v["citations"],
                     "citations_verified": v["citations_verified"], "all_facts_verified": v["all_facts_verified"],
                     "narrative": report["narrative"]},
            findings=findings,
            artifacts={"report_id": report["report_id"], "report_number": report["report_number"],
                       "report_version": report["current_version"], "content_sha256": report["content_sha256"],
                       "report_api": f"/api/trinetra/v1/cases/{context.case_id}/reports/{report['report_id']}",
                       "next_step": "investigator review, then submit; a designated approver approves this checkpoint"},
            explanation="Deterministic assembly of stored agent outputs; citations validated with the Module 11 "
                        "verification rules and identifiers matched against cited records.",
            limitations=["The draft restates agent outputs; it does not establish facts beyond its cited records and "
                         "is not approved until a designated approver approves it.",
                         "Citation checks establish existence and integrity of records, not factual accuracy."],
            evidence_accessed=sorted(context.evidence_reads))


# --------------------------------------------------------------------------- pending agents
PENDING_AGENTS: list[AgentSpec] = []   # every program agent through Module 12 is operational
