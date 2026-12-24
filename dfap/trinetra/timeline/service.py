"""Case-scoped Timeline Reconstruction service (program Module 09).

* Inputs: the case's accepted evidence records including M02 duplicates, M02 quarantine rows (for
  untimed rows), each source's ingestion options (declared time zone) and the latest entity-
  resolution run (M05, optional; the version can be pinned).
* Versioned, immutable timelines with a parent version and a delta (events added and removed, groups
  recalculated or reused). Unchanged inputs return the existing version.
* Every event keeps its original timestamp text, explicit offset, declared zone, precision, flags and
  an evidence reference with the record's row SHA-256. Records are read, never modified.
* Reads filter by entity, event type, domain, certainty, flag and time range; exports are structured
  JSON (with a SHA-256 of the payload) or CSV, and every export is written to the audit journal.
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.log import get_logger
from dfap.trinetra.timeline import build as B
from dfap.trinetra.timeline import gaps as G
from dfap.trinetra.timeline.model import DEFAULTS, GROUP_MODES, INTERPRETATION, TIMELINE_VERSION, untimed_event

log = get_logger("timeline")
CERTAINTIES = {"EXACT", "APPROXIMATE"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def resolve_parameters(overrides):
    overrides = dict(overrides or {})
    unknown = set(overrides) - set(DEFAULTS)
    if unknown:
        raise ValidationFailed(f"Unknown timeline parameters: {', '.join(sorted(unknown))}")
    p = {**DEFAULTS, **overrides}
    if p["group_by"] not in GROUP_MODES:
        raise ValidationFailed(f"group_by must be one of {', '.join(sorted(GROUP_MODES))}")
    for k, v in p.items():
        if k != "group_by" and (not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0):
            raise ValidationFailed(f"{k} must be a positive number")
    return p


class TimelineService:
    def __init__(self, engine, *, events=None, parameters=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events = events
        self.parameters = resolve_parameters(parameters)
        apply_migrations(self.repository)

    def _db(self):
        return self.repository.connection

    def _latest(self, table, case_id):
        return self._db().execute(f"SELECT * FROM {table} WHERE case_id=? ORDER BY version DESC LIMIT 1",
                                  (case_id,)).fetchone()

    # ------------------------------------------------------------------ run
    def run(self, *, credential: str, case_id: str, parameters: dict | None = None) -> dict:
        return self.run_for(self.guard.require(credential, case_id, READ), case_id, parameters=parameters)

    def run_for(self, user, case_id: str, *, parameters=None, workflow_id=None, should_stop=None,
                expected_er_version=None, progress=None) -> dict:
        p = resolve_parameters({**self.parameters, **(parameters or {})})
        stop, report = should_stop or (lambda: None), progress or (lambda f, n: None)
        with self.repository.lock:
            er_row = self._latest("trinetra_er_runs", case_id)
            if expected_er_version is not None and (er_row is None or er_row["version"] != expected_er_version):
                raise ValidationFailed(f"Entity resolution run v{expected_er_version} is no longer the latest; "
                                       "refusing to reconstruct from stale input")
            if er_row is not None and sha256_text(er_row["output"]) != er_row["output_sha256"]:
                raise EvidenceIntegrityError()
            records = self.engine.case_records(case_id, include_duplicates=True)
            sources = {r["evidence_id"]: {"name": r["source_name"], "options": json.loads(r["options"])}
                       for r in self._db().execute("SELECT evidence_id, source_name, options FROM trinetra_evidence "
                                                   "WHERE case_id=? AND status='PROCESSED'", (case_id,))}
            quarantine = [dict(r) for r in self._db().execute(
                "SELECT q.quarantine_id, q.evidence_id, q.pointer, q.reason_code, q.detail, e.detected_domain AS domain "
                "FROM trinetra_quarantine q JOIN trinetra_evidence e USING(evidence_id) WHERE q.case_id=? AND "
                "q.scope='RECORD' ORDER BY q.evidence_id, q.pointer", (case_id,))]
            latest = self._latest("trinetra_timeline_runs", case_id)
        input_digest, record_digest, zones, names = self._digest(p, er_row, records, sources, quarantine)
        if latest and latest["input_digest"] == input_digest:
            return {**self._render(latest), "unchanged": True}
        stop()
        output, events, conflicts, gap_findings = self._build(case_id, p, er_row, records, zones, names, quarantine,
                                                              latest, record_digest, input_digest, stop, report)
        body = canonical_json(output)
        with self.repository.transaction():
            latest = self._latest("trinetra_timeline_runs", case_id)
            version = latest["version"] + 1 if latest else 1
            self._db().execute("INSERT INTO trinetra_timeline_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (case_id, version, latest["version"] if latest else None, _now(), user.user_id,
                                TIMELINE_VERSION, er_row["version"] if er_row else None, input_digest, body,
                                sha256_text(body)))
            self._db().executemany(
                "INSERT INTO trinetra_timeline_events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(case_id, version, e["event_id"], e["time"]["start_utc"], e["time"]["earliest_utc"],
                  e["time"]["latest_utc"], e["domain"], e["event_type"], e["time"]["certainty"],
                  e["entities"]["actor"], canonical_json(e)) for e in events])
            links = {(case_id, version, e["entities"]["actor"], e["event_id"], "ACTOR") for e in events
                     if e["entities"]["actor"]}
            links |= {(case_id, version, c, e["event_id"], "COUNTERPART") for e in events
                      for c in e["entities"]["counterparts"]}
            self._db().executemany("INSERT INTO trinetra_timeline_event_entities VALUES (?,?,?,?,?)", sorted(links))
            self.audit.log_event("TIMELINE_VERSION_CREATED", "TRINETRATimeline", case_id, user.user_id,
                                 {"version": version, "parent_version": latest["version"] if latest else None,
                                  "output_sha256": sha256_text(body), "events": len(events),
                                  "conflicts": len(conflicts), "gaps": len(gap_findings)})
            row = self._db().execute("SELECT * FROM trinetra_timeline_runs WHERE case_id=? AND version=?",
                                     (case_id, version)).fetchone()
        result = {**self._render(row), "unchanged": False}
        self._publish(case_id, result, workflow_id)
        return result


    @staticmethod
    def _digest(p, er_row, records, sources, quarantine):
        """Input digest of a reconstruction (also used to re-verify a stored run, Module 11)."""
        zones = {ev: s["options"].get("source_timezone") for ev, s in sources.items()}
        names = {ev: s["name"] for ev, s in sources.items()}
        record_digest = sha256_text("\n".join(f"{r['record_id']}:{r['provenance']['row_sha256']}" for r in
                                              sorted(records, key=lambda r: r["record_id"])))
        input_digest = sha256_text(canonical_json({
            "records": record_digest, "quarantine": sorted(q["quarantine_id"] for q in quarantine),
            "zones": zones, "er": er_row["output_sha256"] if er_row else None, "parameters": p,
            "version": TIMELINE_VERSION}))
        return input_digest, record_digest, zones, names

    def _build(self, case_id, p, er_row, records, zones, names, quarantine, latest, record_digest, input_digest,
               stop, report):
        """Deterministic reconstruction from the given inputs (no writes)."""
        er = json.loads(er_row["output"]) if er_row else None
        events = B.extract(case_id, records, er, zones, names)
        report(0.3, "events extracted")
        by_id = {e["event_id"]: e for e in events}
        duplicates, conflicts = B.duplicates_and_conflicts(case_id, events, p)
        clocks, alternatives = B.clock_findings(case_id, duplicates, conflicts, by_id, p)
        for item in duplicates:
            for eid in item["events"]:
                if eid in by_id:
                    by_id[eid].setdefault("duplicate_groups", []).append(item["group_id"])
        for c in conflicts:
            for eid in c["events"]:
                by_id[eid].setdefault("conflicts", []).append(c["conflict_id"])
        stop()
        unordered = B.partial_order(events)
        report(0.6, "chronology built")
        previous = json.loads(latest["output"]) if latest else None
        prev_groups = previous["groups"] if previous and previous["parameters"]["group_by"] == p["group_by"] else None
        groups, relations, reused = B.groups_and_relations(case_id, events, p, prev_groups)
        gap_findings = G.detect(case_id, events, quarantine, names, p)
        untimed = [untimed_event(case_id, q) for q in quarantine
                   if q["reason_code"] in G.TIMESTAMP_REASONS or "timestamp" in q["detail"]]
        prev_ids = set(previous["event_ids"]) if previous else set()
        now_ids = [e["event_id"] for e in events]
        delta = {"events_added": len(set(now_ids) - prev_ids), "events_removed": len(prev_ids - set(now_ids)),
                 "groups_recalculated": len(groups) - reused, "groups_reused": reused} if previous else None
        certainty = Counter(e["time"]["certainty"] for e in events)
        flags = Counter(f for e in events for f in e["time"]["flags"])
        output = {
            "timeline_version": TIMELINE_VERSION, "case_id": case_id, "parameters": p, "event_ids": now_ids,
            "duplicates": duplicates, "conflicts": conflicts, "clock_findings": clocks,
            "alternative_timelines": alternatives, "unordered_groups": unordered, "groups": groups,
            "relations": relations, "gaps": gap_findings, "untimed_events": untimed, "delta": delta,
            "summary": {"events": len(events), "by_domain": dict(sorted(Counter(e["domain"] for e in events).items())),
                        "certainty": dict(sorted(certainty.items())), "flags": dict(sorted(flags.items())),
                        "untimed_rows": len(untimed), "duplicates": len(duplicates), "conflicts": len(conflicts),
                        "conflicts_explained_by_clock_offset": sum(1 for c in conflicts if c["explained_by"]),
                        "clock_findings": len(clocks), "alternative_timelines": len(alternatives),
                        "unordered_groups": len(unordered), "groups": len(groups), "relations": len(relations),
                        "gaps": dict(sorted(Counter(g["kind"] for g in gap_findings).items())),
                        "first_utc": events[0]["time"]["start_utc"] if events else None,
                        "last_utc": events[-1]["time"]["start_utc"] if events else None},
            "input": {"er_run_version": er_row["version"] if er_row else None, "record_digest": record_digest,
                      "input_digest": input_digest, "declared_zones": zones},
            "interpretation": INTERPRETATION,
            "limitations": ["Normalized times are UTC; the original text, offset and declared zone are kept per event.",
                            "Events from sources without a declared time zone are APPROXIMATE (up to 26 h).",
                            "Duplicate and conflict pairing uses exact content signatures; records whose content "
                            "differs between sources are not paired.",
                            "Gaps describe missing evidence; no event is inferred to fill them."]
            + ([] if er_row else ["No entity resolution run: events are not associated with resolved entities."])}
        return output, events, conflicts, gap_findings

    def reproduce(self, case_id, version) -> dict:
        """Re-execute a stored run from the inputs as they stood when it was created (Module 11 lineage).

        Inputs are reconstructable because records, quarantine rows and ER runs are append-only: the run's
        inputs are the records of evidence normalized before the run, the quarantine rows created before it,
        its pinned ER run and its recorded parameters, with its parent version as the previous run.
        """
        with self.repository.lock:
            run = self._db().execute("SELECT * FROM trinetra_timeline_runs WHERE case_id=? AND version=?",
                                     (case_id, version)).fetchone()
            if run is None:
                raise NotFound("Timeline version not found")
            cutoff = run["created_at"]
            out = json.loads(run["output"])
            er_row = (self._db().execute("SELECT * FROM trinetra_er_runs WHERE case_id=? AND version=?",
                                         (case_id, run["er_run_version"])).fetchone()
                      if run["er_run_version"] is not None else None)
            evidence = [r["evidence_id"] for r in self._db().execute(
                "SELECT DISTINCT evidence_id FROM trinetra_processing_history WHERE case_id=? AND action='NORMALIZED' "
                "AND at<=?", (case_id, cutoff))]
            marks = ",".join("?" * len(evidence))
            records = [json.loads(r["record"]) for r in self._db().execute(
                f"SELECT record FROM trinetra_records WHERE case_id=? AND evidence_id IN ({marks}) "
                "ORDER BY occurred_at, record_id", (case_id, *evidence))] if evidence else []
            sources = {r["evidence_id"]: {"name": r["source_name"], "options": json.loads(r["options"])}
                       for r in self._db().execute(f"SELECT evidence_id, source_name, options FROM trinetra_evidence "
                                                   f"WHERE case_id=? AND evidence_id IN ({marks})", (case_id, *evidence))
                       } if evidence else {}
            quarantine = [dict(r) for r in self._db().execute(
                "SELECT q.quarantine_id, q.evidence_id, q.pointer, q.reason_code, q.detail, e.detected_domain AS domain "
                "FROM trinetra_quarantine q JOIN trinetra_evidence e USING(evidence_id) WHERE q.case_id=? AND "
                "q.scope='RECORD' AND q.created_at<=? ORDER BY q.evidence_id, q.pointer", (case_id, cutoff))]
            parent = (self._db().execute("SELECT * FROM trinetra_timeline_runs WHERE case_id=? AND version=?",
                                         (case_id, run["parent_version"])).fetchone()
                      if run["parent_version"] is not None else None)
        p = out["parameters"]
        input_digest, record_digest, zones, names = self._digest(p, er_row, records, sources, quarantine)
        result = {"kind": "TIMELINE_RUN", "version": version, "algorithm_version": run["timeline_version"],
                  "recorded_input_digest": run["input_digest"], "reconstructed_input_digest": input_digest,
                  "inputs_match": input_digest == run["input_digest"], "recorded_output_sha256": run["output_sha256"],
                  "stored_output_intact": sha256_text(run["output"]) == run["output_sha256"]}
        if not result["inputs_match"]:
            return {**result, "status": "INPUTS_NOT_RECONSTRUCTED", "reexecuted_output_sha256": None,
                    "reproduced": False}
        output, *_ = self._build(case_id, p, er_row, records, zones, names, quarantine, parent, record_digest,
                                 input_digest, lambda: None, lambda f, n: None)
        sha = sha256_text(canonical_json(output))
        return {**result, "reexecuted_output_sha256": sha, "reproduced": sha == run["output_sha256"],
                "status": "REPRODUCED" if sha == run["output_sha256"] else "OUTPUT_DIFFERS"}

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _render(row) -> dict:
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        out = json.loads(row["output"])
        return {"version": row["version"], "parent_version": row["parent_version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "timeline_version": row["timeline_version"],
                "er_run_version": row["er_run_version"], "output_sha256": row["output_sha256"],
                "summary": out["summary"], "delta": out["delta"], "interpretation": out["interpretation"]}

    def _publish(self, case_id, result, workflow_id):
        if self.events is None or workflow_id is not None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType.TIMELINE_UPDATED, case_id=case_id,
                                      source_agent="A11-TIMELINE-RECONSTRUCTION",
                                      correlation_id=f"timeline:{case_id}:{result['version']}",
                                      payload={"timeline_version": result["version"],
                                               "events": result["summary"]["events"],
                                               "conflicts": result["summary"]["conflicts"],
                                               "gaps": sum(result["summary"]["gaps"].values())},
                                      dedup_key=f"timeline:{result['version']}:updated"))
        except Exception:
            log.warning("timeline event rejected")

    def _run_row(self, case_id, version=None):
        with self.repository.lock:
            if version is None:
                row = self._latest("trinetra_timeline_runs", case_id)
            else:
                row = self._db().execute("SELECT * FROM trinetra_timeline_runs WHERE case_id=? AND version=?",
                                         (case_id, version)).fetchone()
        if row is None:
            raise NotFound("No timeline exists for this case" if version is None else "Timeline version not found")
        return row

    def output_internal(self, case_id, version=None) -> dict:
        row = self._run_row(case_id, version)
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "run_version": row["version"]}

    @staticmethod
    def _page(offset, limit):
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValidationFailed("offset must be >= 0 and limit 1..1000")

    # ------------------------------------------------------------------ reads
    def summary(self, *, credential, case_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        return self._render(self._run_row(case_id, version))

    def versions(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_timeline_runs WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        return [self._render(r) for r in rows]

    def _event_query(self, case_id, v, entity_id, event_type, domain, certainty, start, end):
        query = "SELECT t.event FROM trinetra_timeline_events t"
        args = []
        if entity_id:
            query += (" JOIN (SELECT DISTINCT event_id FROM trinetra_timeline_event_entities WHERE case_id=? AND "
                      "version=? AND entity_id=?) x USING(event_id)")
            args += [case_id, v, entity_id]
        query += " WHERE t.case_id=? AND t.version=?"
        args += [case_id, v]
        for col, val in (("event_type", event_type), ("domain", domain), ("certainty", certainty)):
            if val:
                query, args = query + f" AND t.{col}=?", args + [val]
        if certainty and certainty not in CERTAINTIES:
            raise ValidationFailed("certainty must be EXACT or APPROXIMATE (UNKNOWN rows are listed under /untimed)")
        for bound, op, col in ((start, ">=", "latest_utc"), (end, "<=", "earliest_utc")):
            if bound:
                try:
                    datetime.fromisoformat(bound.replace("Z", "+00:00"))
                except ValueError:
                    raise ValidationFailed("start and end must be ISO-8601 timestamps") from None
                query, args = query + f" AND t.{col}{op}?", args + [bound]
        return query + " ORDER BY t.start_utc, t.event_id", args

    def timeline(self, *, credential, case_id, entity_id=None, event_type=None, domain=None, certainty=None,
                 flag=None, start=None, end=None, version=None, offset=0, limit=200) -> dict:
        self.guard.require(credential, case_id, READ)
        self._page(offset, limit)
        v = self._run_row(case_id, version)["version"]
        query, args = self._event_query(case_id, v, entity_id, event_type, domain, certainty, start, end)
        with self.repository.lock:
            rows = self._db().execute(query, args).fetchall()
        items = [json.loads(r["event"]) for r in rows]
        if flag:
            items = [e for e in items if flag in e["time"]["flags"]]
        return {"version": v, "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit],
                "note": "Events overlapping the requested range under their time uncertainty are included."}

    def event(self, *, credential, case_id, event_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        out = self.output_internal(case_id, version)
        with self.repository.lock:
            row = self._db().execute("SELECT event FROM trinetra_timeline_events WHERE case_id=? AND version=? AND "
                                     "event_id=?", (case_id, out["run_version"], event_id)).fetchone()
        if row is None:
            raise NotFound("Event not found in this timeline version")
        e = json.loads(row["event"])
        with self.repository.lock:
            rec = self._db().execute("SELECT record, row_sha256 FROM trinetra_records WHERE case_id=? AND record_id=?",
                                     (case_id, e["evidence_ref"]["record_id"])).fetchone()
        record = json.loads(rec["record"]) if rec else None
        if record and record["provenance"]["row_sha256"] != e["evidence_ref"]["row_sha256"]:
            raise EvidenceIntegrityError()
        related = {"duplicates": [d for d in out["duplicates"] if event_id in d["events"]],
                   "conflicts": [c for c in out["conflicts"] if event_id in c["events"]],
                   "relations": [r for r in out["relations"] if event_id in (r["first"], r["then"])][:50],
                   "groups": [g["group_id"] for g in out["groups"] if event_id in g["events"]]}
        return {"version": out["run_version"], **e, "related": related,
                "evidence": {"record_id": record["record_id"], "domain": record["domain"],
                             "timestamp": record["timestamp"], "raw_fields": record["raw_fields"],
                             "provenance": record["provenance"], "quality": record["quality"],
                             "interpretation": record["interpretation"]} if record else None}

    def section(self, *, credential, case_id, name, version=None, offset=0, limit=200) -> dict:
        self.guard.require(credential, case_id, READ)
        self._page(offset, limit)
        keys = {"conflicts": "conflicts", "duplicates": "duplicates", "clock-findings": "clock_findings",
                "alternatives": "alternative_timelines", "unordered": "unordered_groups", "groups": "groups",
                "relations": "relations", "gaps": "gaps", "untimed": "untimed_events"}
        if name not in keys:
            raise NotFound("Unknown timeline section")
        out = self.output_internal(case_id, version)
        items = out[keys[name]]
        return {"version": out["run_version"], "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit], "interpretation": out["interpretation"]}

    def ldra_gaps(self, case_id, version=None) -> list[dict]:
        """Internal: gap findings with LDRA-shaped candidates, for Module 10."""
        return [g for g in self.output_internal(case_id, version)["gaps"] if g.get("ldra_candidates")]

    def export(self, *, credential, case_id, fmt="json", version=None, entity_id=None) -> dict:
        user = self.guard.require(credential, case_id, READ)
        if fmt not in {"json", "csv"}:
            raise ValidationFailed("format must be json or csv")
        out = self.output_internal(case_id, version)
        v = out["run_version"]
        query, args = self._event_query(case_id, v, entity_id, None, None, None, None, None)
        with self.repository.lock:
            events = [json.loads(r["event"]) for r in self._db().execute(query, args).fetchall()]
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(["event_id", "start_utc", "earliest_utc", "latest_utc", "certainty", "precision", "flags",
                        "original_timestamp", "original_offset", "declared_source_timezone", "domain", "event_type",
                        "actor", "counterparts", "evidence_id", "record_id", "row_sha256", "source_name"])
            for e in events:
                t, r = e["time"], e["evidence_ref"]
                w.writerow([e["event_id"], t["start_utc"], t["earliest_utc"], t["latest_utc"], t["certainty"],
                            t["precision"], ";".join(t["flags"]), t["original"], t["original_offset"] or "",
                            t["declared_source_timezone"] or "", e["domain"], e["event_type"],
                            e["entities"]["actor"] or "", ";".join(e["entities"]["counterparts"]), r["evidence_id"],
                            r["record_id"], r["row_sha256"], r["source_name"] or ""])
            content, media = buf.getvalue(), "text/csv"
        else:
            content = canonical_json({"case_id": case_id, "timeline_version": v, "schema": TIMELINE_VERSION,
                                      "events": events, "conflicts": out["conflicts"], "duplicates": out["duplicates"],
                                      "clock_findings": out["clock_findings"],
                                      "alternative_timelines": out["alternative_timelines"], "gaps": out["gaps"],
                                      "untimed_events": out["untimed_events"], "interpretation": out["interpretation"],
                                      "entity_filter": entity_id})
            media = "application/json"
        digest = sha256_text(content)
        self.audit.log_event("TIMELINE_EXPORTED", "TRINETRATimeline", case_id, user.user_id,
                             {"version": v, "format": fmt, "events": len(events), "sha256": digest,
                              "entity_filter": entity_id})
        return {"version": v, "format": fmt, "media_type": media, "events": len(events), "sha256": digest,
                "content": content}
