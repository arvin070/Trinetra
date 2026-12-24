"""Case-scoped Anomaly Detection service (program Module 08).

* Inputs: the case's evidence records (M02), the latest entity-resolution run (M05, required; the
  version can be pinned), the latest knowledge graph version (M06, hash-checked, optional) and the
  latest Behaviour Analysis run (M07, optional; its count deviations are reused).
* Versioned, immutable runs. Unchanged inputs return the existing version; every run reports which
  anomalies are new, persisting or no longer detected relative to the previous version. Anomaly
  ids are deterministic, so investigator reviews carry across versions.
* Each anomaly states its detector, algorithm and model version, a detector-native score and the
  threshold it crossed (never a probability of misconduct), feature explanations, alternative
  explanations and evidence references. Wording is checked against labelling terms.
* Model management: every detector configuration is registered as an immutable model record. The
  ML detectors are fitted transiently per run on this case's own subjects; fitted models are never
  persisted, exported or trained on investigator feedback.
* Investigator review: append-only decisions (ACCEPTED, REJECTED_FALSE_POSITIVE,
  NEEDS_MORE_REVIEW) by a human reviewer, a review queue, and false-positive tracking per detector.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

import numpy as np
from scipy import stats

from dfap.trinetra.access import READ
from dfap.trinetra.anomaly import units
from dfap.trinetra.anomaly.detectors import default_registry
from dfap.trinetra.anomaly.framework import (ANOMALY_VERSION, INTERPRETATION, POLICY_VERSION, REVIEW_DECISIONS,
                                             DetectionInput, guard_text, resolve_policy)
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text
from dfap.trinetra.log import get_logger

log = get_logger("anomaly")
DRIFT_SAMPLE = 1000
OPEN_REVIEW = {None, "NEEDS_MORE_REVIEW"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _aid(case_id, detector, key):
    return f"ANM-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, detector, key))).hex[:20].upper()}"


def _sample(scores):
    scores = sorted(float(s) for s in scores if s == s)
    if len(scores) <= DRIFT_SAMPLE:
        return [round(s, 4) for s in scores]
    idx = np.linspace(0, len(scores) - 1, DRIFT_SAMPLE).round().astype(int)  # deterministic quantile sample
    return [round(scores[i], 4) for i in idx]


class AnomalyService:
    def __init__(self, engine, *, events=None, policy=None, graph=None, registry=None):
        from dfap.trinetra.graph.service import GraphService
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events = events
        self.policy = resolve_policy(policy)
        self.graph = graph or GraphService(engine)
        self.registry = registry or default_registry()
        apply_migrations(self.repository)

    def _db(self):
        return self.repository.connection

    def _latest(self, table, case_id):
        return self._db().execute(f"SELECT * FROM {table} WHERE case_id=? ORDER BY version DESC LIMIT 1",
                                  (case_id,)).fetchone()

    # ------------------------------------------------------------------ run
    def run(self, *, credential: str, case_id: str, policy: dict | None = None) -> dict:
        return self.run_for(self.guard.require(credential, case_id, READ), case_id, policy=policy)

    def run_for(self, user, case_id: str, *, policy: dict | None = None, workflow_id=None, should_stop=None,
                expected_er_version: int | None = None, progress=None) -> dict:
        p = resolve_policy({**{k: v for k, v in self.policy.items()}, **(policy or {})})
        stop, report = should_stop or (lambda: None), progress or (lambda f, n: None)
        with self.repository.lock:
            er_row = self._latest("trinetra_er_runs", case_id)
            if er_row is None:
                raise NotFound("No entity resolution run exists for this case; resolve entities first")
            if sha256_text(er_row["output"]) != er_row["output_sha256"]:
                raise EvidenceIntegrityError()
            if expected_er_version is not None and er_row["version"] != expected_er_version:
                raise ValidationFailed(f"Entity resolution run v{expected_er_version} is no longer the latest "
                                       f"(v{er_row['version']}); refusing to analyse stale input")
            er = json.loads(er_row["output"])
            graph_row = self._db().execute("SELECT version FROM trinetra_graph_versions WHERE case_id=? ORDER BY "
                                           "version DESC LIMIT 1", (case_id,)).fetchone()
            beh_row = self._latest("trinetra_behaviour_runs", case_id)
            records = self.engine.case_records(case_id)
            record_digest = self.engine.case_record_digest(case_id)
            latest = self._latest("trinetra_anomaly_runs", case_id)
        graph_version = graph_row["version"] if graph_row else None
        behaviour = None
        if beh_row is not None:
            if sha256_text(beh_row["output"]) != beh_row["output_sha256"]:
                raise EvidenceIntegrityError()
            behaviour = {**json.loads(beh_row["output"]), "run_version": beh_row["version"]}
            if behaviour["input"]["er_run_version"] != er_row["version"]:
                behaviour = None  # computed from an older resolution: not reused
        input_digest = sha256_text(canonical_json({
            "er": er_row["output_sha256"], "records": record_digest, "graph": graph_version,
            "behaviour": beh_row["output_sha256"] if behaviour else None, "policy": p, "version": ANOMALY_VERSION}))
        if latest and latest["input_digest"] == input_digest:
            return {**self._render(latest), "unchanged": True}
        stop()
        built = units.build(case_id, records, er)
        graph = None
        if graph_version is not None:
            g = self.graph._load(case_id, graph_version)  # hash-checked by the graph service
            graph = {"version": graph_version, "nodes": g["nodes"], "edges": list(g["edges"].values())}
        data = DetectionInput(case_id, built["events"], built["labels"], built["accounts"], built["day_coverage"],
                              graph, behaviour, p)
        report(0.2, "inputs prepared")
        previous = json.loads(latest["output"]) if latest else None
        expected_version = latest["version"] + 1 if latest else 1
        output = self._detect(case_id, data, p, previous, stop, report, expected_version)
        output["input"] = {"er_run_version": er_row["version"], "graph_version": graph_version,
                           "behaviour_version": behaviour["run_version"] if behaviour else None,
                           "record_digest": record_digest, "input_digest": input_digest,
                           "undated_records": built["undated"]}
        body = canonical_json(output)
        with self.repository.transaction():
            latest = self._latest("trinetra_anomaly_runs", case_id)
            version = latest["version"] + 1 if latest else 1
            if version != expected_version:
                raise ValidationFailed("Another anomaly run for this case completed concurrently; run again")
            self._db().execute("INSERT INTO trinetra_anomaly_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               (case_id, version, _now(), user.user_id, ANOMALY_VERSION, er_row["version"],
                                graph_version, output["input"]["behaviour_version"], input_digest, body,
                                sha256_text(body)))
            self._db().executemany(
                "INSERT INTO trinetra_anomalies VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(case_id, version, a["anomaly_id"], a["detector"], a["level"], a["domain"], a["entity_id"],
                  a["status"], a["severity_ratio"], canonical_json(a)) for a in output["anomalies"]])
            self._db().executemany(
                "INSERT OR IGNORE INTO trinetra_anomaly_models VALUES (?,?,?,?,?,?,?)",
                [(m["model_id"], m["detector"], m["version"], m["kind"], canonical_json(m["config"]),
                  m["training_scope"], _now()) for m in output["models"]])
            self.audit.log_event("ANOMALY_RUN_CREATED", "TRINETRAAnomalyDetection", case_id, user.user_id,
                                 {"version": version, "output_sha256": sha256_text(body),
                                  "er_run_version": er_row["version"], "anomalies": len(output["anomalies"]),
                                  "models": [m["model_id"] for m in output["models"]]})
            row = self._db().execute("SELECT * FROM trinetra_anomaly_runs WHERE case_id=? AND version=?",
                                     (case_id, version)).fetchone()
        result = {**self._render(row), "unchanged": False}
        self._publish(case_id, result, workflow_id)
        return result

    def _detect(self, case_id, data, p, previous, stop, report, version) -> dict:
        anomalies, detectors, models = [], {}, []
        enabled = p["detectors"]
        for i, name in enumerate(enabled):
            stop()
            report(0.2 + 0.7 * i / len(enabled), f"detector {name}")
            det = self.registry.get(name)
            model = det.model_record(p)
            models.append(model)
            found, rep = det.detect(data)
            per_detector = []
            for d in found:
                ratio = d.score / d.threshold if d.threshold else 1.0
                per_detector.append({
                    "anomaly_id": _aid(case_id, d.detector, d.key), "detector": d.detector,
                    "detector_version": det.version, "model_id": model["model_id"], "kind": det.kind,
                    "level": d.level, "domain": d.domain, "entity_id": d.entity_id, "entity_label": d.entity_label,
                    "statement": guard_text(d.statement), "score": d.score, "score_type": d.score_type,
                    "threshold": d.threshold, "severity_ratio": round(float(ratio), 4),
                    "score_is_probability": False, "direction": d.direction, "features": d.features,
                    "evidence_refs": d.evidence_refs, "status": d.status,
                    "alternative_explanations": [guard_text(a) for a in d.alternatives],
                    "values": d.values, "interpretation": INTERPRETATION})
            per_detector.sort(key=lambda a: (-a["severity_ratio"], a["anomaly_id"]))
            anomalies.extend(per_detector)
            detectors[name] = {"status": rep.status, "kind": det.kind, "model_id": model["model_id"],
                               "units_scored": rep.units_scored, "insufficient_groups": rep.insufficient_groups,
                               "anomalies": len(per_detector), "note": rep.note, "training": rep.training,
                               "score_sample": _sample(rep.scores)}
        anomalies = [a for a in anomalies if a["evidence_refs"]]  # no anomaly without evidence
        truncated = max(0, len(anomalies) - p["max_anomalies"])
        anomalies = sorted(anomalies, key=lambda a: (-a["severity_ratio"], a["anomaly_id"]))[:p["max_anomalies"]]
        anomalies.sort(key=lambda a: a["anomaly_id"])
        prev_ids = {a["anomaly_id"]: a for a in (previous or {}).get("anomalies", [])}
        now_ids = {a["anomaly_id"] for a in anomalies}
        for a in anomalies:
            a["first_detected_version"] = prev_ids.get(a["anomaly_id"], {}).get("first_detected_version") or version
        delta = {"new": sorted(now_ids - prev_ids.keys()), "persisting": sorted(now_ids & prev_ids.keys()),
                 "no_longer_detected": sorted(prev_ids.keys() - now_ids)} if previous else None
        drift = self._drift(detectors, (previous or {}).get("detectors", {}), p)
        return {"anomaly_version": ANOMALY_VERSION, "policy_version": POLICY_VERSION, "case_id": case_id,
                "policy": p, "anomalies": anomalies, "detectors": detectors, "models": models, "drift": drift,
                "delta": {k: v[:2000] for k, v in delta.items()} if delta else None,
                "summary": {"anomalies": len(anomalies), "truncated": truncated,
                            "by_detector": dict(sorted(Counter(a["detector"] for a in anomalies).items())),
                            "by_domain": dict(sorted(Counter(a["domain"] for a in anomalies).items())),
                            "by_level": dict(sorted(Counter(a["level"] for a in anomalies).items())),
                            "subjects": len(data.events),
                            "new": len(delta["new"]) if delta else len(anomalies),
                            "no_longer_detected": len(delta["no_longer_detected"]) if delta else 0},
                "interpretation": INTERPRETATION,
                "limitations": ["Scores are relative to this case's evidence and are not probabilities of misconduct.",
                                "Hours are UTC; local time zones are not established by the evidence.",
                                "Statistical value detectors compare each subject with its own history; subjects "
                                "with fewer records than the policy minimum are not scored.",
                                "Machine-learning detectors are fitted transiently on this case's subjects; with "
                                "few subjects their scores are unstable and they abstain below the minimum.",
                                "Graph anomalies describe position in the evidence graph, not wrongdoing."]}

    @staticmethod
    def _drift(current, previous, p):
        out = {}
        for name, info in current.items():
            before = (previous.get(name) or {}).get("score_sample") or []
            now = info["score_sample"]
            if len(before) < p["drift_min_scores"] or len(now) < p["drift_min_scores"]:
                out[name] = {"status": "INSUFFICIENT_DATA", "previous": len(before), "current": len(now)}
                continue
            ks = stats.ks_2samp(before, now)
            out[name] = {"status": "DRIFT_DETECTED" if ks.pvalue < 0.01 else "STABLE",
                         "ks_statistic": round(float(ks.statistic), 4), "p_value": float(ks.pvalue),
                         "previous": len(before), "current": len(now)}
        return out

    # ------------------------------------------------------------------ review
    def review(self, *, credential, case_id, anomaly_id, decision, reason) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        if decision not in REVIEW_DECISIONS:
            raise ValidationFailed(f"decision must be one of {', '.join(REVIEW_DECISIONS)}")
        if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 2000:
            raise ValidationFailed("reason must be 5-2000 characters")
        with self.repository.transaction():
            row = self._db().execute("SELECT version, detector FROM trinetra_anomalies WHERE case_id=? AND "
                                     "anomaly_id=? ORDER BY version DESC LIMIT 1", (case_id, anomaly_id)).fetchone()
            if row is None:
                raise NotFound("Anomaly not found")
            review_id = f"ARV-{uuid.uuid4().hex[:20].upper()}"
            created = _now()
            self._db().execute("INSERT INTO trinetra_anomaly_reviews VALUES (?,?,?,?,?,?,?,?,?)",
                               (review_id, case_id, anomaly_id, row["detector"], row["version"], decision,
                                reason.strip(), user.user_id, created))
            self.audit.log_event("ANOMALY_REVIEWED", "TRINETRAAnomalyDetection", case_id, user.user_id,
                                 {"review_id": review_id, "anomaly_id": anomaly_id, "decision": decision,
                                  "anomaly_version": row["version"]})
        return {"review_id": review_id, "anomaly_id": anomaly_id, "decision": decision, "reviewer": user.user_id,
                "created_at": created, "anomaly_version": row["version"],
                "note": "Recorded for audit and false-positive tracking; reviews are never used to train models."}

    def _decisions(self, case_id) -> dict:
        with self.repository.lock:
            rows = self._db().execute("SELECT anomaly_id, decision, reviewer, created_at, review_id FROM "
                                      "trinetra_anomaly_reviews WHERE case_id=? ORDER BY created_at, review_id",
                                      (case_id,)).fetchall()
        latest = {}
        for r in rows:
            latest[r["anomaly_id"]] = {"decision": r["decision"], "reviewer": r["reviewer"],
                                       "reviewed_at": r["created_at"], "review_id": r["review_id"]}
        return latest

    def review_history(self, *, credential, case_id, anomaly_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_anomaly_reviews WHERE case_id=? AND anomaly_id=? "
                                      "ORDER BY created_at, review_id", (case_id, anomaly_id)).fetchall()
        return [dict(r) for r in rows]

    def review_queue(self, *, credential, case_id, detector=None, offset=0, limit=50, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        self._page(offset, limit)
        v = self._run_row(case_id, version)["version"]
        decisions = self._decisions(case_id)
        query, args = "SELECT anomaly FROM trinetra_anomalies WHERE case_id=? AND version=?", [case_id, v]
        if detector:
            query, args = query + " AND detector=?", args + [detector]
        with self.repository.lock:
            rows = self._db().execute(query + " ORDER BY severity_ratio DESC, anomaly_id", args).fetchall()
        items = []
        for r in rows:
            a = json.loads(r["anomaly"])
            d = decisions.get(a["anomaly_id"])
            if (d or {}).get("decision") in OPEN_REVIEW:
                items.append({**a, "review": d})
        return {"version": v, "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit]}

    def feedback_summary(self, *, credential, case_id) -> dict:
        """False-positive tracking: latest decision per anomaly, by detector."""
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT anomaly_id, detector, decision FROM trinetra_anomaly_reviews WHERE "
                                      "case_id=? ORDER BY created_at, review_id", (case_id,)).fetchall()
        latest = {}
        for r in rows:
            latest[r["anomaly_id"]] = (r["detector"], r["decision"])
        by = defaultdict(Counter)
        for det, dec in latest.values():
            by[det][dec] += 1
        out = {}
        for det, c in sorted(by.items()):
            decided = c["ACCEPTED"] + c["REJECTED_FALSE_POSITIVE"]
            out[det] = {**{k: c[k] for k in REVIEW_DECISIONS},
                        "reviewed_false_positive_rate": round(c["REJECTED_FALSE_POSITIVE"] / decided, 4)
                        if decided else None}
        return {"case_id": case_id, "by_detector": out,
                "note": "Rates cover reviewed anomalies only; unreviewed anomalies are not counted. Feedback is "
                        "not used to retrain or retune detectors automatically."}

    # ------------------------------------------------------------------ helpers / reads
    @staticmethod
    def _render(row) -> dict:
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        out = json.loads(row["output"])
        return {"version": row["version"], "created_at": row["created_at"], "created_by": row["created_by"],
                "anomaly_version": row["anomaly_version"], "er_run_version": row["er_run_version"],
                "graph_version": row["graph_version"], "behaviour_version": row["behaviour_version"],
                "output_sha256": row["output_sha256"], "summary": out["summary"],
                "detectors": {k: {x: v[x] for x in ("status", "kind", "model_id", "units_scored",
                                                     "insufficient_groups", "anomalies", "note", "training")}
                              for k, v in out["detectors"].items()},
                "drift": out["drift"], "interpretation": out["interpretation"]}

    def _publish(self, case_id, result, workflow_id):
        if self.events is None or workflow_id is not None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType.ANOMALY_DETECTED, case_id=case_id,
                                      source_agent="A10-ANOMALY-DETECTION",
                                      correlation_id=f"anomaly:{case_id}:{result['version']}",
                                      payload={"anomaly_version": result["version"],
                                               "anomalies": result["summary"]["anomalies"],
                                               "new": result["summary"]["new"]},
                                      dedup_key=f"anomaly:{result['version']}:completed"))
        except Exception:
            log.warning("anomaly event rejected")

    def _run_row(self, case_id, version=None):
        with self.repository.lock:
            if version is None:
                row = self._latest("trinetra_anomaly_runs", case_id)
            else:
                row = self._db().execute("SELECT * FROM trinetra_anomaly_runs WHERE case_id=? AND version=?",
                                         (case_id, version)).fetchone()
        if row is None:
            raise NotFound("No anomaly detection run exists for this case" if version is None else
                           "Anomaly detection version not found")
        return row

    @staticmethod
    def _page(offset, limit):
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")

    def output_internal(self, case_id, version=None) -> dict:
        row = self._run_row(case_id, version)
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "run_version": row["version"]}

    def summary(self, *, credential, case_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        return self._render(self._run_row(case_id, version))

    def versions(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_anomaly_runs WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        return [self._render(r) for r in rows]

    def anomalies(self, *, credential, case_id, detector=None, domain=None, level=None, entity_id=None, status=None,
                  review_status=None, min_severity=None, version=None, offset=0, limit=100) -> dict:
        self.guard.require(credential, case_id, READ)
        self._page(offset, limit)
        v = self._run_row(case_id, version)["version"]
        query, args = "FROM trinetra_anomalies WHERE case_id=? AND version=?", [case_id, v]
        for col, val in (("detector", detector), ("domain", domain), ("level", level), ("entity_id", entity_id),
                         ("status", status)):
            if val:
                query, args = query + f" AND {col}=?", args + [val]
        if min_severity is not None:
            query, args = query + " AND severity_ratio>=?", args + [float(min_severity)]
        with self.repository.lock:
            rows = self._db().execute(f"SELECT anomaly {query} ORDER BY severity_ratio DESC, anomaly_id",
                                      args).fetchall()
        decisions = self._decisions(case_id)
        items = [{**json.loads(r["anomaly"])} for r in rows]
        for a in items:
            a["review"] = decisions.get(a["anomaly_id"])
        if review_status:
            if review_status not in {*REVIEW_DECISIONS, "UNREVIEWED"}:
                raise ValidationFailed("review_status must be UNREVIEWED or a review decision")
            items = [a for a in items if ((a["review"] or {}).get("decision") or "UNREVIEWED") == review_status]
        return {"version": v, "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit]}

    def anomaly(self, *, credential, case_id, anomaly_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        v = self._run_row(case_id, version)["version"]
        with self.repository.lock:
            row = self._db().execute("SELECT anomaly FROM trinetra_anomalies WHERE case_id=? AND version=? AND "
                                     "anomaly_id=?", (case_id, v, anomaly_id)).fetchone()
        if row is None:
            raise NotFound("Anomaly not found in this version")
        return {"version": v, **json.loads(row["anomaly"]), "review": self._decisions(case_id).get(anomaly_id)}

    def models(self, *, credential, case_id) -> dict:
        self.guard.require(credential, case_id, READ)
        out = self.output_internal(case_id)
        with self.repository.lock:
            rows = {r["model_id"]: dict(r) for r in self._db().execute("SELECT * FROM trinetra_anomaly_models")}
        return {"version": out["run_version"],
                "models": [{**m, "registered_at": rows.get(m["model_id"], {}).get("created_at"),
                            "training": out["detectors"].get(m["detector"], {}).get("training")}
                           for m in out["models"]],
                "available_detectors": self.registry.describe(out["policy"]),
                "policy": out["policy"], "drift": out["drift"]}

    def delta(self, *, credential, case_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        out = self.output_internal(case_id, version)
        return {"version": out["run_version"], "delta": out["delta"]}
