"""Evidence Verification service (program Module 11).

Integrity verification with quarantine on failure, chain-of-custody reads and checkpoints, evidence and
finding lineage (with PROV-O export and reproducibility checks), and findings verification.

Vocabulary used throughout: **integrity verified** means the cited bytes and records are unchanged since
acquisition. It never means the content is true, complete or legally admissible; findings verification
reports ``factual_accuracy: NOT_VERIFIED`` for every finding.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import AuthorizationDenied, EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.custody.hashing import verify_evidence
from dfap.trinetra.custody.log import RUN_TABLES, CustodyLog
from dfap.trinetra.log import get_logger
from dfap.wp4.provenance import W3CProvenanceBuilder as PROV

log = get_logger("trinetra.custody")
VERSION = "trinetra.verify.v2"
SUPPORT_REQUIRED = {"OBSERVED", "VERIFIED", "INFERRED", "CONTRADICTED"}
BLOCKED_STATES = {"INTEGRITY_QUARANTINED", "DISPOSED"}
MEANING = ("Integrity verification shows that stored evidence bytes and records are unchanged since acquisition. "
           "It does not establish that evidence is authentic, complete or true, and it does not by itself make "
           "evidence legally admissible.")


def _now():
    return datetime.now(timezone.utc).isoformat()


class EvidenceVerificationService:
    def __init__(self, engine, *, events=None, timeline=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events, self.timeline = events, timeline
        apply_migrations(self.repository)
        self.custody = CustodyLog(self.repository, self.audit)
        from dfap.trinetra.custody.retention import RetentionManager
        self.retention = RetentionManager(self)

    def _db(self):
        return self.repository.connection

    def _emit(self, kind, case_id, payload, dedup):
        if self.events is None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType(kind), case_id=case_id, source_agent="A08-EVIDENCE-VERIFICATION",
                                      correlation_id=dedup[:128], payload=payload, dedup_key=dedup[:256]))
        except Exception:
            log.warning("verification event rejected")

    def _human(self, credential, case_id, permission=READ, *, designated=False):
        user = self.guard.require_human(credential, case_id, permission)
        if designated and not getattr(user, "designated_approver", False):
            raise AuthorizationDenied("A designated human approver is required")
        return user

    # ------------------------------------------------------------------ integrity (M11.02, M11.10)
    def verify(self, *, credential, case_id, evidence_ids=None) -> dict:
        user = self.guard.require(credential, case_id, READ)
        return self.verify_for(user, case_id, evidence_ids=evidence_ids)

    def verify_for(self, user, case_id, *, evidence_ids=None, workflow_id=None, should_stop=None) -> dict:
        self.guard.require_principal(user.user_id, case_id, READ)
        with self.repository.lock:
            known = [r["evidence_id"] for r in self._db().execute(
                "SELECT evidence_id FROM trinetra_evidence WHERE case_id=? ORDER BY received_at, evidence_id",
                (case_id,))]
        if evidence_ids is not None:
            unknown = set(evidence_ids) - set(known)
            if unknown:
                raise ValidationFailed(f"{len(unknown)} evidence id(s) are not in this case")
            known = [e for e in known if e in set(evidence_ids)]
        results = []
        for evidence_id in known:
            if should_stop:
                should_stop()
            res = verify_evidence(self.repository, case_id, evidence_id)
            check_id = f"CHK-{uuid.uuid4().hex[:20].upper()}"
            with self.repository.transaction():
                self.custody.sync_locked()
                self._db().execute("INSERT INTO trinetra_integrity_checks VALUES (?,?,?,?,?,?,?)",
                                   (check_id, case_id, evidence_id, _now(), user.user_id, res["result"],
                                    canonical_json({k: res[k] for k in res if k != "meaning"})))
                self.custody._append(case_id, category="VERIFICATION", action=f"INTEGRITY_{res['result']}",
                                     actor=user.user_id, evidence_id=evidence_id,
                                     detail={"check_id": check_id, "sha256": res["sha256_recomputed"],
                                             "records_checked": res["records_checked"], "workflow_id": workflow_id,
                                             "problems": [p["code"] for p in res["problems"]]})
                if res["result"] == "FAILED" and res["status"] not in BLOCKED_STATES:
                    # Quarantine: the evidence leaves every analysis input (agents read PROCESSED evidence only).
                    self._db().execute("UPDATE trinetra_evidence SET status='INTEGRITY_QUARANTINED' WHERE evidence_id=?",
                                       (evidence_id,))
                    self.custody._append(case_id, category="VERIFICATION", action="INTEGRITY_QUARANTINE",
                                         actor=user.user_id, evidence_id=evidence_id,
                                         detail={"check_id": check_id, "previous_status": res["status"]})
            if res["result"] == "FAILED":
                self.audit.log_security_violation("EVIDENCE_INTEGRITY_FAILURE", user.user_id,
                                                  {"case_id": case_id, "target_id": evidence_id,
                                                   "problems": [p["code"] for p in res["problems"]]})
            results.append({**res, "check_id": check_id})
        failed = [r["evidence_id"] for r in results if r["result"] == "FAILED"]
        self.audit.log_event("EVIDENCE_INTEGRITY_VERIFIED", "TRINETRAEvidence", case_id, user.user_id,
                             {"checked": len(results), "failed": len(failed)})
        if failed:
            self._emit("EVIDENCE_INTEGRITY_FAILED", case_id, {"evidence_ids": failed, "failures": len(failed)},
                       f"integrity-failed:{case_id}:{results[0]['check_id']}")
        return {"case_id": case_id, "checked": len(results), "verified": len(results) - len(failed),
                "failed": len(failed), "quarantined": failed, "results": results, "meaning": MEANING}

    def integrity_status(self, *, credential, case_id) -> dict:
        self.guard.require(credential, case_id, READ)
        return {"case_id": case_id, "evidence": self.integrity_status_internal(case_id), "meaning": MEANING}

    def integrity_status_internal(self, case_id) -> list[dict]:
        """Latest integrity result per evidence item; callers must already hold case authorization."""
        with self.repository.lock:
            rows = self._db().execute("SELECT evidence_id, source_name, source_sha256, size_bytes, status, received_at "
                                      "FROM trinetra_evidence WHERE case_id=? ORDER BY received_at", (case_id,)).fetchall()
            checks = {r["evidence_id"]: dict(r) for r in self._db().execute(
                "SELECT c.* FROM trinetra_integrity_checks c WHERE case_id=? AND checked_at=(SELECT MAX(checked_at) "
                "FROM trinetra_integrity_checks d WHERE d.evidence_id=c.evidence_id)", (case_id,))}
        out = []
        for r in rows:
            c = checks.get(r["evidence_id"])
            out.append({**dict(r), "last_check": {k: c[k] for k in ("check_id", "checked_at", "checked_by", "result")}
                        if c else None, "integrity": c["result"] if c else "NOT_YET_VERIFIED"})
        return out

    # ------------------------------------------------------------------ custody (M11.04-M11.05)
    def custody_events(self, *, credential, case_id, evidence_id=None, category=None) -> dict:
        self.guard.require(credential, case_id, READ)
        events = self.custody.events(case_id, evidence_id, category)
        return {"case_id": case_id, "events": events, "head": self.custody.head(case_id)}

    def custody_verify(self, *, credential, case_id) -> dict:
        self.guard.require(credential, case_id, READ)
        return self.custody.verify(case_id)

    def checkpoint(self, *, credential, case_id) -> dict:
        user = self._human(credential, case_id)
        out = self.custody.checkpoint(case_id, user.user_id)
        self.audit.log_event("CUSTODY_CHECKPOINT_CREATED", "TRINETRACustody", case_id, user.user_id,
                             {"case_seq": out["case_seq"], "head_hash": out["head_hash"], "key_id": out["key_id"]})
        return out

    # ------------------------------------------------------------------ lineage (M11.06)
    def _runs(self, case_id):
        runs = []
        with self.repository.lock:
            for table, (label, algo, hcol, agent) in RUN_TABLES.items():
                for r in self._db().execute(f"SELECT * FROM {table} WHERE case_id=? ORDER BY version", (case_id,)):
                    r = dict(r)
                    if table == "trinetra_graph_versions":   # content lives in the node and edge tables
                        nodes = {x["node_id"]: json.loads(x["node"]) for x in self._db().execute(
                            "SELECT node_id, node FROM trinetra_graph_nodes WHERE case_id=? AND version=?",
                            (case_id, r["version"]))}
                        edges = {x["edge_id"]: json.loads(x["edge"]) for x in self._db().execute(
                            "SELECT edge_id, edge FROM trinetra_graph_edges WHERE case_id=? AND version=?",
                            (case_id, r["version"]))}
                        intact = sha256_text(canonical_json({"nodes": nodes, "edges": edges})) == r[hcol]
                        params = None
                    else:
                        intact = sha256_text(r["output"]) == r[hcol]
                        params = json.loads(r["output"]).get("parameters") if intact else None
                    upstream = {k: r[k] for k in ("er_run_version", "fusion_run_version", "graph_version",
                                                  "behaviour_version", "parent_version") if k in r and k != algo}
                    runs.append({"kind": label, "table": table, "version": r["version"], "agent_id": agent,
                                 "algorithm_version": r[algo], "created_at": r["created_at"],
                                 "created_by": r["created_by"], "input_digest": r["input_digest"],
                                 "output_sha256": r[hcol], "stored_output_intact": intact, "parameters": params,
                                 "upstream": upstream})
        return runs

    def _task_findings(self, case_id, workflow_id=None):
        q, args = ("SELECT r.result_id, r.task_id, r.workflow_id, r.created_at, r.output, r.output_sha256, t.capability, "
                   "t.step_id FROM trinetra_task_results r JOIN trinetra_tasks t USING(task_id) WHERE r.case_id=?",
                   [case_id])
        if workflow_id:
            q, args = q + " AND r.workflow_id=?", args + [workflow_id]
        with self.repository.lock:
            rows = self._db().execute(q + " ORDER BY r.created_at", args).fetchall()
        out = []
        for r in rows:
            if sha256_text(r["output"]) != r["output_sha256"]:
                raise EvidenceIntegrityError()
            o = json.loads(r["output"])
            for f in o.get("findings", []):
                out.append({"finding": f, "agent_id": o.get("agent_id"), "agent_version": o.get("agent_version"),
                            "capability": r["capability"], "step_id": r["step_id"], "task_id": r["task_id"],
                            "workflow_id": r["workflow_id"], "result_id": r["result_id"], "at": r["created_at"],
                            "result_sha256": r["output_sha256"]})
        return out

    def lineage_evidence(self, *, credential, case_id, evidence_id) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            ev = self._db().execute("SELECT evidence_id, case_id, source_name, source_sha256, size_bytes, detected_format, "
                                    "detected_domain, status, grant_id, evidence_basis, received_by, received_at FROM "
                                    "trinetra_evidence WHERE case_id=? AND evidence_id=?", (case_id, evidence_id)).fetchone()
            if ev is None:
                raise NotFound("Evidence not found in this case")
            jobs = [dict(r) for r in self._db().execute(
                "SELECT job_id, status, created_at, finished_at, records_accepted, records_rejected, records_duplicate "
                "FROM trinetra_ingestion_jobs WHERE evidence_id=? ORDER BY created_at", (evidence_id,))]
            normalized = self._db().execute("SELECT MIN(at) t FROM trinetra_processing_history WHERE evidence_id=? AND "
                                            "action='NORMALIZED'", (evidence_id,)).fetchone()["t"]
            nrec = self._db().execute("SELECT COUNT(*) n FROM trinetra_records WHERE evidence_id=?",
                                      (evidence_id,)).fetchone()["n"]
        derived = [r for r in self._runs(case_id) if normalized and r["created_at"] >= normalized]
        findings = []
        for item in self._task_findings(case_id):
            refs = [x for x in item["finding"].get("evidence_refs", []) if x.get("evidence_id") == evidence_id]
            if refs:
                findings.append({"finding_id": item["finding"]["finding_id"], "kind": item["finding"]["kind"],
                                 "status": item["finding"]["status"], "agent_id": item["agent_id"],
                                 "agent_version": item["agent_version"], "workflow_id": item["workflow_id"],
                                 "task_id": item["task_id"], "records_cited": sum(1 for x in refs if x.get("record_id"))})
        custody = self.custody.events(case_id, evidence_id)
        exports = [e for e in custody if e["category"] == "EXPORT"]
        doc = self._prov(dict(ev), jobs, derived, findings, exports)
        return {"evidence": dict(ev), "ingestion_jobs": jobs, "records": nrec,
                "derived_runs": derived, "findings": findings[:500], "exports": exports,
                "custody_events": len([e for e in custody if e["evidence_id"] == evidence_id]),
                "prov": doc, "meaning": MEANING,
                "note": "Derived runs are those created after this evidence was normalized; every run reads all "
                        "processed evidence of the case at the time it runs."}

    @staticmethod
    def _prov(ev, jobs, derived, findings, exports) -> dict:
        ent, act, rel = {}, {}, []
        src = PROV.entity_uri("evidence", ev["evidence_id"])
        ent[src] = {"@type": "prov:Entity", "prov:label": ev["source_name"], "trinetra:sha256": ev["source_sha256"]}
        for j in jobs:
            a = PROV.activity_uri("ingestion", j["job_id"])
            act[a] = {"@type": "prov:Activity", "prov:label": "M02 ingestion", "prov:endedAtTime": j["finished_at"]}
            rel.append({"@type": "prov:used", "prov:activity": a, "prov:entity": src})
        for r in derived:
            a = PROV.activity_uri(r["kind"], f"{r['table']}:{r['version']}")
            out = PROV.entity_uri(r["kind"] + "_output", f"{r['version']}")
            act[a] = {"@type": "prov:Activity", "prov:label": f"{r['agent_id']} {r['algorithm_version']}",
                      "prov:endedAtTime": r["created_at"]}
            ent[out] = {"@type": "prov:Entity", "trinetra:sha256": r["output_sha256"]}
            rel += [{"@type": "prov:used", "prov:activity": a, "prov:entity": src},
                    {"@type": "prov:wasGeneratedBy", "prov:entity": out, "prov:activity": a},
                    {"@type": "prov:wasAssociatedWith", "prov:activity": a,
                     "prov:agent": PROV.agent_uri("software", r["agent_id"])}]
        for f in findings:
            fe = PROV.entity_uri("finding", f["finding_id"])
            ent[fe] = {"@type": "prov:Entity", "prov:label": f["kind"], "trinetra:status": f["status"]}
            rel.append({"@type": "prov:wasDerivedFrom", "prov:generatedEntity": fe, "prov:usedEntity": src})
        for e in exports:
            a = PROV.activity_uri("export", str(e["case_seq"]))
            act[a] = {"@type": "prov:Activity", "prov:label": e["action"], "prov:endedAtTime": e["occurred_at"]}
        return {"@context": {"prov": PROV.PROV_NS, "trinetra": "urn:trinetra:"}, "entities": ent, "activities": act,
                "relations": rel}

    def lineage_finding(self, *, credential, case_id, finding_id) -> dict:
        self.guard.require(credential, case_id, READ)
        items = [i for i in self._task_findings(case_id) if i["finding"]["finding_id"] == finding_id]
        if not items:
            raise NotFound("Finding not found in this case's task results")
        item = items[-1]
        refs = item["finding"].get("evidence_refs", [])
        return {"finding": item["finding"], "produced_by": {k: item[k] for k in item if k != "finding"},
                "occurrences": len(items), "references": [self._check_ref(case_id, r, {}) for r in refs],
                "meaning": MEANING}

    def reproduce(self, *, credential, case_id, kind, version) -> dict:
        user = self.guard.require(credential, case_id, READ)
        if kind == "TIMELINE_RUN" and self.timeline is not None:
            result = self.timeline.reproduce(case_id, version)
        else:
            table = next((t for t, v in RUN_TABLES.items() if v[0] == kind), None)
            if table is None:
                raise ValidationFailed(f"kind must be one of {sorted(v[0] for v in RUN_TABLES.values())}")
            run = next((r for r in self._runs(case_id) if r["table"] == table and r["version"] == version), None)
            if run is None:
                raise NotFound("Run not found")
            result = {"kind": kind, "version": version, "algorithm_version": run["algorithm_version"],
                      "stored_output_intact": run["stored_output_intact"], "status": "INTEGRITY_ONLY",
                      "reproduced": None, "recorded_input_digest": run["input_digest"],
                      "reason": "Re-execution is implemented for TIMELINE_RUN only; this run's stored output hash, "
                                "algorithm version, parameters and input digest were checked."}
        self.custody.record(case_id, category="VERIFICATION", action="REPRODUCIBILITY_CHECK", actor=user.user_id,
                            detail={"kind": kind, "version": version, "status": result["status"]})
        return result

    # ------------------------------------------------------------------ findings verification (M11.07)
    def _check_ref(self, case_id, ref, cache) -> dict:
        ev_id = ref.get("evidence_id")
        out = {"evidence_id": ev_id, "record_id": ref.get("record_id"), "issues": []}
        with self.repository.lock:
            ev = self._db().execute("SELECT status FROM trinetra_evidence WHERE case_id=? AND evidence_id=?",
                                    (case_id, ev_id)).fetchone()
            rec = self._db().execute("SELECT evidence_id, row_sha256 FROM trinetra_records WHERE case_id=? AND "
                                     "record_id=?", (case_id, ref["record_id"])).fetchone() if ref.get("record_id") else None
        if ref.get("case_id") not in (None, case_id) or ev is None:
            out["issues"].append("EVIDENCE_NOT_IN_CASE")
            return out
        if ev["status"] in BLOCKED_STATES:
            out["issues"].append(f"EVIDENCE_{ev['status']}")
        if ev_id not in cache:
            cache[ev_id] = verify_evidence(self.repository, case_id, ev_id)["result"]
        out["integrity"] = cache[ev_id]
        if cache[ev_id] != "VERIFIED":
            out["issues"].append("CITED_EVIDENCE_INTEGRITY_FAILED")
        if ref.get("record_id"):
            if rec is None or rec["evidence_id"] != ev_id:
                out["issues"].append("RECORD_NOT_FOUND")
            elif ref.get("row_sha256") and ref["row_sha256"] != rec["row_sha256"]:
                out["issues"].append("ROW_HASH_MISMATCH")
        return out

    def verify_findings(self, *, credential, case_id, workflow_id=None) -> dict:
        user = self.guard.require(credential, case_id, READ)
        return self.verify_findings_for(user, case_id, workflow_id=workflow_id)

    def verify_findings_for(self, user, case_id, *, workflow_id=None, exclude_task=None) -> dict:
        self.guard.require_principal(user.user_id, case_id, READ)
        items = [i for i in self._task_findings(case_id, workflow_id) if i["task_id"] != exclude_task
                 and i["capability"] != "FINDINGS_VERIFICATION"]
        if workflow_id is None:   # latest result per capability
            latest = {}
            for i in items:
                latest[i["capability"]] = max(latest.get(i["capability"], ""), i["at"])
            items = [i for i in items if i["at"] == latest[i["capability"]]]
        cache, results, contradictions = {}, [], []
        for i in items:
            f = i["finding"]
            refs = f.get("evidence_refs", [])
            checks = [self._check_ref(case_id, r, cache) for r in refs]
            issues = sorted({x for c in checks for x in c["issues"]})
            if not refs and f["status"] in SUPPORT_REQUIRED:
                status = "UNSUPPORTED"
            elif not refs:
                status = "NO_EVIDENCE_CITED"
            elif any(x in issues for x in ("EVIDENCE_NOT_IN_CASE", "RECORD_NOT_FOUND", "ROW_HASH_MISMATCH")):
                status = "INVALID_REFERENCES"
            elif issues:
                status = "INTEGRITY_FAILED"
            else:
                status = "REFERENCES_VERIFIED"
            entry = {"finding_id": f["finding_id"], "kind": f["kind"], "finding_status": f["status"],
                     "agent_id": i["agent_id"], "capability": i["capability"], "task_id": i["task_id"],
                     "verification": status, "references": len(refs), "issues": issues,
                     "factual_accuracy": "NOT_VERIFIED"}
            results.append(entry)
            if f["status"] == "CONTRADICTED":
                contradictions.append({"finding_id": f["finding_id"], "kind": f["kind"], "agent_id": i["agent_id"],
                                       "statement": f["statement"][:300],
                                       "evidence_ids": sorted({r.get("evidence_id") for r in refs})})
        counts = {}
        for r in results:
            counts[r["verification"]] = counts.get(r["verification"], 0) + 1
        report = {"case_id": case_id, "workflow_id": workflow_id, "findings": len(results),
                  "by_verification": dict(sorted(counts.items())), "results": results[:5000],
                  "contradictions": contradictions[:1000], "evidence_integrity": dict(sorted(cache.items())),
                  "meaning": "REFERENCES_VERIFIED means every cited evidence item and record exists in this case, "
                             "matches its recorded hashes and passed integrity verification. It does not mean the "
                             "finding is correct: factual accuracy is not verified by this agent.",
                  "verifier_version": VERSION}
        body = canonical_json(report)
        with self.repository.transaction():
            row = self._db().execute("SELECT MAX(version) v FROM trinetra_findings_reports WHERE case_id=?",
                                     (case_id,)).fetchone()
            version = (row["v"] or 0) + 1
            self._db().execute("INSERT INTO trinetra_findings_reports VALUES (?,?,?,?,?,?,?)",
                               (case_id, version, _now(), user.user_id, workflow_id, body, sha256_text(body)))
            self.custody.sync_locked()
            self.custody._append(case_id, category="VERIFICATION", action="FINDINGS_VERIFIED", actor=user.user_id,
                                 detail={"report_version": version, "findings": len(results), **counts})
        self.audit.log_event("FINDINGS_VERIFIED", "TRINETRAFindings", case_id, user.user_id,
                             {"version": version, "findings": len(results), **counts})
        if workflow_id is None:
            self._emit("FINDINGS_VERIFIED", case_id, {"report_version": version, "findings": len(results),
                                                      "unsupported": counts.get("UNSUPPORTED", 0),
                                                      "invalid_references": counts.get("INVALID_REFERENCES", 0),
                                                      "contradicted": len(contradictions)},
                       f"findings-verified:{case_id}:{version}")
        return {**report, "report_version": version, "output_sha256": sha256_text(body)}

    def findings_report(self, *, credential, case_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        return self.findings_report_internal(case_id, version)

    def findings_report_internal(self, case_id, version=None) -> dict:
        q, args = "SELECT * FROM trinetra_findings_reports WHERE case_id=?", [case_id]
        if version is not None:
            q, args = q + " AND version=?", args + [version]
        with self.repository.lock:
            row = self._db().execute(q + " ORDER BY version DESC LIMIT 1", args).fetchone()
        if row is None:
            raise NotFound("No findings verification report")
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "report_version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"]}

    # ------------------------------------------------------------------ manifests and bundles (M11.08)
    def manifest(self, *, credential, case_id) -> dict:
        from dfap.trinetra.custody import manifest as M
        user = self.guard.require(credential, case_id, READ)
        out = M.build(self, case_id, user.user_id)
        self.custody.record(case_id, category="EXPORT", action="MANIFEST_GENERATED", actor=user.user_id,
                            detail={"manifest_sha256": out["manifest_sha256"], "evidence": len(out["evidence"])})
        return out

    def verify_manifest(self, *, credential, case_id, manifest) -> dict:
        from dfap.trinetra.custody import manifest as M
        user = self.guard.require(credential, case_id, READ)
        out = M.verify_manifest(self, manifest, case_id)
        self.custody.record(case_id, category="VERIFICATION", action="MANIFEST_VERIFIED", actor=user.user_id,
                            detail={"manifest_sha256": out["manifest_sha256"], "valid": out["valid"]})
        return out

    def export_bundle(self, *, credential, case_id, include_originals=False) -> tuple[bytes, dict]:
        """Least privilege: any human case member may export metadata; originals need a designated approver."""
        from dfap.trinetra.custody import manifest as M
        user = self._human(credential, case_id, READ, designated=bool(include_originals))
        data, meta = M.bundle(self, case_id, user.user_id, include_originals=bool(include_originals))
        evidence_ids = []
        with self.repository.lock:
            evidence_ids = [r["evidence_id"] for r in self._db().execute(
                "SELECT evidence_id FROM trinetra_evidence WHERE case_id=?", (case_id,))]
        with self.repository.transaction():
            self.custody.sync_locked()
            self.custody._append(case_id, category="EXPORT", action="CASE_BUNDLE_EXPORTED", actor=user.user_id,
                                 detail=meta)
            if include_originals:
                for ev in evidence_ids:   # each original that leaves TRINETRA is a transfer in its custody chain
                    self.custody._append(case_id, category="TRANSFER", action="ORIGINAL_EXPORTED_IN_BUNDLE",
                                         actor=user.user_id, evidence_id=ev,
                                         detail={"bundle_sha256": meta["bundle_sha256"]})
        self.audit.log_event("CASE_BUNDLE_EXPORTED", "TRINETRACustody", case_id, user.user_id, meta)
        return data, meta

    def verify_bundle(self, *, credential, case_id, raw) -> dict:
        from dfap.trinetra.custody import manifest as M
        user = self.guard.require(credential, case_id, READ)
        out = M.verify_bundle(self, raw, case_id)
        self.custody.record(case_id, category="VERIFICATION", action="BUNDLE_VERIFIED", actor=user.user_id,
                            detail={"index_sha256": out["index_sha256"], "valid": out["valid"]})
        return out

    # ------------------------------------------------------------------ acquisition from a file (M11.02)
    def acquire_file(self, *, credential, case_id, path, grant_id, source_name=None, options=None) -> dict:
        """Hash before reading, read, hash the bytes read, ingest, then verify the stored original."""
        import hashlib
        from pathlib import Path
        from dfap.trinetra.custody.hashing import sha256_file
        user = self.guard.require_human(credential, case_id, "INGEST_DATASET")
        path = Path(path)
        before, size = sha256_file(path)
        raw = path.read_bytes()
        read = hashlib.sha256(raw).hexdigest()
        if read != before or len(raw) != size:
            self.custody.record(case_id, category="ACQUISITION", action="ACQUISITION_REJECTED", actor=user.user_id,
                                detail={"file": path.name, "sha256_before": before, "sha256_read": read,
                                        "reason": "the file changed while it was being acquired"})
            raise EvidenceIntegrityError()
        job = self.engine.submit(credential=credential, case_id=case_id, source_name=source_name or path.name, raw=raw,
                                 grant_id=grant_id, options=options, wait=True)
        after = verify_evidence(self.repository, case_id, job["evidence_id"])
        self.custody.record(case_id, category="ACQUISITION", action="FILE_ACQUIRED", actor=user.user_id,
                            evidence_id=job["evidence_id"],
                            detail={"file": path.name, "size_bytes": size, "sha256_before_read": before,
                                    "sha256_stored": after["sha256_recomputed"], "ingestion_status": job["status"],
                                    "stored_matches_source": after["sha256_recomputed"] == before})
        return {**job, "sha256_before_read": before, "sha256_stored": after["sha256_recomputed"],
                "stored_matches_source": after["sha256_recomputed"] == before, "integrity": after["result"]}
