"""Evidence gap analysis and request recommendations (program Module 10, M10.02-M10.03).

Inputs are the stored, hash-checked outputs of the investigation agents (timeline, entity resolution,
footprint fusion, anomaly detection) plus the case records themselves. The analysis is deterministic:

* **gaps**: missing or conflicting evidence, each traced to the finding(s) and records that show it;
* **questions**: unresolved investigative questions, each with the path that could answer it (investigator
  review, a corrected export from the source, or a legal request);
* **recommendations**: draft-ready suggestions for an authorized evidence request, each tied to an
  investigation objective, the supporting evidence, the minimum time window and record categories, and
  flagged REDUNDANT, UNSUPPORTED or NEEDS_SCOPE_REVIEW when they should not simply be drafted.

Nothing here contacts a provider, and no recommendation names a recipient: that is a human decision.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from dfap.trinetra.ldra.model import (
    CATEGORIES, DATASET_DOMAIN, DOMAIN_DATASET, IDENTIFIER_TARGET, OBJECTIVES, TARGET_IDENTIFIER, uid,
)

ACTIVE_REQUEST_STATES = {"DRAFT", "UNDER_REVIEW", "APPROVED", "ISSUED_MANUALLY", "RESPONSE_RECEIVED"}


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ref_of(record: dict, evidence: dict) -> dict:
    return {"case_id": record["case_id"], "evidence_id": record["evidence_id"], "record_id": record["record_id"],
            "row_sha256": record["provenance"]["row_sha256"],
            "source_name": (evidence.get(record["evidence_id"]) or {}).get("source_name")}


class RecordIndex:
    """Identifier occurrences in the case records (value -> records, with role)."""

    def __init__(self, records: list[dict], evidence: dict):
        self.records, self.evidence = {r["record_id"]: r for r in records}, evidence
        self.by_value = defaultdict(list)    # (identifier type, value) -> [(record, role)]
        for r in records:
            for ident in r.get("identifiers", []):
                self.by_value[(ident["type"], ident["value"])].append((r, ident.get("role")))

    def occurrences(self, target_type: str, value: str):
        ident = TARGET_IDENTIFIER.get(target_type, target_type)
        return self.by_value.get((ident, value), [])

    def in_window(self, target_type, value, dataset, start, end, exclude_evidence=None, exclude_records=(),
                  role=None):
        domain = DATASET_DOMAIN.get(dataset)
        out = []
        for r, r_role in self.occurrences(target_type, value):
            if (r["domain"] == domain and r["evidence_id"] != exclude_evidence and r["record_id"] not in exclude_records
                    and (role is None or r_role == role) and start <= parse(r["occurred_at"]) < end):
                out.append(r)
        return out


def _primary(dataset):
    return next(iter(CATEGORIES[dataset]))


def _recommendation(case_id, objective, dataset, target_type, value, start, end, *, question, justification,
                    refs, findings, gap_id, source_evidence=None):
    rid = uid("LRC", case_id, objective, dataset, target_type, value, iso(start), iso(end))
    return {"recommendation_id": rid, "objective": objective, "objective_text": OBJECTIVES[objective],
            "question": question, "dataset_type": dataset,
            "target": {"target_type": target_type, "target_value": value},
            "start_time": iso(start), "end_time": iso(end), "requested_categories": [_primary(dataset)],
            "justification": justification, "supporting_evidence": refs[:20], "source_findings": sorted(set(findings)),
            "gap_ids": [gap_id], "source_evidence_id": source_evidence, "recipient": None,
            "status": "DRAFTABLE", "issues": []}


def _edge_refs(index, target_type, value, evidence_id, start, end, limit=6):
    """Records of the gap's own source that show the target active before and after the gap."""
    rows = sorted((r for r, _ in index.occurrences(target_type, value)
                   if evidence_id is None or r["evidence_id"] == evidence_id), key=lambda r: r["occurred_at"])
    before = [r for r in rows if parse(r["occurred_at"]) < start][-(limit // 2):]
    after = [r for r in rows if parse(r["occurred_at"]) >= end][:limit // 2]
    return [ref_of(r, index.evidence) for r in before + after]


def _timeline(case_id, tl, index, p, gaps, questions, recs):
    if not tl:
        return
    version = tl.get("run_version")
    for g in tl.get("gaps", []):
        kind = g["kind"]
        entry = {"gap_id": uid("LGP", case_id, "TL", g["gap_id"]), "kind": f"TIMELINE_{kind}",
                 "source": {"agent": "A11-TIMELINE-RECONSTRUCTION", "timeline_version": version,
                            "finding_id": g["gap_id"]},
                 "statement": g["statement"], "evidence_id": g.get("evidence_id"), "recommendations": []}
        if kind in {"MISSING_TIMESTAMP", "TIMEZONE_UNDECLARED"}:
            path = "SOURCE_CORRECTION"
            q = (f"Can the custodian of {g.get('source_name')} provide a corrected export "
                 + ("with usable timestamps for the rejected rows?" if kind == "MISSING_TIMESTAMP"
                    else "or confirm the time zone its timestamps are recorded in?"))
            questions.append({"question_id": uid("LQN", case_id, entry["gap_id"]), "kind": entry["kind"],
                              "question": q, "why": g["statement"], "resolution_path": path,
                              "source_findings": [g["gap_id"]], "evidence_refs": [], "gap_id": entry["gap_id"]})
        for c in g.get("ldra_candidates", []):
            start, end = parse(c["start_time"]), parse(c["end_time"])
            objective = "COMPLETE_SOURCE_COVERAGE" if kind == "SOURCE_COVERAGE_GAP" else "COMPLETE_ENTITY_OBSERVATION"
            refs = _edge_refs(index, c["target_type"], c["target_value"], g.get("evidence_id"), start, end)
            rec = _recommendation(
                case_id, objective, c["dataset_type"], c["target_type"], c["target_value"], start, end,
                question=f"What activity did {c['target_type']} {c['target_value']} have between {iso(start)} and "
                         f"{iso(end)}, a period for which the case holds no records from this source?",
                justification=c["justification"], refs=refs, findings=[g["gap_id"]], gap_id=entry["gap_id"],
                source_evidence=g.get("evidence_id"))
            recs.append(rec)
            entry["recommendations"].append(rec["recommendation_id"])
        gaps.append(entry)
    for c in tl.get("conflicts", []):
        refs = c.get("evidence_refs", [])
        entry = {"gap_id": uid("LGP", case_id, "TC", c["conflict_id"]), "kind": "CONFLICTING_TIMESTAMP",
                 "source": {"agent": "A11-TIMELINE-RECONSTRUCTION", "timeline_version": version,
                            "finding_id": c["conflict_id"]},
                 "statement": c["statement"], "explained_by": c.get("explained_by"), "recommendations": []}
        gaps.append(entry)
        if c.get("explained_by"):
            continue  # one question per clock-offset finding below, not one per explained conflict
        times = [parse(a["start_utc"]) for a in c.get("alternatives", [])]
        record = next((index.records.get(r.get("record_id")) for r in refs if index.records.get(r.get("record_id"))),
                      None)
        actor = next((i for i in (record or {}).get("identifiers", []) if i.get("role") == "ACTOR"
                      and i["type"] in IDENTIFIER_TARGET), None)
        dataset = DOMAIN_DATASET.get((record or {}).get("domain"))
        q = ("Which of the recorded times is correct for this event? "
             + "; ".join(f"{a['source']}: {a['original']}" for a in c.get("alternatives", [])))
        questions.append({"question_id": uid("LQN", case_id, entry["gap_id"]), "kind": "CONFLICTING_TIMESTAMP",
                          "question": q, "why": c["statement"], "resolution_path": "LEGAL_REQUEST",
                          "source_findings": [c["conflict_id"]], "evidence_refs": refs, "gap_id": entry["gap_id"]})
        if not (times and actor and dataset):
            continue
        margin = timedelta(minutes=p["conflict_margin_minutes"])
        rec = _recommendation(
            case_id, "RESOLVE_TIMESTAMP_CONFLICT", dataset, IDENTIFIER_TARGET[actor["type"]], actor["value"],
            min(times) - margin, max(times) + margin, question=q,
            justification=f"{c['statement']} Records from the originating provider for this window would "
                          f"establish the correct time.", refs=refs, findings=[c["conflict_id"]],
            gap_id=entry["gap_id"])
        recs.append(rec)
        entry["recommendations"].append(rec["recommendation_id"])
    for f in tl.get("clock_findings", []):
        questions.append({"question_id": uid("LQN", case_id, f["finding_id"]), "kind": "SOURCE_CLOCK_OFFSET",
                          "question": f"Is the time zone of source {f['later_source']} misdeclared? Its custodian "
                                      f"can confirm the zone the timestamps were recorded in.",
                          "why": f["statement"], "resolution_path": "SOURCE_CORRECTION",
                          "source_findings": [f["finding_id"]], "evidence_refs": f.get("evidence_refs", [])[:10],
                          "gap_id": None})


def _counterparts(case_id, index, p, gaps, recs):
    """Accounts that receive funds in the evidence but whose own account records are not in the case."""
    holders = {v for (t, v), occ in index.by_value.items() if t == "ACCOUNT" and any(role == "ACTOR" for _, role in occ)}
    inflows = defaultdict(list)
    for (t, v), occ in index.by_value.items():
        if t != "ACCOUNT" or v in holders:
            continue
        for r, role in occ:
            if role == "TARGET" and r["domain"] == "FINANCIAL":
                inflows[v].append(r)
    for value, rows in sorted(inflows.items()):
        rows.sort(key=lambda r: r["occurred_at"])
        first, last = parse(rows[0]["occurred_at"]), parse(rows[-1]["occurred_at"])
        start = first.replace(hour=0, minute=0, second=0, microsecond=0)
        end = last.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1 + p["funds_follow_days"])
        refs = [ref_of(r, index.evidence) for r in rows]
        gap_id = uid("LGP", case_id, "CP", value)
        statement = (f"Account {value} receives {len(rows)} transfer(s) in the case evidence between {iso(first)} and "
                     f"{iso(last)}, but the case holds no records of that account's own transactions; the use of "
                     f"those funds is not observed.")
        rec = _recommendation(
            case_id, "TRACE_FUNDS_ONWARD", "BANK", "BANK_ACCOUNT", value, start, end,
            question=f"How were the funds received by account {value} used in the {p['funds_follow_days']} days after "
                     f"they arrived?",
            justification=statement + " The statement for the receipt period and the following "
                                      f"{p['funds_follow_days']} days is the minimum needed to observe onward movement.",
            refs=refs, findings=[], gap_id=gap_id)
        gaps.append({"gap_id": gap_id, "kind": "UNOBSERVED_COUNTERPART_ACCOUNT",
                     "source": {"agent": "A24-EVIDENCE-GAP-IDENTIFICATION", "finding_id": None},
                     "statement": statement, "evidence_refs": refs[:10], "recommendations": [rec["recommendation_id"]]})
        recs.append(rec)


def _questions(case_id, er, fusion, anomaly, p, gaps, questions):
    if er:
        labels = {e["entity_id"]: e.get("label") or e.get("canonical_value") or e["entity_id"]
                  for e in er.get("entities", [])}
        for item in er.get("review_queue", []):
            names = " and ".join(labels.get(e, e) for e in item.get("entity_ids", []))
            questions.append({"question_id": uid("LQN", case_id, item["review_id"]), "kind": "ENTITY_IDENTITY",
                              "question": f"Do {names} refer to the same person or account?",
                              "why": item.get("explanation", ""), "resolution_path": "INVESTIGATOR_REVIEW",
                              "source_findings": [item["review_id"]], "evidence_refs": [], "gap_id": None})
        for c in er.get("conflicts", []):
            questions.append({"question_id": uid("LQN", case_id, c["conflict_id"]), "kind": "ENTITY_CONFLICT",
                              "question": f"How should the conflicting entity profiles {', '.join(c['entity_ids'])} "
                                          f"be resolved?", "why": c.get("detail", ""),
                              "resolution_path": "INVESTIGATOR_REVIEW", "source_findings": [c["conflict_id"]],
                              "evidence_refs": [], "gap_id": None})
        for r in er.get("evidence_requests", []):
            gid = uid("LGP", case_id, "ER", r["action_id"])
            gaps.append({"gap_id": gid, "kind": "REVIEWER_EVIDENCE_REQUEST",
                         "source": {"agent": "A03-ENTITY-RESOLUTION", "finding_id": r["action_id"]},
                         "statement": f"A reviewer ({r.get('requested_by')}) asked for evidence: {r.get('description')}",
                         "recommendations": []})
            questions.append({"question_id": uid("LQN", case_id, r["action_id"]), "kind": "REVIEWER_EVIDENCE_REQUEST",
                              "question": r.get("description") or "Evidence requested by a reviewer",
                              "why": "Raised during entity review.", "resolution_path": "INVESTIGATOR_REVIEW",
                              "source_findings": [r["action_id"]], "evidence_refs": [], "gap_id": gid})
    if fusion:
        for c in fusion.get("correlations", []):
            if c.get("status") != "CONTRADICTED":
                continue
            gid = uid("LGP", case_id, "FU", c["correlation_id"])
            why = c.get("statement") or c.get("explanation") or "Footprint fusion found contradicting evidence."
            gaps.append({"gap_id": gid, "kind": "CONTRADICTORY_EVIDENCE",
                         "source": {"agent": "A12-DIGITAL-FOOTPRINT-FUSION", "finding_id": c["correlation_id"]},
                         "statement": why, "recommendations": []})
            questions.append({"question_id": uid("LQN", case_id, c["correlation_id"]), "kind": "CONTRADICTORY_EVIDENCE",
                              "question": "Which evidence explains the contradiction between these footprints?",
                              "why": why, "resolution_path": "INVESTIGATOR_REVIEW",
                              "source_findings": [c["correlation_id"]], "evidence_refs": c.get("evidence_refs", [])[:10],
                              "gap_id": gid})
    if anomaly:
        reviewed = anomaly.get("_reviewed", set())
        pending = [a for a in anomaly.get("anomalies", []) if a["anomaly_id"] not in reviewed]
        pending.sort(key=lambda a: (-a.get("severity_ratio", 0), a["anomaly_id"]))
        for a in pending[:p["max_anomaly_questions"]]:
            questions.append({"question_id": uid("LQN", case_id, a["anomaly_id"]), "kind": "UNREVIEWED_ANOMALY",
                              "question": "Is this anomaly explained by legitimate activity?",
                              "why": a.get("statement", ""), "resolution_path": "INVESTIGATOR_REVIEW",
                              "source_findings": [a["anomaly_id"]], "evidence_refs": a.get("evidence_refs", [])[:10],
                              "gap_id": None})


def _overlaps(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


def _merge(recs):
    """Recommendations for the same dataset and target with overlapping or adjacent windows become one."""
    out = []
    groups = defaultdict(list)
    for r in recs:
        groups[(r["dataset_type"], r["target"]["target_type"], r["target"]["target_value"])].append(r)
    for key, items in groups.items():
        items.sort(key=lambda r: (r["start_time"], r["end_time"], r["recommendation_id"]))
        current = None
        for r in items:
            if current and parse(r["start_time"]) <= parse(current["end_time"]) and \
                    r["objective"] == current["objective"]:
                current["end_time"] = max(current["end_time"], r["end_time"])
                current["supporting_evidence"] = (current["supporting_evidence"] + [
                    x for x in r["supporting_evidence"] if x not in current["supporting_evidence"]])[:20]
                current["source_findings"] = sorted(set(current["source_findings"]) | set(r["source_findings"]))
                current["gap_ids"] = sorted(set(current["gap_ids"]) | set(r["gap_ids"]))
                current["merged_from"] = sorted(set(current.get("merged_from", [current["recommendation_id"]]))
                                                | {r["recommendation_id"]})
            else:
                current = dict(r)
                out.append(current)
    return out


def _check(rec, index, existing_requests, p):
    issues, status = [], "DRAFTABLE"
    start, end = parse(rec["start_time"]), parse(rec["end_time"])
    t = rec["target"]
    if not index.occurrences(t["target_type"], t["target_value"]):
        issues.append({"code": "UNSUPPORTED_TARGET", "severity": "ERROR",
                       "message": "The target identifier does not occur in the case evidence."})
        status = "UNSUPPORTED"
    if not rec["supporting_evidence"]:
        issues.append({"code": "NO_SUPPORTING_EVIDENCE", "severity": "ERROR",
                       "message": "No case record supports this recommendation."})
        status = "UNSUPPORTED"
    if (end - start) > timedelta(days=p["max_window_days"]):
        issues.append({"code": "EXCESSIVE_WINDOW", "severity": "WARNING",
                       "message": f"The window exceeds {p['max_window_days']} days; narrow it or justify the length."})
        status = "NEEDS_SCOPE_REVIEW" if status == "DRAFTABLE" else status
    # Already held: records of this dataset for the target in the window, other than the ones cited as support
    # and, for an account, only the account's own records (as the actor), not transfers into it.
    held = index.in_window(t["target_type"], t["target_value"], rec["dataset_type"], start, end,
                           exclude_evidence=rec.get("source_evidence_id"),
                           exclude_records={x["record_id"] for x in rec["supporting_evidence"]},
                           role="ACTOR" if rec["dataset_type"] == "BANK" else None)
    rec["coverage_in_case"] = {"records_in_window": len(held),
                               "sources": sorted({index.evidence.get(r["evidence_id"], {}).get("source_name") or
                                                  r["evidence_id"] for r in held})}
    if held:
        issues.append({"code": "PARTIALLY_COVERED_IN_CASE", "severity": "WARNING",
                       "message": f"{len(held)} record(s) of this dataset for the target in this window are already in "
                                  f"the case from other source(s); check whether the request is still necessary."})
    for req in existing_requests:
        if req["status"] not in ACTIVE_REQUEST_STATES and not (req["status"] == "CLOSED" and req.get("approved")):
            continue
        for tg in req["targets"]:
            if (req["dataset_type"] == rec["dataset_type"] and tg["target_value"] == t["target_value"]
                    and tg["target_type"] == t["target_type"]
                    and _overlaps(start, end, parse(tg["start_time"]), parse(tg["end_time"]))):
                issues.append({"code": "REDUNDANT_WITH_EXISTING_REQUEST", "severity": "ERROR",
                               "message": f"Request {req['request_number']} ({req['status']}) already covers this "
                                          f"target and period.", "request_id": req["request_id"]})
                status = "REDUNDANT"
    rec["issues"], rec["status"] = issues, status
    return rec


def analyse(case_id: str, *, records, evidence, timeline=None, er=None, fusion=None, anomaly=None,
            existing_requests=(), parameters) -> dict:
    p = parameters
    index = RecordIndex(records, evidence)
    gaps, questions, recs = [], [], []
    _timeline(case_id, timeline, index, p, gaps, questions, recs)
    _counterparts(case_id, index, p, gaps, recs)
    _questions(case_id, er, fusion, anomaly, p, gaps, questions)
    recs = [_check(r, index, existing_requests, p) for r in _merge(recs)]
    recs.sort(key=lambda r: (r["status"] != "DRAFTABLE", r["objective"], r["start_time"], r["recommendation_id"]))
    recs = recs[:p["max_recommendations"]]
    linked = defaultdict(list)
    for r in recs:
        for g in r["gap_ids"]:
            linked[g].append(r["recommendation_id"])
    for g in gaps:
        g["recommendations"] = sorted(set(linked.get(g["gap_id"], [])))
    for q in questions:
        q["linked_recommendations"] = sorted(set(linked.get(q.get("gap_id"), []))) if q.get("gap_id") else []
    seen, unique_q = set(), []
    for q in questions:
        if q["question_id"] not in seen:
            seen.add(q["question_id"])
            unique_q.append(q)
    counts = defaultdict(int)
    for r in recs:
        counts[r["status"]] += 1
    return {"gaps": gaps, "questions": unique_q[:p["max_questions"]], "recommendations": recs,
            "summary": {"gaps": len(gaps), "questions": len(unique_q[:p["max_questions"]]),
                        "recommendations": len(recs), "by_status": dict(sorted(counts.items())),
                        "gap_kinds": dict(sorted(_count(g["kind"] for g in gaps).items()))}}


def _count(values):
    out = defaultdict(int)
    for v in values:
        out[v] += 1
    return out
