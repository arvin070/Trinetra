"""Report assembly (program Module 12, M12.02-M12.06): from stored agent outputs to a report version.

Inputs are read, never recomputed: the latest completed output of each investigation agent (or those of one
workflow), the versioned analysis runs they point to, the evidence store and custody chain (Module 11) and
the LDRA register (Module 10). Every claim becomes a statement with validated citations; claims that fail
validation are moved to the gaps-and-limitations section as *excluded*, never into a findings section.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone

from dfap.trinetra.errors import NotFound, TrinetraError
from dfap.trinetra.reporting import aggregation, charts, narrative
from dfap.trinetra.reporting.citations import CitationEngine
from dfap.trinetra.reporting.model import (CONFLICT, CONTEXT, DISCLAIMER, FACT, HYPOTHESIS, LIMITATION, METHOD,
                                           OBSERVATION, REPORT_VERSION, SECTIONS, SUMMARY)

CAPABILITY_SECTION = {
    "EVIDENCE_INTEGRITY_VERIFICATION": "integrity", "FINDINGS_VERIFICATION": "integrity",
    "DIGITAL_FOOTPRINT_FUSION": "relationships", "LINK_ANALYSIS": "relationships",
    "ENTITY_RESOLUTION": "entity_resolution", "BEHAVIOUR_ANALYSIS": "behaviour", "ANOMALY_DETECTION": "anomalies",
    "TIMELINE_RECONSTRUCTION": "timeline", "EVIDENCE_GAP_IDENTIFICATION": "gaps_limitations",
    "LEGAL_REQUEST_DRAFTING": "ldra",
}
STATUS_CLASS = {"OBSERVED": FACT, "VERIFIED": FACT, "INFERRED": HYPOTHESIS, "UNCERTAIN": HYPOTHESIS,
                "CONTRADICTED": CONFLICT, "ABSTAINED": LIMITATION}
REPORT_LIMITATIONS = [
    "The report restates the stored outputs of the analysis agents; it does not re-run them. Each statement "
    "is only as reliable as the agent and the evidence behind it.",
    "Citation checks confirm that cited records exist, are unchanged since acquisition and contain the "
    "identifiers a statement mentions. They do not confirm that a statement is correct or complete.",
    "HYPOTHESIS statements are produced by documented algorithms (entity resolution, graph centrality, "
    "behaviour and anomaly analysis, clock-offset estimation) and need human confirmation.",
    "Evidence that is absent from the case cannot be reflected; see the evidence gaps listed in this section.",
]


def _now():
    return datetime.now(timezone.utc).isoformat()


class ReportBuilder:
    def __init__(self, services, case_id: str, *, user, template: dict, workflow_id=None, objectives=None,
                 investigator=None, models=None, use_model=False, report_meta=None):
        self.s, self.case_id, self.user = services, case_id, user
        self.template, self.workflow_id = template, workflow_id
        self.objectives = objectives or []
        self.investigator = investigator or {"observations": [], "dispositions": {}}
        self.models, self.use_model = models, use_model
        self.meta = report_meta or {}
        self.cites = CitationEngine(services.verification, case_id)
        self.sections = {k: {"section_id": k, "title": v, "statements": [], "tables": [], "figures": [],
                             "metrics": {}} for k, v in SECTIONS.items()}
        self.excluded, self.figures, self._n = [], [], 0
        self.repository = services.verification.repository

    # ------------------------------------------------------------------ statements
    def stmt(self, section, text, cls, refs=(), *, finding=None, artifact=None, extra=None):
        self._n += 1
        sid = f"S-{self._n:04d}"
        assessed = self.cites.assess(text, cls, list(refs))
        entry = {"statement_id": sid, "section": section, "text": text[:2000], "classification": cls,
                 "citations": assessed["citations"], "supported": assessed["supported"], "flags": assessed["flags"],
                 "token_check": assessed["token_check"], "missing_identifiers": assessed["missing_identifiers"]}
        if finding is not None:
            entry.update(finding_id=finding["finding_id"], finding_kind=finding["kind"],
                         finding_status=finding["status"], agent_id=finding["agent_id"],
                         agent_version=finding["agent_version"], review_required=finding.get("review_required", False),
                         confidence=finding.get("confidence"))
            ann = finding.get("verification_annotations") or []
            if ann:
                entry["verification_notes"] = [a["statement"][:300] for a in ann]
        if artifact:
            entry["artifact"] = artifact
        if extra:
            entry.update(extra)
        if cls in {FACT, HYPOTHESIS, CONFLICT} and not entry["supported"]:
            entry["excluded_from"] = section
            self.excluded.append(entry)
            return entry
        self.sections[section]["statements"].append(entry)
        return entry

    def finding_stmt(self, f):
        section = CAPABILITY_SECTION.get(f["capability"], "relationships")
        if f["kind"].startswith("TIMELINE_GAP_"):
            section = "gaps_limitations"
        cls = STATUS_CLASS.get(f["status"], HYPOTHESIS)
        disp = (self.investigator.get("dispositions") or {}).get(f["finding_id"])
        extra = None
        if disp:
            if disp["disposition"] == "EXCLUDED":
                self._n += 1
                self.excluded.append({"statement_id": f"S-{self._n:04d}", "section": section,
                                      "text": f["statement"][:2000], "classification": cls,
                                      "finding_id": f["finding_id"], "agent_id": f["agent_id"], "citations": [],
                                      "supported": False, "flags": ["EXCLUDED_BY_INVESTIGATOR"],
                                      "excluded_from": section, "investigator_reason": disp["reason"],
                                      "token_check": "NOT_APPLICABLE", "missing_identifiers": []})
                return
            extra = {"investigator_disposition": disp["disposition"], "investigator_reason": disp["reason"]}
            if disp["disposition"] == "DISPUTED":
                cls = CONFLICT
        text = f["statement"]
        if cls == HYPOTHESIS and f["status"] == "UNCERTAIN":
            text = f"Uncertain: {text}"
        self.stmt(section, text, cls, f.get("evidence_refs", []), finding=f, extra=extra)

    # ------------------------------------------------------------------ build
    def build(self) -> dict:
        outputs = aggregation.agent_outputs(self.repository, self.case_id, self.workflow_id)
        agg = aggregation.aggregate(outputs)
        self._case_section()
        self._objectives(outputs)
        self._inventory()
        self._methodology(outputs)
        order = {f["finding_id"]: i for i, f in enumerate(agg["findings"])}
        rank = {"OBSERVED": 0, "VERIFIED": 0, "INFERRED": 1, "UNCERTAIN": 2, "CONTRADICTED": 3, "ABSTAINED": 4}
        for f in sorted(agg["findings"], key=lambda f: (rank.get(f["status"], 5), order[f["finding_id"]])):
            self.finding_stmt(f)
        self._integrity()
        self._relationships(outputs)
        self._timeline(outputs)
        self._anomalies(outputs)
        self._behaviour(outputs)
        self._ldra()
        self._gaps(outputs, agg)
        self._observations()
        summary, narrative_meta = self._summary()
        self._references()
        content = self._content(outputs, agg, summary, narrative_meta)
        return content

    def _case_section(self):
        case = self.s.case(self.case_id)
        m = self.meta
        rows = [("Case id", self.case_id), ("Case number", case.get("case_number") or "not recorded"),
                ("Case title", case.get("title") or "not recorded"),
                ("Lead investigator", case.get("lead_investigator_id") or "not recorded"),
                ("Report", f"{m.get('report_number')} version {m.get('version')}"),
                ("Report type", self.template["content"]["report_type"]),
                ("Template", f"{self.template['template_id']} v{self.template['version']}"),
                ("Generated", f"{m.get('generated_at')} by {m.get('generated_by')}"),
                ("Workflow", self.workflow_id or "latest output of each agent")]
        for k, v in rows:
            self.stmt("case_information", f"{k}: {v}", CONTEXT)
        self.case_info = case

    def _objectives(self, outputs):
        objectives = list(self.objectives)
        if not objectives and self.workflow_id:
            with self.repository.lock:
                row = self.repository.connection.execute("SELECT objective FROM trinetra_workflows WHERE workflow_id=?",
                                                         (self.workflow_id,)).fetchone()
            if row:
                objectives = [row["objective"]]
        for o in objectives or ["No investigation objective was recorded for this report."]:
            self.stmt("objectives", o, CONTEXT)

    def _inventory(self):
        db = self.repository.connection
        with self.repository.lock:
            rows = db.execute("SELECT e.evidence_id, e.source_name, e.source_sha256, e.size_bytes, e.detected_domain, "
                              "e.detected_format, e.status, e.received_at, e.received_by, (SELECT COUNT(*) FROM "
                              "trinetra_records r WHERE r.evidence_id=e.evidence_id) n FROM trinetra_evidence e "
                              "WHERE e.case_id=? ORDER BY e.received_at, e.evidence_id", (self.case_id,)).fetchall()
        table = [["Evidence", "Source", "SHA-256", "Bytes", "Domain", "Records", "Status"]]
        for r in rows:
            self.stmt("evidence_inventory",
                      f"{r['source_name']} ({r['detected_domain']}, {r['detected_format']}, {r['size_bytes']} bytes, "
                      f"{r['n']} records) was received on {r['received_at'][:19]}Z; SHA-256 {r['source_sha256']}; "
                      f"status {r['status']}.", FACT,
                      [{"case_id": self.case_id, "evidence_id": r["evidence_id"]}])
            table.append([r["evidence_id"], r["source_name"], r["source_sha256"], str(r["size_bytes"]),
                          r["detected_domain"], str(r["n"]), r["status"]])
        self.sections["evidence_inventory"]["tables"].append({"title": "Evidence items", "rows": table})
        self.sections["evidence_inventory"]["metrics"] = {"evidence_items": len(rows),
                                                          "records": sum(r["n"] for r in rows)}

    def _methodology(self, outputs):
        table = [["Capability", "Agent", "Version", "Task", "Result SHA-256"]]
        for cap, o in outputs.items():
            self.stmt("methodology", f"{cap.replace('_', ' ').title()}: {o['agent_id']} ({o['agent_version']}) ran in "
                      f"task {o['task_id']}. Method: {(o['explanation'] or 'not described')[:600]}", METHOD,
                      artifact={"task_id": o["task_id"], "result_id": o["result_id"],
                                "result_sha256": o["result_sha256"]})
            table.append([cap, o["agent_id"], o["agent_version"] or "", o["task_id"], o["result_sha256"]])
        runs = self.s.verification._runs(self.case_id)
        latest = {}
        for r in runs:
            latest[r["kind"]] = r
        for kind, r in sorted(latest.items()):
            self.stmt("methodology", f"{kind.replace('_', ' ').title()} version {r['version']} was produced by "
                      f"{r['agent_id']} with algorithm {r['algorithm_version']} on {r['created_at'][:19]}Z; stored "
                      f"output {'intact' if r['stored_output_intact'] else 'FAILED its hash check'}.", METHOD,
                      artifact={"kind": kind, "version": r["version"], "output_sha256": r["output_sha256"]})
        self.stmt("methodology", f"This report was assembled by A23-FORENSIC-REPORTING ({REPORT_VERSION}) from the "
                  "stored outputs above; citations were checked against the evidence store with the Module 11 "
                  "verification rules, and identifiers in each statement were matched against its cited records.",
                  METHOD)
        self.sections["methodology"]["tables"].append({"title": "Agent outputs used", "rows": table})
        self.runs = latest

    def _integrity(self):
        status = self.s.verification.integrity_status_internal(self.case_id)
        counts = Counter(e["integrity"] for e in status)
        self.sections["integrity"]["metrics"] = {"verified": counts.get("VERIFIED", 0),
                                                 "failed": counts.get("FAILED", 0),
                                                 "not_yet_verified": counts.get("NOT_YET_VERIFIED", 0)}
        have = {s.get("finding_kind") for s in self.sections["integrity"]["statements"]}
        if "EVIDENCE_INTEGRITY" not in have:
            for e in status:
                if e["integrity"] == "VERIFIED":
                    self.stmt("integrity", f"{e['source_name']}: last integrity check {e['last_check']['checked_at'][:19]}Z"
                              " verified the stored bytes and records against their recorded hashes.", FACT,
                              [{"case_id": self.case_id, "evidence_id": e["evidence_id"]}])
        for e in status:
            if e["integrity"] != "VERIFIED":
                self.stmt("integrity", f"{e['source_name']}: integrity {e['integrity']} (status {e['status']}).",
                          LIMITATION)
        custody = self.s.verification.custody.verify(self.case_id)
        self.stmt("integrity", f"Chain of custody: {custody.get('entries', 0)} entries, chain "
                  f"{'valid' if custody.get('valid') else 'INVALID'}; checkpoints verified: "
                  f"{custody.get('checkpoints_verified', custody.get('checkpoints', 0))}.", METHOD,
                  artifact={"custody_head": custody.get("head")})
        self.custody = custody
        try:
            fr = self.s.verification.findings_report_internal(self.case_id)
            self.stmt("integrity", f"Findings verification report version {fr['report_version']}: "
                      f"{fr['findings']} findings checked; "
                      + ", ".join(f"{k} {v}" for k, v in fr["by_verification"].items())
                      + "; factual accuracy is not verified by that check.", METHOD,
                      artifact={"findings_report_version": fr["report_version"]})
        except NotFound:
            self.stmt("integrity", "No findings verification report exists for this case.", LIMITATION)
        from dfap.trinetra.custody.service import MEANING
        self.stmt("integrity", MEANING, LIMITATION)

    def _relationships(self, outputs):
        try:
            v = self.s.graph._version(self.case_id)
            graph = self.s.graph._load(self.case_id, v)
        except (NotFound, TrinetraError):
            self.stmt("relationships", "No knowledge graph exists for this case.", LIMITATION)
            return
        st = Counter(e.get("status", "OBSERVED") for e in graph["edges"].values())
        self.stmt("relationships", f"Knowledge graph version {v}: {len(graph['nodes'])} entities and "
                  f"{len(graph['edges'])} relationships (" + ", ".join(f"{k} {n}" for k, n in sorted(st.items()))
                  + "). Relationships marked INFERRED or CANDIDATE are not observed in the evidence.", METHOD,
                  artifact={"graph_version": v})
        self._labels = {n: x.get("label") or n for n, x in graph["nodes"].items()}
        fig = charts.graph_figure(graph, v)
        self.figures.append(fig)
        self.sections["relationships"]["figures"].append(fig["figure_id"])

    def _timeline(self, outputs):
        try:
            out = self.s.timeline.output_internal(self.case_id)
        except (NotFound, TrinetraError):
            self.stmt("timeline", "No reconstructed timeline exists for this case.", LIMITATION)
            return
        v, sm = out["run_version"], out["summary"]
        self.stmt("timeline", f"Timeline version {v} places {sm.get('events', 0)} events between "
                  f"{sm.get('first_utc')} and {sm.get('last_utc')} (UTC); {sm.get('conflicts', 0)} conflicting "
                  f"timestamps ({sm.get('conflicts_explained_by_clock_offset', 0)} explained by a source clock offset), "
                  f"{sm.get('duplicates', 0)} duplicate reports and {sm.get('alternative_timelines', 0)} alternative "
                  "timelines are recorded.", METHOD, artifact={"timeline_version": v})
        with self.repository.lock:
            rows = [dict(r) for r in self.repository.connection.execute(
                "SELECT event_id, start_utc, domain, certainty, actor FROM trinetra_timeline_events WHERE case_id=? "
                "AND version=?", (self.case_id, v))]
        conflict_days = set()
        for c in out.get("conflicts", []):
            for a in c.get("alternatives", [])[:1]:
                if a.get("start_utc"):
                    conflict_days.add(a["start_utc"][:10])
        fig = charts.timeline_figure(rows, v, conflict_days)
        self.figures.append(fig)
        self.sections["timeline"]["figures"].append(fig["figure_id"])
        self._actor_counts = Counter(r["actor"] for r in rows if r.get("actor"))

    def _anomalies(self, outputs):
        try:
            out = self.s.anomaly.output_internal(self.case_id)
        except (NotFound, TrinetraError):
            out = None
        if out is None:
            self.stmt("anomalies", "No anomaly detection run exists for this case.", LIMITATION)
            anomalies, summary = [], {}
        else:
            anomalies = out.get("anomalies", [])
            ran = [d for d, x in out.get("detectors", {}).items() if x.get("status") == "RAN"]
            units = sum(x.get("units_scored", 0) for x in out.get("detectors", {}).values())
            summary = {"detectors_run": len(ran), "units_scored": units, "anomalies": len(anomalies)}
            self.stmt("anomalies", f"Anomaly detection version {out['run_version']} ran {len(ran)} detector(s) "
                      f"({', '.join(sorted(ran))}) over {units} scored unit(s) and reported {len(anomalies)} "
                      "anomaly(ies). An anomaly is a statistical deviation for review, not evidence of wrongdoing.",
                      METHOD, artifact={"anomaly_version": out["run_version"]})
            if out.get("interpretation"):
                self.stmt("anomalies", out["interpretation"][:1500], LIMITATION)
        fig = charts.activity_figure(getattr(self, "_actor_counts", Counter()), getattr(self, "_labels", {}),
                                     anomalies, summary)
        self.figures.append(fig)
        self.sections["anomalies"]["figures"].append(fig["figure_id"])

    def _behaviour(self, outputs):
        try:
            out = self.s.behaviour.output_internal(self.case_id)
        except (NotFound, TrinetraError):
            self.stmt("behaviour", "No behaviour analysis run exists for this case.", LIMITATION)
            return
        sm = out.get("summary", {})
        self.stmt("behaviour", f"Behaviour analysis version {out['run_version']} profiled {sm.get('subjects', 0)} "
                  f"subject(s); {sm.get('insufficient_data', 0)} profile(s) had insufficient data for a finding.",
                  METHOD, artifact={"behaviour_version": out["run_version"]})
        if out.get("interpretation"):
            self.stmt("behaviour", out["interpretation"][:1500], LIMITATION)

    def _ldra(self):
        ldra = self.s.ldra
        if ldra is None:
            self.stmt("ldra", "The LDRA module is not configured.", LIMITATION)
            return
        with self.repository.lock:
            rows = self.repository.connection.execute(
                "SELECT request_id, request_number, status, current_version, created_at FROM trinetra_ldra_requests "
                "WHERE case_id=? ORDER BY created_at, request_id", (self.case_id,)).fetchall()
        table = [["Request", "Status", "Version", "Dataset", "Created"]]
        for r in rows:
            content, _ = ldra._version(r["request_id"], r["current_version"])
            self.stmt("ldra", f"Legal data request {r['request_number']} ({content['dataset_type']}, objective "
                      f"{content.get('objective') or 'manual'}) is {r['status']} at version {r['current_version']}. "
                      "TRINETRA does not send requests; issue is recorded manually by an authorized person.", CONTEXT,
                      artifact={"request_id": r["request_id"]})
            table.append([r["request_number"], r["status"], str(r["current_version"]), content["dataset_type"],
                          r["created_at"][:19]])
        if not rows:
            self.stmt("ldra", "No legal data request has been prepared for this case.", CONTEXT)
        self.sections["ldra"]["tables"].append({"title": "Legal data requests", "rows": table})
        self.sections["ldra"]["metrics"] = dict(Counter(r["status"] for r in rows))
        try:
            analysis = ldra.analysis_internal(self.case_id)
            self.stmt("ldra", f"LDRA gap analysis version {analysis['version']} lists {len(analysis.get('gaps', []))} "
                      f"gap(s) and {len(analysis.get('recommendations', []))} request recommendation(s) for human "
                      "review.", METHOD, artifact={"gap_analysis_version": analysis["version"]})
            self._ldra_gaps = analysis.get("gaps", [])
        except NotFound:
            self._ldra_gaps = []

    def _gaps(self, outputs, agg):
        sec = "gaps_limitations"
        for g in getattr(self, "_ldra_gaps", [])[:200]:
            self.stmt(sec, f"Evidence gap ({g.get('kind')}): {g.get('statement', '')[:600]}", LIMITATION,
                      artifact={"gap_id": g.get("gap_id")})
        for c in agg["conflicts"]:
            if c["basis"] == "OPPOSING_STATUS_SAME_RECORD":
                fs = {f["finding_id"]: f for f in agg["findings"]}
                refs = [r for fid in c["finding_ids"] for r in fs[fid].get("evidence_refs", [])
                        if r.get("record_id") == c.get("record_id")][:2]
                self.stmt(sec, f"Unresolved conflict between findings: {c['statement']}", CONFLICT, refs,
                          extra={"conflict_finding_ids": c["finding_ids"]})
        seen = set()
        for cap, o in outputs.items():
            for lim in o["limitations"]:
                key = lim.strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    self.stmt(sec, f"{o['agent_id']}: {lim[:900]}", LIMITATION)
        for lim in REPORT_LIMITATIONS:
            self.stmt(sec, lim, LIMITATION)
        if agg["duplicates"]:
            self.stmt(sec, f"{len(agg['duplicates'])} duplicate finding(s) reported by more than one agent or run were "
                      "merged; the first report of each is kept.", METHOD)
        for e in self.excluded:
            self.stmt(sec, f"Excluded from {SECTIONS[e['excluded_from']].lower()} ({', '.join(e['flags'])}): "
                      f"{e['text'][:500]}", LIMITATION,
                      extra={"excluded_statement_id": e["statement_id"], "finding_id": e.get("finding_id")})
        self.aggregation = agg

    def _observations(self):
        for o in self.investigator.get("observations") or []:
            refs = o.get("evidence_refs") or []
            entry = self.stmt("investigator_observations", f"Investigator observation ({o['author']}, {o['at'][:19]}Z): "
                              f"{o['text']}", OBSERVATION, refs)
            entry["note"] = "Recorded by an investigator; not verified by TRINETRA."
        if not self.investigator.get("observations"):
            self.stmt("investigator_observations", "No investigator observation has been recorded.", CONTEXT)

    def _summary(self):
        opts = self.template["content"]["options"]
        n = opts.get("summary_sentences", 8)
        if self.use_model:
            sentences, meta = narrative.model_summary(self.models, self.sections, n, case_id=self.case_id,
                                                      actor=self.user.user_id)
        else:
            sentences, meta = narrative.deterministic(self.sections, n), {"mode": "DETERMINISTIC",
                                                                          "reason": "deterministic generation requested"}
        by_id = {s["statement_id"]: s for sec in self.sections.values() for s in sec["statements"]}
        for s in sentences:
            cites = []
            for sid in s["statement_ids"]:
                cites += by_id[sid]["citations"] if sid in by_id else []
            self._n += 1
            self.sections["executive_summary"]["statements"].append({
                "statement_id": f"S-{self._n:04d}", "section": "executive_summary", "text": s["text"],
                "classification": SUMMARY, "derived_from": s["statement_ids"],
                "citations": list(dict.fromkeys(cites))[:20], "supported": True, "flags": [],
                "token_check": "NOT_APPLICABLE", "missing_identifiers": []})
        return sentences, meta

    def _references(self):
        table = [["Citation", "Evidence", "Source", "Record", "Row", "Row SHA-256", "Integrity", "Status"]]
        for c in self.cites.table().values():
            table.append([c["citation_id"], c["evidence_id"] or "", c["source_name"] or "", c["record_id"] or "",
                          "" if c["record_index"] is None else str(c["record_index"]), c["row_sha256"] or "",
                          c["integrity"] or "", c["status"]])
        self.sections["references"]["tables"].append({"title": "Citations", "rows": table})
        self.stmt("references", f"{len(table) - 1} citation(s) were validated against the evidence store; each record "
                  "can be retrieved by an authorized user through the records API of this case.", METHOD)

    # ------------------------------------------------------------------ content
    def _content(self, outputs, agg, summary, narrative_meta) -> dict:
        all_statements = [s for sec in self.sections.values() for s in sec["statements"]]
        claims = [s for s in all_statements if s["classification"] in {FACT, HYPOTHESIS, CONFLICT}]
        facts = [s for s in claims if s["classification"] == FACT]
        cites = self.cites.table()
        validation = {
            "statements": len(all_statements), "claims": len(claims), "facts": len(facts),
            "hypotheses": sum(1 for s in claims if s["classification"] == HYPOTHESIS),
            "conflicts": sum(1 for s in claims if s["classification"] == CONFLICT),
            "excluded": len(self.excluded),
            "excluded_by_flag": dict(sorted(Counter(f for e in self.excluded for f in e["flags"]).items())),
            "citations": len(cites), "citations_verified": sum(1 for c in cites.values() if c["status"] == "VERIFIED"),
            "facts_with_verified_citations": sum(1 for s in facts if s["citations"] and all(
                cites[c]["status"] == "VERIFIED" for c in s["citations"])),
            "identifier_checks": dict(sorted(Counter(s["token_check"] for s in claims).items())),
            "factual_accuracy": "NOT_VERIFIED",
        }
        validation["all_facts_verified"] = validation["facts_with_verified_citations"] == len(facts)
        inputs = {cap: {k: o[k] for k in ("agent_id", "agent_version", "task_id", "workflow_id", "result_id",
                                         "result_sha256", "at")} for cap, o in outputs.items()}
        return {
            "schema": REPORT_VERSION, "case_id": self.case_id,
            "report": {k: self.meta.get(k) for k in ("report_id", "report_number", "version", "generated_at",
                                                     "generated_by")},
            "report_type": self.template["content"]["report_type"],
            "template": {"template_id": self.template["template_id"], "version": self.template["version"],
                         "content_sha256": self.template["content_sha256"], "title": self.template["content"]["title"],
                         "sections": self.template["content"]["sections"], "options": self.template["content"]["options"]},
            "workflow_id": self.workflow_id, "inputs": inputs,
            "runs": {k: {"version": r["version"], "output_sha256": r["output_sha256"]} for k, r in self.runs.items()},
            "custody_head": self.custody.get("head"),
            "sections": [self.sections[k] for k in SECTIONS],
            "excluded_statements": self.excluded, "citations": cites, "figures": self.figures,
            "aggregation": {"findings_reported": agg["total_reported"], "findings_kept": len(agg["findings"]),
                            "duplicates": agg["duplicates"][:1000], "conflicts": agg["conflicts"][:1000],
                            "verification_annotations_folded": agg["annotations_folded"]},
            "validation": validation, "narrative": narrative_meta,
            "investigator": self.investigator, "disclaimer": DISCLAIMER,
        }

