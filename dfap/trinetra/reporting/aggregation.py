"""Findings aggregation (program Module 12, M12.02).

Collects the stored, hash-checked outputs of every investigation agent for a case (one workflow, or the
latest result per capability), then:

* folds the Evidence Verification Agent's per-finding annotations (``FV-`` / ``FVC-``) into the findings
  they describe instead of reporting them twice;
* finds duplicates: the same statement citing the same references, or the same kind citing the same
  records and mentioning the same identifiers (e.g. A~B and B~A);
* finds conflicts: findings marked CONTRADICTED, and pairs that cite a common record with opposing
  statuses (one CONTRADICTED, the other asserting, from different agents) about the same aspect (time, identity, relationship,
  behaviour, anomaly, structure) - or any finding on evidence whose integrity check failed; and
* leaves classification (verified fact / hypothesis / conflict / unsupported) to the citation engine,
  because a finding is only "verified" once its references are.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict

from dfap.trinetra.errors import EvidenceIntegrityError
from dfap.trinetra.evidence.schema import sha256_text
from dfap.trinetra.reporting.citations import identifier_tokens

EXCLUDED_CAPABILITIES = {"FORENSIC_REPORTING"}
ANNOTATION_PREFIXES = ("FVC-", "FV-")
ASSERTING = {"OBSERVED", "VERIFIED", "INFERRED"}


def aspect(kind: str) -> str:
    """What a finding is about; only findings about the same aspect can contradict each other."""
    k = kind.upper()
    if k.startswith("TIMELINE_"):
        return "TIME"
    if k.startswith(("RESOLVED_", "ENTITY_", "POSSIBLE_MATCH")) or k in {"SAME_IDENTIFIER_ACROSS_SOURCES",
                                                                        "CO_ATTRIBUTED"}:
        return "IDENTITY"
    if k.startswith("BEHAVIOUR_"):
        return "BEHAVIOUR"
    if k.startswith("ANOMALY"):
        return "ANOMALY"
    if k == "EVIDENCE_INTEGRITY":
        return "INTEGRITY"
    if k.startswith(("STRUCTURAL_", "GRAPH_")):
        return "STRUCTURE"
    return "RELATIONSHIP"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def agent_outputs(repository, case_id: str, workflow_id: str | None = None) -> dict[str, dict]:
    """Latest stored output per capability (within ``workflow_id`` when given); output hashes are checked."""
    q = ("SELECT r.result_id, r.task_id, r.workflow_id, r.created_at, r.output, r.output_sha256, t.capability, "
         "t.step_id FROM trinetra_task_results r JOIN trinetra_tasks t USING(task_id) WHERE r.case_id=? "
         "AND r.status='COMPLETED'")
    args = [case_id]
    if workflow_id:
        q, args = q + " AND r.workflow_id=?", args + [workflow_id]
    with repository.lock:
        rows = repository.connection.execute(q + " ORDER BY r.created_at, r.result_id", args).fetchall()
    out = {}
    for r in rows:
        if r["capability"] in EXCLUDED_CAPABILITIES or r["capability"] in {"EVIDENCE_INVENTORY", "IMPACT_ANALYSIS"}:
            continue
        if sha256_text(r["output"]) != r["output_sha256"]:
            raise EvidenceIntegrityError()
        o = json.loads(r["output"])
        out[r["capability"]] = {"capability": r["capability"], "step_id": r["step_id"], "task_id": r["task_id"],
                                "workflow_id": r["workflow_id"], "result_id": r["result_id"], "at": r["created_at"],
                                "result_sha256": r["output_sha256"], "agent_id": o.get("agent_id"),
                                "agent_version": o.get("agent_version"), "summary": o.get("summary", {}),
                                "artifacts": o.get("artifacts", {}), "limitations": o.get("limitations", []),
                                "explanation": o.get("explanation", ""), "findings": o.get("findings", [])}
    return out


def aggregate(outputs: dict[str, dict]) -> dict:
    findings, annotations = [], defaultdict(list)
    for cap, o in outputs.items():
        for f in o["findings"]:
            if cap == "FINDINGS_VERIFICATION" and f["finding_id"].startswith(ANNOTATION_PREFIXES):
                prefix = next(p for p in ANNOTATION_PREFIXES if f["finding_id"].startswith(p))
                annotations[f["finding_id"][len(prefix):]].append({"kind": f["kind"], "statement": f["statement"],
                                                                   "status": f["status"]})
                continue
            findings.append({**f, "capability": cap, "agent_id": o["agent_id"], "agent_version": o["agent_version"],
                             "task_id": o["task_id"], "result_sha256": o["result_sha256"]})
    for f in findings:
        f["verification_annotations"] = annotations.get(f["finding_id"], [])

    # duplicates: first occurrence (capability order of the workflow) is kept
    kept, duplicates, by_statement, by_refs = [], [], {}, {}
    for f in findings:
        recs = frozenset((r["evidence_id"], r.get("record_id")) for r in f.get("evidence_refs", []) if r.get("record_id"))
        refs = frozenset((r["evidence_id"], r.get("record_id")) for r in f.get("evidence_refs", []))
        # identical wording about different records, or with a different status, is not a duplicate
        s_key = (_norm(f["statement"]), f["status"], refs)
        # same kind, same cited records and the same identifiers mentioned (order-insensitive)
        r_key = (f["kind"], f["status"], recs, frozenset(identifier_tokens(f["statement"]))) if recs else None
        original = by_statement.get(s_key) or (by_refs.get(r_key) if r_key else None)
        if original is not None and original["finding_id"] != f["finding_id"]:
            basis = "SAME_STATEMENT" if by_statement.get(s_key) is original else "SAME_KIND_AND_RECORDS"
            duplicates.append({"kept": original["finding_id"], "duplicate": f["finding_id"],
                               "duplicate_agent": f["agent_id"], "basis": basis,
                               "kept_statement": original["statement"][:300], "duplicate_statement": f["statement"][:300]})
            continue
        if original is not None:   # same id reported again
            duplicates.append({"kept": original["finding_id"], "duplicate": f["finding_id"],
                               "duplicate_agent": f["agent_id"], "basis": "SAME_FINDING_ID"})
            continue
        by_statement[s_key] = f
        if r_key:
            by_refs[r_key] = f
        kept.append(f)

    # conflicts
    conflicts = []
    for f in kept:
        if f["status"] == "CONTRADICTED":
            conflicts.append({"conflict_id": f"X-{len(conflicts) + 1:04d}", "basis": "CONTRADICTED_FINDING",
                              "finding_ids": [f["finding_id"]], "statement": f["statement"]})
    by_record = defaultdict(list)
    for f in kept:
        for r in f.get("evidence_refs", []):
            if r.get("record_id"):
                by_record[r["record_id"]].append(f)
    seen = set()
    for rec, fs in sorted(by_record.items()):
        contra = [f for f in fs if f["status"] == "CONTRADICTED"]
        assert_ = [f for f in fs if f["status"] in ASSERTING]
        for c in contra:
            for a in assert_:
                pair = (c["finding_id"], a["finding_id"])
                if pair in seen or c["capability"] == a["capability"]:
                    continue   # an agent's own findings are already consistent (e.g. an offset explains a conflict)
                if aspect(c["kind"]) != aspect(a["kind"]) and aspect(c["kind"]) != "INTEGRITY":
                    continue   # e.g. a disputed timestamp does not contradict who called whom
                seen.add(pair)
                conflicts.append({"conflict_id": f"X-{len(conflicts) + 1:04d}", "basis": "OPPOSING_STATUS_SAME_RECORD",
                                  "finding_ids": [a["finding_id"], c["finding_id"]], "record_id": rec,
                                  "statement": f"{a['agent_id']} reports {a['status']} \"{a['statement'][:160]}\" "
                                               f"while {c['agent_id']} reports a contradiction on the same record: "
                                               f"\"{c['statement'][:160]}\""})
    return {"findings": kept, "duplicates": duplicates, "conflicts": conflicts[:2000],
            "total_reported": len(findings), "annotations_folded": sum(len(v) for v in annotations.values())}
