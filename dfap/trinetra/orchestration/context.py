"""Persistent, versioned, case-scoped shared investigation context.

The context is how agents' results meet. It holds *references and
summaries*, never raw evidence bytes or full record payloads: evidence ids
and hashes, analysis run versions, finding ids with their epistemic status
and evidence references. Facts (OBSERVED / VERIFIED), hypotheses (INFERRED /
UNCERTAIN) and contradictions are kept in separate sections, and
contradictions are never dropped.

Every update creates a new immutable snapshot (version n+1) chained by
SHA-256 to version n. Updates use optimistic concurrency: a writer names the
version it read and loses with ``SourceConflict`` if another writer got there
first. Snapshots are reproducible: the stored JSON hashes to its recorded
digest. Retention prunes snapshots past ``retain_until`` but always keeps the
latest, and audits every pruning.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.errors import EvidenceIntegrityError, NotFound, SourceConflict, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.orchestration.contracts import FACT_STATUSES, HYPOTHESIS_STATUSES, FindingStatus

GENESIS = "0" * 64
MAX_CONTEXT_BYTES = 4 * 1024 * 1024
SECTIONS = ("objectives", "principals", "evidence", "normalized_evidence", "entities", "relationships",
            "graph_refs", "timeline", "anomalies", "evidence_gaps", "investigator_feedback", "facts",
            "hypotheses", "contradictions", "agent_outputs", "workflows", "approvals")
FORBIDDEN_KEYS = {"raw", "raw_bytes", "content_bytes", "original", "raw_fields", "record"}


def empty_context(case_id: str) -> dict:
    return {"case_id": case_id, **{s: ([] if s not in {"agent_outputs", "workflows", "approvals", "evidence",
                                                        "normalized_evidence", "entities", "relationships",
                                                        "principals"} else {}) for s in SECTIONS}}


def _reject_raw(value, path="context"):
    if isinstance(value, dict):
        for k, v in value.items():
            if k in FORBIDDEN_KEYS:
                raise ValidationFailed(f"{path}.{k}: raw evidence content is not allowed in the shared context")
            _reject_raw(v, f"{path}.{k}")
    elif isinstance(value, list):
        for v in value:
            _reject_raw(v, path)


class InvestigationContextStore:
    def __init__(self, repository, guard, audit, retention_days: int = 365):
        self.repository, self.guard, self.audit = repository, guard, audit
        self.retention_days = retention_days

    def _db(self):
        return self.repository.connection

    def _latest_row(self, case_id):
        return self._db().execute("SELECT * FROM trinetra_context_snapshots WHERE case_id=? ORDER BY version DESC "
                                  "LIMIT 1", (case_id,)).fetchone()

    @staticmethod
    def _render(row) -> dict:
        if sha256_text(row["content"]) != row["content_sha256"]:
            raise EvidenceIntegrityError()
        return {"case_id": row["case_id"], "version": row["version"], "created_at": row["created_at"],
                "author": row["author"], "reason": row["reason"], "workflow_id": row["workflow_id"],
                "content_sha256": row["content_sha256"], "prev_sha256": row["prev_sha256"],
                "context": json.loads(row["content"])}

    # ------------------------------------------------------------ reads (authorized)
    def get(self, *, credential: str, case_id: str, version: int | None = None) -> dict:
        self.guard.require(credential, case_id, READ)
        return self.snapshot(case_id, version)

    def snapshot(self, case_id: str, version: int | None = None) -> dict:
        """Internal read; callers must already hold case authorization."""
        with self.repository.lock:
            if version is None:
                row = self._latest_row(case_id)
            else:
                row = self._db().execute("SELECT * FROM trinetra_context_snapshots WHERE case_id=? AND version=?",
                                         (case_id, version)).fetchone()
        if row is None:
            if version in (None, 0):
                return {"case_id": case_id, "version": 0, "context": empty_context(case_id),
                        "content_sha256": None, "prev_sha256": None}
            raise NotFound("Context version not found")
        return self._render(row)

    def history(self, *, credential: str, case_id: str) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT case_id, version, created_at, author, reason, workflow_id, "
                                      "content_sha256, prev_sha256 FROM trinetra_context_snapshots "
                                      "WHERE case_id=? ORDER BY version", (case_id,)).fetchall()
        return [dict(r) for r in rows]

    def verify(self, case_id: str) -> bool:
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_context_snapshots WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        prev = rows[0]["prev_sha256"] if rows else GENESIS
        for row in rows:
            if row["prev_sha256"] != prev or sha256_text(row["content"]) != row["content_sha256"]:
                return False
            prev = row["content_sha256"]
        return True

    # ------------------------------------------------------------ writes
    def update(self, case_id: str, *, expected_version: int, author: str, reason: str, mutate,
               workflow_id: str | None = None) -> dict:
        """Apply ``mutate(context_dict)`` to the snapshot at ``expected_version`` and store version + 1."""
        with self.repository.transaction():
            latest = self._latest_row(case_id)
            current = latest["version"] if latest else 0
            if current != expected_version:
                raise SourceConflict(f"Context changed (expected v{expected_version}, found v{current})")
            base = json.loads(latest["content"]) if latest else empty_context(case_id)
            content = copy.deepcopy(base)
            mutate(content)
            if content.get("case_id") != case_id:
                raise ValidationFailed("Context case scope cannot change")
            _reject_raw(content)
            body = canonical_json(content)
            if len(body) > MAX_CONTEXT_BYTES:
                raise ValidationFailed("Shared context exceeds its size limit; store detail in agent artifacts")
            now = datetime.now(timezone.utc)
            retain = (now + timedelta(days=self.retention_days)).isoformat()
            digest = sha256_text(body)
            self._db().execute("INSERT INTO trinetra_context_snapshots VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (case_id, current + 1, now.isoformat(), author, reason[:500], workflow_id, body,
                                digest, latest["content_sha256"] if latest else GENESIS, retain))
            self.audit.log_event("CONTEXT_UPDATED", "TRINETRAInvestigationContext", case_id, author,
                                 {"version": current + 1, "content_sha256": digest, "reason": reason[:200],
                                  "workflow_id": workflow_id})
        return self.snapshot(case_id, current + 1)

    def update_with_retry(self, case_id: str, *, author: str, reason: str, mutate, workflow_id=None,
                          attempts: int = 5) -> dict:
        """Concurrent writers re-read and re-apply their change instead of overwriting another's."""
        for _ in range(attempts):
            version = self.snapshot(case_id)["version"]
            try:
                return self.update(case_id, expected_version=version, author=author, reason=reason,
                                   mutate=mutate, workflow_id=workflow_id)
            except SourceConflict:
                continue
        raise SourceConflict("Context is under heavy concurrent update; retry later")

    def apply_retention(self, case_id: str, *, actor: str, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        with self.repository.transaction():
            latest = self._latest_row(case_id)
            if latest is None:
                return 0
            expired = self._db().execute("SELECT version FROM trinetra_context_snapshots WHERE case_id=? AND "
                                         "version<? AND retain_until<?",
                                         (case_id, latest["version"], now.isoformat())).fetchall()
            for row in expired:
                self._db().execute("DELETE FROM trinetra_context_snapshots WHERE case_id=? AND version=?",
                                   (case_id, row["version"]))
            if expired:
                self.audit.log_event("CONTEXT_RETENTION_APPLIED", "TRINETRAInvestigationContext", case_id, actor,
                                     {"pruned_versions": [r["version"] for r in expired]})
        return len(expired)


def merge_agent_output(content: dict, *, workflow_id: str, task: dict, output: dict, upstream_version) -> None:
    """Fold one validated agent output into the context: references and classified findings only."""
    capability = task["capability"]
    findings = output.get("findings", [])
    content["agent_outputs"][capability] = {
        "workflow_id": workflow_id, "task_id": task["task_id"], "agent_id": output["agent_id"],
        "agent_version": output["agent_version"], "status": output["status"], "summary": output["summary"],
        "artifacts": {k: v for k, v in output["artifacts"].items() if k != "delta"},
        "findings": len(findings), "limitations": output["limitations"][:50], "context_version_read": upstream_version}
    for section, statuses in (("facts", FACT_STATUSES), ("hypotheses", HYPOTHESIS_STATUSES),
                              ("contradictions", {FindingStatus.CONTRADICTED})):
        values = {s.value for s in statuses}
        kept = [f for f in content[section] if f.get("capability") != capability]
        added = [{"finding_id": f["finding_id"], "kind": f["kind"], "status": f["status"], "capability": capability,
                  "statement": f["statement"][:300], "review_required": f["review_required"],
                  "evidence_refs": f["evidence_refs"][:10]}
                 for f in findings if f["status"] in values][:2000]
        content[section] = kept + added
    if capability == "DIGITAL_FOOTPRINT_FUSION":
        content["relationships"] = {"fusion_run_version": output["artifacts"].get("fusion_run_version"),
                                    "candidate_correlation_ids": [f["finding_id"] for f in findings
                                                                  if f["status"] == "UNCERTAIN"][:2000]}
    elif capability == "ENTITY_RESOLUTION":
        content["entities"] = {"er_run_version": output["artifacts"].get("er_run_version"),
                               "resolved_entity_ids": [f["finding_id"] for f in findings
                                                       if f["kind"].startswith("RESOLVED_")][:2000]}
    elif capability == "EVIDENCE_INTEGRITY_VERIFICATION":
        for f in findings:
            for ref in f["evidence_refs"]:
                content["evidence"].setdefault(ref["evidence_id"], {})["integrity"] = f["status"]
    elif capability == "LINK_ANALYSIS":
        content["graph_refs"] = output["artifacts"]
    elif capability == "TIMELINE_RECONSTRUCTION":
        content["timeline"] = [f["finding_id"] for f in findings][:2000]
    elif capability == "ANOMALY_DETECTION":
        content["anomalies"] = [f["finding_id"] for f in findings][:2000]
    elif capability == "EVIDENCE_GAP_IDENTIFICATION":
        content["evidence_gaps"] = output["artifacts"].get("gaps", [])[:200]
        content["request_recommendations"] = output["artifacts"].get("recommendation_ids", [])[:200]
    elif capability == "FINDINGS_VERIFICATION":
        content["verification"] = {k: v for k, v in output["summary"].items() if isinstance(v, (int, str))}
    elif capability == "LEGAL_REQUEST_DRAFTING":
        content["legal_requests"] = [{k: d.get(k) for k in ("request_id", "request_number", "status", "system")}
                                     for d in output["artifacts"].get("drafts", [])][:200]
