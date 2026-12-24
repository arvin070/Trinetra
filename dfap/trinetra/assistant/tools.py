"""Approved investigation tools of the AI Investigation Assistant (program Module 14, M14.04/M14.05).

The assistant can only call the tools listed in ``TOOLS``. Each tool has:

* a strict pydantic argument model (unknown fields rejected, identifiers matched against TRINETRA id
  patterns, bounded depths and limits) - there is no free-form query, SQL or shell tool;
* the case permission it needs, re-checked for the caller on every call (``guard.require_principal``);
* the M04 capability whose agent produced the data it reads: the agent is looked up in the M04 registry
  (``AgentCatalog.select``) and a tool whose agent is disabled, unhealthy or missing is not run;
* ``consequential``: a consequential tool (drafting a legal request, generating a report draft, running a
  gap analysis) is never run by the assistant. It becomes a *proposed action* that the human user confirms
  through the assistant API; confirmation re-checks the user's permissions, and the downstream workflow's
  own approvals (e.g. designated legal approval of a request) still apply.

Tools return *claim candidates*: ``{"text", "classification", "refs", "source"}``. Text is built from the
stored values only, so every identifier it contains comes from the records it cites.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dfap.trinetra.errors import AuthorizationDenied, NotFound, TrinetraError, ValidationFailed

READ, VIEW, CREATE = "VERIFY_EVIDENCE", "VIEW_REQUEST", "CREATE_REQUEST"
FACT_EDGE = {"OBSERVED", "VERIFIED"}
ENT = r"^ENT-[A-F0-9]{8,40}$"
REC = r"^REC-[A-F0-9]{8,40}$"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoArgs(_Args):
    pass


class SearchArgs(_Args):
    query: str = Field(min_length=1, max_length=500)
    kinds: list[str] = Field(default_factory=list, max_length=8)
    limit: int = Field(default=8, ge=1, le=25)


class RecordArgs(_Args):
    record_id: str = Field(pattern=REC)


class EntityTextArgs(_Args):
    text: str = Field(min_length=1, max_length=2000)


class NodeArgs(_Args):
    node_id: str = Field(pattern=ENT)
    depth: int = Field(default=1, ge=1, le=2)
    include_inferred: bool = False


class PathArgs(_Args):
    source: str = Field(pattern=ENT)
    target: str = Field(pattern=ENT)
    max_depth: int = Field(default=4, ge=1, le=4)


class EntityFilterArgs(_Args):
    entity_ids: list[str] = Field(default_factory=list, max_length=5)
    labels: list[str] = Field(default_factory=list, max_length=5)
    limit: int = Field(default=10, ge=1, le=50)


class LegalStatusArgs(_Args):
    request_id: str | None = Field(default=None, pattern=r"^LDQ-[A-F0-9]{8,40}$")


class DraftRequestArgs(_Args):
    recommendation_ids: list[str] = Field(min_length=1, max_length=10)

    def model_post_init(self, _):
        import re
        if any(not re.fullmatch(r"LRC-[A-F0-9]{8,40}", r) for r in self.recommendation_ids):
            raise ValueError("recommendation ids must look like LRC-…")


class ReportDraftArgs(_Args):
    template_id: str | None = Field(default=None, pattern=r"^[A-Z0-9][A-Z0-9-]{2,63}$")


@dataclass
class ToolContext:
    user: object
    credential: str
    case_id: str
    permissions: frozenset
    index: object
    names: tuple = ()


@dataclass
class ToolSpec:
    name: str
    description: str
    args: type
    permission: str
    capability: str | None
    handler: Callable
    consequential: bool = False
    proposal_text: str = ""


def claim(text, classification, refs=(), *, source, **extra) -> dict:
    return {"text": text, "classification": classification, "refs": [dict(r) for r in refs][:12],
            "source": source, **extra}


def _refs(refs, case_id):
    return [{"case_id": r.get("case_id") or case_id, "evidence_id": r.get("evidence_id"),
             "record_id": r.get("record_id"), "row_sha256": r.get("row_sha256")} for r in refs or [] if r]


class ToolRunner:
    def __init__(self, *, guard, catalog=None, graph=None, timeline=None, anomaly=None, behaviour=None, ldra=None,
                 reporting=None, resolution=None, repository=None):
        self.guard, self.catalog = guard, catalog
        self.graph, self.timeline, self.anomaly, self.behaviour = graph, timeline, anomaly, behaviour
        self.ldra, self.reporting, self.resolution, self.repository = ldra, reporting, resolution, repository
        self.tools = {t.name: t for t in self._specs()}

    # ------------------------------------------------------------------ registry of tools
    def _specs(self) -> list[ToolSpec]:
        T = ToolSpec
        return [
            T("case_overview", "Evidence, integrity, analysis, conflict, gap, legal-request and report counts.",
              NoArgs, READ, None, self.case_overview),
            T("search_evidence", "Hybrid search over the case's findings, records and evidence items.",
              SearchArgs, READ, None, self.search_evidence),
            T("get_record", "One preserved evidence record with its source reference.", RecordArgs, READ, None,
              self.get_record),
            T("find_entities", "Entities of the case knowledge graph named in a text.", EntityTextArgs, READ,
              "LINK_ANALYSIS", self.find_entities),
            T("graph_neighbours", "Evidence-backed relationships of one entity (depth 1-2).", NodeArgs, READ,
              "LINK_ANALYSIS", self.graph_neighbours),
            T("graph_path", "Shortest chain of recorded relationships between two entities (at most 4).",
              PathArgs, READ, "LINK_ANALYSIS", self.graph_path),
            T("transactions", "Financial transaction records involving the given entities.", EntityFilterArgs,
              READ, "DIGITAL_FOOTPRINT_FUSION", self.transactions),
            T("timeline_events", "Reconstructed timeline events and timeline findings.", EntityFilterArgs, READ,
              "TIMELINE_RECONSTRUCTION", self.timeline_events),
            T("anomalies", "Anomaly detection results with their statistical basis.", EntityFilterArgs, READ,
              "ANOMALY_DETECTION", self.anomalies),
            T("behaviour_findings", "Behavioural pattern findings (algorithmic inferences).", EntityFilterArgs,
              READ, "BEHAVIOUR_ANALYSIS", self.behaviour_findings),
            T("evidence_gaps", "Evidence gaps, open questions and recommended data requests.", NoArgs, VIEW,
              "EVIDENCE_GAP_IDENTIFICATION", self.evidence_gaps),
            T("legal_request_status", "Status of the case's legal data requests.", LegalStatusArgs, VIEW,
              "LEGAL_REQUEST_DRAFTING", self.legal_request_status),
            T("report_status", "Forensic report status and readiness checks.", NoArgs, READ, "FORENSIC_REPORTING",
              self.report_status),
            T("conflicts", "Contradictory findings preserved by the analysis agents.", NoArgs, READ, None,
              self.conflicts),
            T("draft_legal_request", "Create a DRAFT legal data request from gap recommendations (needs your "
              "confirmation; designated legal approval still applies).", DraftRequestArgs, CREATE,
              "LEGAL_REQUEST_DRAFTING", self._draft_request, consequential=True,
              proposal_text="Create a draft legal data request from recommendation(s) {recommendation_ids}"),
            T("generate_report_draft", "Generate a forensic report DRAFT (needs your confirmation; review and "
              "approval still apply).", ReportDraftArgs, READ, "FORENSIC_REPORTING", self._report_draft,
              consequential=True, proposal_text="Generate a new forensic report draft"),
            T("run_gap_analysis", "Run the evidence gap analysis (needs your confirmation).", NoArgs, READ,
              "EVIDENCE_GAP_IDENTIFICATION", self._gap_analysis, consequential=True,
              proposal_text="Run the evidence gap analysis for this case"),
        ]

    def describe(self, ctx: ToolContext | None = None) -> list[dict]:
        out = []
        for t in self.tools.values():
            agent, reason = self._agent(t)
            out.append({"name": t.name, "description": t.description, "permission": t.permission,
                        "capability": t.capability, "agent_id": agent, "consequential": t.consequential,
                        "available": reason is None and (ctx is None or t.permission in ctx.permissions),
                        "unavailable_reason": reason or (None if ctx is None or t.permission in ctx.permissions
                                                         else f"requires {t.permission}"),
                        "arguments": t.args.model_json_schema().get("properties", {})})
        return out

    def _agent(self, tool) -> tuple[str | None, str | None]:
        if tool.capability is None or self.catalog is None:
            return None, None
        spec, reason = self.catalog.select(tool.capability)
        return (spec.agent_id, None) if spec is not None else (None, reason or "agent unavailable")

    # ------------------------------------------------------------------ execution
    def run(self, ctx: ToolContext, name: str, raw_args: dict | None = None, *, confirmed: bool = False) -> dict:
        start = time.monotonic()
        trace = {"tool": name, "status": "PENDING", "arguments": {}, "agent_id": None}
        tool = self.tools.get(name)
        if tool is None:
            return {**trace, "status": "REJECTED", "error": "UNKNOWN_TOOL", "claims": []}
        try:
            args = tool.args(**(raw_args or {}))
        except (ValidationError, ValueError, TypeError) as exc:
            return {**trace, "status": "REJECTED", "error": "INVALID_ARGUMENTS",
                    "detail": str(exc).splitlines()[0][:200], "claims": []}
        trace["arguments"] = args.model_dump()
        agent, reason = self._agent(tool)
        trace["agent_id"] = agent
        if reason:
            return {**trace, "status": "UNAVAILABLE", "error": "AGENT_UNAVAILABLE", "detail": reason[:300],
                    "claims": []}
        try:
            self.guard.require_principal(ctx.user.user_id, ctx.case_id, tool.permission)
        except AuthorizationDenied:
            return {**trace, "status": "DENIED", "error": "PERMISSION_DENIED",
                    "detail": f"requires {tool.permission}", "claims": []}
        if tool.consequential and not confirmed:
            shown = {k: ", ".join(v) if isinstance(v, list) else v for k, v in args.model_dump().items()}
            return {**trace, "status": "PROPOSED", "claims": [], "proposal": tool.proposal_text.format(**shown)}
        try:
            out = tool.handler(ctx, args) or {}
        except NotFound as exc:
            out = {"claims": [], "notes": [f"NOT_AVAILABLE: {exc.public_message if hasattr(exc, 'public_message') else exc}"]}
        except (AuthorizationDenied, ValidationFailed):
            raise
        except TrinetraError as exc:
            return {**trace, "status": "FAILED", "error": exc.code, "claims": [],
                    "elapsed_seconds": round(time.monotonic() - start, 4)}
        return {**trace, "status": "COMPLETED", "claims": out.get("claims", []), "data": out.get("data", {}),
                "notes": out.get("notes", []), "elapsed_seconds": round(time.monotonic() - start, 4)}

    # ------------------------------------------------------------------ helpers
    def _chunks(self, ctx, kinds):
        return ctx.index.chunks(ctx.case_id, kinds=kinds, permissions=ctx.permissions)

    @staticmethod
    def _chunk_claim(h, tool):
        return claim(h["text"][:600], h["classification"], h["evidence_refs"],
                     source={"tool": tool, "chunk_id": h["chunk_id"], "kind": h["kind"], "id": h["source_id"],
                             "agent_id": h.get("agent_id")}, chunk_id=h["chunk_id"],
                     injection_flags=h.get("injection_flags") or [])

    def _graph_nodes(self, ctx) -> list[dict]:
        if self.graph is None:
            return []
        items, offset = [], 0
        while True:
            page = self.graph.search_nodes(credential=ctx.credential, case_id=ctx.case_id, offset=offset, limit=500)
            items += page["items"]
            offset += 500
            if offset >= page["total"] or offset >= 5000:
                return items

    # ------------------------------------------------------------------ read-only tools
    def case_overview(self, ctx, args):
        db = self.repository.connection
        with self.repository.lock:
            ev = [dict(r) for r in db.execute("SELECT evidence_id, source_name, status FROM trinetra_evidence "
                                              "WHERE case_id=?", (ctx.case_id,))]
            records = db.execute("SELECT COUNT(*) FROM trinetra_records WHERE case_id=?",
                                 (ctx.case_id,)).fetchone()[0]
            wf = [dict(r) for r in db.execute("SELECT workflow_id, status, created_at FROM trinetra_workflows WHERE "
                                              "case_id=? ORDER BY created_at DESC LIMIT 5", (ctx.case_id,))]
        evidence = self._chunks(ctx, {"EVIDENCE"})
        claims, integrity = [], {}
        for h in evidence:
            integrity[h["meta"].get("integrity") or "NOT_YET_VERIFIED"] = integrity.get(
                h["meta"].get("integrity") or "NOT_YET_VERIFIED", 0) + 1
        refs = [r for h in evidence for r in h["evidence_refs"]]
        claims.append(claim(f"The case holds {len(ev)} evidence item(s) with {records} preserved record(s); latest "
                            "integrity checks: " + ", ".join(f"{k} {v}" for k, v in sorted(integrity.items())) + ".",
                            "FACT", refs, source={"tool": "case_overview", "id": "evidence"}))
        findings = self._chunks(ctx, {"FINDING"})
        by_class = {}
        for h in findings:
            by_class[h["classification"]] = by_class.get(h["classification"], 0) + 1
        if findings:
            claims.append(claim(f"The analysis agents recorded {len(findings)} finding(s): "
                                f"{by_class.get('FACT', 0)} stated by source records or verified, "
                                f"{by_class.get('HYPOTHESIS', 0)} algorithmic inference(s) and "
                                f"{by_class.get('CONFLICT', 0)} contradicted finding(s).", "STATUS",
                                source={"tool": "case_overview", "id": "findings"}))
        conflicts = self._chunks(ctx, {"CONFLICT"})
        if conflicts:
            claims.append(claim(f"{len(conflicts)} conflict(s) between findings are preserved and unresolved.",
                                "STATUS", source={"tool": "case_overview", "id": "conflicts"}))
        if wf:
            claims.append(claim(f"The latest workflow {wf[0]['workflow_id']} is {wf[0]['status']}.", "STATUS",
                                source={"tool": "case_overview", "id": wf[0]["workflow_id"]}))
        top = [h for h in findings if h["classification"] == "FACT" and h["capability"] != "EVIDENCE_INTEGRITY_VERIFICATION"]
        top.sort(key=lambda h: (-len(h["evidence_refs"]), h["chunk_id"]))
        claims += [self._chunk_claim(h, "case_overview") for h in top[:4]]
        hyps = [h for h in findings if h["classification"] == "HYPOTHESIS"][:2]
        claims += [self._chunk_claim(h, "case_overview") for h in hyps]
        return {"claims": claims, "data": {"evidence_items": len(ev), "records": records, "integrity": integrity,
                                           "findings_by_class": by_class, "conflicts": len(conflicts),
                                           "workflows": wf}}

    def search_evidence(self, ctx, args):
        res = ctx.index.search(ctx.case_id, args.query, kinds=set(args.kinds) or None, names=ctx.names,
                               permissions=ctx.permissions, limit=args.limit)
        return {"claims": [self._chunk_claim(h, "search_evidence") for h in res["hits"]],
                "data": {"considered": res["considered"], "semantic": res["semantic"],
                         "dropped": len(res["dropped"]), "hits": [{"chunk_id": h["chunk_id"], "score": h["score"],
                                                                   "kind": h["kind"]} for h in res["hits"]]}}

    def get_record(self, ctx, args):
        hits = [h for h in self._chunks(ctx, {"RECORD"}) if h["source_id"] == args.record_id]
        if not hits:
            raise NotFound("Record not found in this case")
        return {"claims": [self._chunk_claim(hits[0], "get_record")], "data": {"record": hits[0]["meta"]}}

    def find_entities(self, ctx, args):
        from dfap.trinetra.assistant.index import trigram_similarity
        from dfap.trinetra.reporting.citations import identifier_tokens
        text = args.text
        low = text.lower()
        tokens = {v for _, v in identifier_tokens(text)}
        digits = {"".join(ch for ch in t if ch.isdigit()) for t in tokens}
        found, words_ = [], low.split()
        for n in self._graph_nodes(ctx):
            label = str(n.get("label") or "")
            if not label:
                continue
            ll, score = label.lower(), 0.0
            if n["node_type"] == "PERSON":
                if ll in low:
                    score = 1.0
                elif len(ll.split()) >= 2:
                    k = len(ll.split())
                    for i in range(len(words_) - k + 1):
                        score = max(score, trigram_similarity(" ".join(words_[i:i + k]), ll))
            else:
                d = "".join(ch for ch in label if ch.isdigit())
                if ll in low or label.upper() in tokens or (len(d) >= 7 and d in digits):
                    score = 1.0
            if score >= 0.72:
                found.append({"node_id": n["node_id"], "label": label, "node_type": n["node_type"],
                              "match": round(score, 3), "resolution_status": n.get("resolution_status")})
        found.sort(key=lambda x: (-x["match"], -len(x["label"]), x["node_id"]))
        return {"claims": [], "data": {"entities": found[:5]}}

    def _edge_claim(self, ctx, e, labels):
        src, tgt = labels.get(e["source"], e["source"]), labels.get(e["target"], e["target"])
        verb = e["edge_type"].lower().replace("_", " ")
        when = ""
        if e.get("first_seen"):
            when = f", first {e['first_seen']}" + (f", last {e['last_seen']}" if e.get("last_seen") and
                                                    e["last_seen"] != e["first_seen"] else "")
        refs = _refs(e.get("evidence_refs"), ctx.case_id)
        cls = "FACT" if e["status"] in FACT_EDGE and refs else "HYPOTHESIS"
        n = e.get("evidence_count") or len(refs)
        text = (f"{src} {verb} {tgt}; recorded in {n} record(s){when}" if refs else
                f"{src} is attributed to identifier {tgt} by entity resolution (inferred, {verb})")
        if e.get("contradicting_evidence"):
            cls, text = "CONFLICT", text + "; contradicting evidence is recorded for this relationship"
        if e.get("shared_identifier"):
            text += "; the identifier is shared by several entities"
        return claim(text, cls, refs[:10], source={"tool": "graph", "id": e["edge_id"], "status": e["status"]})

    def graph_neighbours(self, ctx, args):
        statuses = ["OBSERVED", "VERIFIED"] + (["INFERRED"] if args.include_inferred else [])
        out = self.graph.neighborhood(credential=ctx.credential, case_id=ctx.case_id, node_id=args.node_id,
                                      depth=args.depth, statuses=statuses, max_nodes=100)
        labels = {n["node_id"]: n["label"] for n in out["nodes"]}
        edges = sorted(out["edges"], key=lambda e: (-(e.get("evidence_count") or 0), e["edge_id"]))
        claims = [self._edge_claim(ctx, e, labels) for e in edges[:15]]
        notes = [out["basis"]["interpretation"]] + (["TRUNCATED"] if out.get("truncated") else [])
        return {"claims": claims, "notes": notes,
                "data": {"center": args.node_id, "nodes": len(out["nodes"]), "edges": len(out["edges"]),
                         "graph_version": out["version"]}}

    def graph_path(self, ctx, args):
        out = self.graph.path(credential=ctx.credential, case_id=ctx.case_id, source=args.source,
                              target=args.target, max_depth=args.max_depth)
        basis = "OBSERVED_OR_VERIFIED"
        if not out["found"]:
            out = self.graph.path(credential=ctx.credential, case_id=ctx.case_id, source=args.source,
                                  target=args.target, max_depth=args.max_depth,
                                  statuses=["OBSERVED", "VERIFIED", "INFERRED"])
            basis = "INCLUDING_INFERRED"
        if not out["found"]:
            return {"claims": [], "data": {"found": False}, "notes": [out.get("explanation", "")]}
        labels = {n["node_id"]: n["label"] for n in out["nodes"]}
        claims = [self._edge_claim(ctx, e, labels) for e in out["edges"]]
        if basis == "INCLUDING_INFERRED":
            for c in claims:
                if c["classification"] == "FACT":
                    c["classification"] = "HYPOTHESIS"
        direct = out["length"] == 1
        via = [n["label"] for n in out["nodes"][1:-1]]
        return {"claims": claims, "notes": [out["explanation"]],
                "data": {"found": True, "direct": direct, "length": out["length"], "via": via, "basis": basis,
                         "graph_version": out["version"]}}

    def _match(self, h, labels):
        if not labels:
            return True
        meta = h["meta"]
        vals = {str(v).lower() for v in meta.get("names", [])} | {str(i["value"]).lower()
                                                                  for i in meta.get("identifiers", [])}
        return any(lab.lower() in vals for lab in labels)

    def transactions(self, ctx, args):
        recs = [h for h in self._chunks(ctx, {"RECORD"}) if h["meta"].get("domain") == "FINANCIAL"
                and self._match(h, args.labels)]
        recs.sort(key=lambda h: (h["occurred_at"] or "9999", h["source_id"]))
        claims, totals = [], {}
        for h in recs:
            m = h["meta"]
            try:
                totals[m.get("currency") or "UNSPECIFIED"] = totals.get(m.get("currency") or "UNSPECIFIED", 0.0) + \
                    float(str(m.get("amount")).replace(",", ""))
            except (TypeError, ValueError):
                pass
        if recs:
            refs = [r for h in recs for r in h["evidence_refs"]]
            who = f" involving {', '.join(args.labels)}" if args.labels else ""
            total_text = "; ".join(f"{v:,.2f} {k}".replace(".00 ", " ") for k, v in sorted(totals.items()))
            claims.append(claim(f"{len(recs)} financial transaction record(s){who} are held, totalling {total_text} "
                                "as recorded (amounts are summed as stated in the source; not reconciled).", "FACT",
                                refs[:12], source={"tool": "transactions", "id": "total"}))
        for h in recs[:args.limit]:
            m = h["meta"]
            frm = next((i["value"] for i in m.get("identifiers", []) if i["role"] == "ACTOR" and i["type"] == "ACCOUNT"), "?")
            to = next((i["value"] for i in m.get("identifiers", []) if i["role"] == "TARGET" and i["type"] == "ACCOUNT"), "?")
            actor = ", ".join(m["parties"]["actor"]) or "an unnamed holder"
            target = ", ".join(m["parties"]["target"]) or "an unnamed beneficiary"
            when = h["occurred_at"] or "an unrecorded time"
            claims.append(claim(f"At {when}, {actor} (account {frm}) transferred {m.get('amount')} "
                                f"{m.get('currency') or ''} to {target} (account {to}) [{m.get('source_name')} row "
                                f"{m.get('record_index')}]", "FACT", h["evidence_refs"],
                                source={"tool": "transactions", "id": h["source_id"], "chunk_id": h["chunk_id"]},
                                chunk_id=h["chunk_id"], injection_flags=h.get("injection_flags") or []))
        fusion = [h for h in self._chunks(ctx, {"FINDING"}) if h["meta"].get("kind") == "TRANSFERRED_TO"
                  and (not args.labels or any(lab.lower() in h["text"].lower() for lab in args.labels))]
        return {"claims": claims, "data": {"records": len(recs), "totals": totals,
                                           "fusion_findings": [h["source_id"] for h in fusion[:20]]}}

    def timeline_events(self, ctx, args):
        claims, notes = [], []
        if self.timeline is not None:
            try:
                entity = args.entity_ids[0] if args.entity_ids else None
                out = self.timeline.timeline(credential=ctx.credential, case_id=ctx.case_id, entity_id=entity,
                                             limit=200)
                items = out["items"]
                for e in items[:args.limit]:
                    t = e["time"]
                    ents = e.get("entities") or {}
                    who = ents.get("actor_label") or "an unidentified party"
                    # counterparts as the record states them (identifiers), not as entity resolution names them
                    tids = [x.split(":", 1)[-1] for x in (e.get("identifiers") or {}).get("target", [])][:3]
                    other = ", ".join(tids) or "no recorded counterpart"
                    ref = e.get("evidence_ref") or {}
                    cert = t.get("certainty")
                    claims.append(claim(f"{t.get('start_utc') or t.get('earliest_utc')}: {e['event_type'].lower().replace('_', ' ')} "
                                        f"by {who}; counterpart {other}; time {cert.lower() if cert else 'uncertain'}; "
                                        f"{ref.get('source_name')} row {ref.get('record_index')}",
                                        "FACT" if cert in {"EXACT", "APPROXIMATE"} else "HYPOTHESIS",
                                        _refs([ref], ctx.case_id), source={"tool": "timeline_events",
                                                                            "id": e["event_id"]}))
                notes.append(f"{out['total']} timeline event(s) in version {out['version']}"
                             + (f" for {entity}" if entity else "") + "; first events shown.")
            except NotFound:
                notes.append("NOT_AVAILABLE: no timeline has been reconstructed for this case")
        tl = [h for h in self._chunks(ctx, {"FINDING"}) if h["capability"] == "TIMELINE_RECONSTRUCTION"]
        tl.sort(key=lambda h: ({"CONFLICT": 0, "HYPOTHESIS": 1}.get(h["classification"], 2), h["chunk_id"]))
        claims += [self._chunk_claim(h, "timeline_events") for h in tl[:6]]
        return {"claims": claims, "notes": notes}

    def anomalies(self, ctx, args):
        claims, notes = [], []
        try:
            out = self.anomaly.anomalies(credential=ctx.credential, case_id=ctx.case_id,
                                         entity_id=args.entity_ids[0] if args.entity_ids else None, limit=args.limit)
            for a in out["items"]:
                refs = _refs(a.get("evidence_refs"), ctx.case_id)
                claims.append(claim(a.get("statement") or a.get("summary") or a["anomaly_id"], "HYPOTHESIS", refs,
                                    source={"tool": "anomalies", "id": a["anomaly_id"],
                                            "detector": a.get("detector")}))
            if not out["items"]:
                claims.append(claim(f"The Anomaly Detection Agent's latest run (version {out['version']}) reported no "
                                    "anomalies" + (" for this entity" if args.entity_ids else "") + ".", "STATUS",
                                    source={"tool": "anomalies", "id": f"version-{out['version']}"}))
        except NotFound:
            notes.append("NOT_AVAILABLE: anomaly detection has not run for this case")
        return {"claims": claims, "notes": notes}

    def behaviour_findings(self, ctx, args):
        hs = [h for h in self._chunks(ctx, {"FINDING"}) if h["capability"] == "BEHAVIOUR_ANALYSIS"
              and (not args.labels or any(lab.lower() in h["text"].lower() for lab in args.labels))]
        return {"claims": [self._chunk_claim(h, "behaviour_findings") for h in hs[:args.limit]]}

    def evidence_gaps(self, ctx, args):
        gaps = self._chunks(ctx, {"GAP"})
        recs = self._chunks(ctx, {"RECOMMENDATION"})
        tl = [h for h in self._chunks(ctx, {"FINDING"}) if str(h["meta"].get("kind", "")).startswith("TIMELINE_GAP")]
        claims, notes = [], []
        if not gaps and not recs:
            claims.append(claim("No evidence gap analysis has been run for this case.", "STATUS",
                                source={"tool": "evidence_gaps", "id": "none"}))
            notes.append("PROPOSE:run_gap_analysis")
        claims += [claim(h["text"][:600], "GAP", h["evidence_refs"], source={"tool": "evidence_gaps",
                   "id": h["source_id"], "chunk_id": h["chunk_id"]}, chunk_id=h["chunk_id"]) for h in gaps[:8]]
        claims += [self._chunk_claim(h, "evidence_gaps") for h in tl[:4] if not gaps]
        claims += [claim(h["text"][:600], "GAP", h["evidence_refs"], source={"tool": "evidence_gaps",
                   "id": h["source_id"], "chunk_id": h["chunk_id"]}, chunk_id=h["chunk_id"]) for h in recs[:5]]
        return {"claims": claims, "notes": notes,
                "data": {"gaps": len(gaps), "recommendations": [h["source_id"] for h in recs]}}

    def legal_request_status(self, ctx, args):
        items = self.ldra.list(credential=ctx.credential, case_id=ctx.case_id)
        if args.request_id:
            items = [i for i in items if i["request_id"] == args.request_id]
            if not items:
                raise NotFound("Legal request not found in this case")
        claims = [claim(f"Legal data request {i['request_number']} ({i['request_id']}, {i.get('dataset_type')}) is "
                        f"{i['status']} at version {i['current_version']}, last updated {i['updated_at']}.", "STATUS",
                        source={"tool": "legal_request_status", "id": i["request_id"]}) for i in items[:15]]
        if not items:
            claims.append(claim("No legal data requests exist for this case.", "STATUS",
                                source={"tool": "legal_request_status", "id": "none"}))
        by = {}
        for i in items:
            by[i["status"]] = by.get(i["status"], 0) + 1
        return {"claims": claims, "data": {"by_status": by},
                "notes": ["Approval in TRINETRA is an internal review record by a designated approver, not legal "
                          "authority; TRINETRA never sends a request."]}

    def report_status(self, ctx, args):
        reports = self.reporting.list(credential=ctx.credential, case_id=ctx.case_id) if self.reporting else []
        claims = []
        for r in reports[-5:]:
            v = r.get("validation") or {}
            claims.append(claim(f"Report {r['report_number']} ({r['report_id']}) is {r['status']} at version "
                                f"{r['current_version']}: {v.get('statements', 0)} statement(s), "
                                f"{v.get('citations_verified', 0)} of {v.get('citations', 0)} citation(s) verified, "
                                f"{v.get('hypotheses', 0)} hypothesis statement(s), {v.get('conflicts', 0)} conflict(s).",
                                "STATUS", source={"tool": "report_status", "id": r["report_id"]}))
        if not reports:
            claims.append(claim("No forensic report has been generated for this case.", "STATUS",
                                source={"tool": "report_status", "id": "none"}))
        checks = []
        ev = self._chunks(ctx, {"EVIDENCE"})
        unverified = [h for h in ev if h["meta"].get("integrity") != "VERIFIED"]
        checks.append(("evidence integrity verified for every item", not unverified,
                       f"{len(unverified)} item(s) without a passing check" if unverified else "all items pass"))
        conflicts = self._chunks(ctx, {"CONFLICT"})
        checks.append(("no unresolved conflicts", not conflicts, f"{len(conflicts)} conflict(s) to disclose"))
        gaps = self._chunks(ctx, {"GAP"})
        checks.append(("evidence gaps reviewed", True, f"{len(gaps)} gap(s) recorded" if gaps else
                       "no gap analysis available to this user or not yet run"))
        for name, ok, detail in checks:
            claims.append(claim(f"Readiness check - {name}: {'yes' if ok else 'no'} ({detail}).", "STATUS",
                                source={"tool": "report_status", "id": name}))
        return {"claims": claims, "data": {"reports": [{k: r[k] for k in ("report_id", "status", "current_version")}
                                                       for r in reports], "checks": checks}}

    def conflicts(self, ctx, args):
        hs = self._chunks(ctx, {"CONFLICT"})
        cf = [h for h in self._chunks(ctx, {"FINDING"}) if h["classification"] == "CONFLICT"]
        return {"claims": [self._chunk_claim(h, "conflicts") for h in (hs + cf)[:10]],
                "data": {"conflicts": len(hs), "contradicted_findings": len(cf)}}

    # ------------------------------------------------------------------ consequential (confirmed only)
    def _draft_request(self, ctx, args):
        r = self.ldra.create_request(credential=ctx.credential, case_id=ctx.case_id,
                                     recommendation_ids=args.recommendation_ids)
        return {"data": {"request_id": r["request_id"], "status": r["status"]}}

    def _report_draft(self, ctx, args):
        r = self.reporting.generate(credential=ctx.credential, case_id=ctx.case_id, template_id=args.template_id)
        return {"data": {"report_id": r["report_id"], "status": r["status"]}}

    def _gap_analysis(self, ctx, args):
        r = self.ldra.analyse(credential=ctx.credential, case_id=ctx.case_id)
        return {"data": {"version": r["version"], "summary": r.get("summary")}}


__all__ = ["ToolRunner", "ToolContext", "ToolSpec", "claim"]
