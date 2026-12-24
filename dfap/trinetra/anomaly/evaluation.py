"""Labeled synthetic evaluation of the Anomaly Detection Agent (Module 08).

``prepare`` runs the real pipeline once (M02 ingestion, M03 fusion, M05 resolution, M06 graph, M07
behaviour) on a generated case. ``evaluate`` then scores every detector against the injected ground
truth for a given policy, so thresholds can be swept without re-ingesting.

Units and truth per detector family:
* value detectors (ROBUST_MAD, IQR, ZSCORE): (record, feature) units; positives are the injected
  EXTREME_AMOUNT amounts, LONG_CALL durations and LARGE_UPLOAD bytes sent
* RARE_HOUR: records; positives are the RARE_HOUR records
* TRANSACTION_BURST, PASS_THROUGH: subjects/accounts; a detection is correct if it cites records of
  that injected pattern
* DAILY_FREQUENCY, BEHAVIOUR_DEVIATION: subject-days or subject-weeks; correct if the detection cites
  injected SPIKE or BURST records (both are real injected excess activity)
* ISOLATION_FOREST, LOCAL_OUTLIER_FACTOR: subjects; positives HUB and NOVEL
* GRAPH_STRUCTURE: parties; positives HUB. RELATIONSHIP_NOVELTY: parties; positives NOVEL
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from dfap.trinetra.anomaly.detectors import default_registry
from dfap.trinetra.anomaly.framework import DetectionInput, resolve_policy
from dfap.trinetra.anomaly.synthetic import generate

VALUE_TRUTH = {"EXTREME_AMOUNT": "amount:", "LONG_CALL": "call_duration_seconds", "LARGE_UPLOAD": "bytes_sent"}
SCENARIOS = {
    "clean": {},
    "heavy_tailed_amounts": {"heavy_tail": True},
    "currency_mix": {"currency_mix": True},
    "missing_data": {"ipdr_gap_weeks": (5, 6), "missing_amount_share": 0.1},
    "repeated_outliers": {"extreme_repeats": 3},
}
SWEEPS = {
    "ROBUST_MAD": ("mad_threshold", [3.0, 3.5, 4.0, 4.5, 5.0, 6.0]),
    "IQR": ("iqr_k", [1.5, 2.0, 2.5, 3.0, 4.0]),
    "ZSCORE": ("zscore_threshold", [2.5, 3.0, 3.5, 4.0]),
    "RARE_HOUR": ("rare_hour_max_share", [0.005, 0.01, 0.02]),
    "TRANSACTION_BURST": ("alpha", [0.05, 0.01, 0.001]),
    "DAILY_FREQUENCY": ("daily_alpha", [0.05, 0.01, 0.001, 0.0001]),
    "ISOLATION_FOREST": ("ml_z_threshold", [2.0, 2.5, 3.0, 3.5]),
    "LOCAL_OUTLIER_FACTOR": ("ml_z_threshold", [2.0, 2.5, 3.0, 3.5]),
    "GRAPH_STRUCTURE": ("graph_z_threshold", [2.5, 3.0, 3.5, 4.0]),
    "RELATIONSHIP_NOVELTY": ("graph_z_threshold", [2.5, 3.0, 3.5, 4.0]),
}


def prepare(seed=1, **scenario) -> dict:
    from dfap.trinetra.anomaly import units
    from dfap.trinetra.behaviour.service import BehaviourService
    from dfap.trinetra.fusion.service import FusionService
    from dfap.trinetra.graph.service import GraphService
    from dfap.trinetra.resolution.service import EntityResolutionService
    from tests.trinetra_fixtures import CASE, TOKEN, Harness

    files, meta = generate(seed=seed, **scenario)
    with tempfile.TemporaryDirectory() as tmp:
        h = Harness(Path(tmp))
        try:
            start = time.perf_counter()
            for name, raw in files.items():
                h.ingest(name, raw)
            fusion = FusionService(h.engine)
            fusion.run(credential=TOKEN, case_id=CASE)
            EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion).resolve(
                credential=TOKEN, case_id=CASE)
            graph = GraphService(h.engine)
            gv = graph.build(credential=TOKEN, case_id=CASE)["version"]
            behaviour = BehaviourService(h.engine)
            behaviour.run(credential=TOKEN, case_id=CASE)
            records = h.engine.case_records(CASE)
            er = json.loads(h.repo.connection.execute(
                "SELECT output FROM trinetra_er_runs ORDER BY version DESC LIMIT 1").fetchone()[0])
            built = units.build(CASE, records, er)
            g = graph._load(CASE, gv)
            return {"case_id": CASE, "built": built, "graph": {"version": gv, "nodes": g["nodes"],
                                                               "edges": list(g["edges"].values())},
                    "behaviour": behaviour.output_internal(CASE), "meta": meta,
                    "record_label": {r["record_id"]: r["raw_fields"].get("synthetic_label", "") for r in records},
                    "records": len(records), "prepare_seconds": round(time.perf_counter() - start, 2)}
        finally:
            h.close()


def _metrics(tp, fp, fn, negatives):
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "negatives": negatives,
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None, "f1": round(f1, 4),
            "false_positive_rate": round(fp / negatives, 6) if negatives else None}


def evaluate(prep: dict, policy: dict | None = None, detectors=None) -> dict:
    p = resolve_policy(policy)
    b = prep["built"]
    data = DetectionInput(prep["case_id"], b["events"], b["labels"], b["accounts"], b["day_coverage"], prep["graph"],
                          prep["behaviour"], p)
    reg = default_registry()
    label = prep["record_label"]
    truth = {name.lower(): set(labs) for name, labs in prep["meta"]["subjects"].items()}
    subj_label = {eid: (lab or "").lower() for eid, (lab, _) in b["labels"].items()}
    out = {}
    for name in detectors or reg.names():
        start = time.perf_counter()
        found, rep = reg.get(name).detect(data)
        seconds = round(time.perf_counter() - start, 4)
        if name in {"ROBUST_MAD", "IQR", "ZSCORE"}:
            positives = {(rid, feat) for sid, evs in b["events"].items() for e in evs
                         for rid in [e["record_id"]] for feat in e["values"]
                         if label.get(rid) in VALUE_TRUTH and feat.startswith(VALUE_TRUTH[label[rid]])}
            flagged = {(d.evidence_refs[0]["record_id"], d.values["feature"]) for d in found}
            tp = len(flagged & positives)
            m = _metrics(tp, len(flagged) - tp, len(positives) - tp, rep.units_scored - len(positives))
        elif name == "RARE_HOUR":
            positives = {rid for rid, lab in label.items() if lab == "RARE_HOUR"}
            flagged = {d.evidence_refs[0]["record_id"] for d in found}
            tp = len(flagged & positives)
            m = _metrics(tp, len(flagged) - tp, len(positives) - tp, rep.units_scored - len(positives))
        elif name in {"TRANSACTION_BURST", "PASS_THROUGH"}:
            want = "BURST" if name == "TRANSACTION_BURST" else "PASS_THROUGH"
            hits = [any(label.get(r["record_id"]) == want for r in d.evidence_refs) for d in found]
            positives = sum(1 for labs in truth.values() if want in labs)
            tp = len({d.entity_id for d, hit in zip(found, hits) if hit})
            units = len(b["events"]) if name == "TRANSACTION_BURST" else len(b["accounts"])
            m = _metrics(tp, hits.count(False), positives - tp, units - positives)
        elif name in {"DAILY_FREQUENCY", "BEHAVIOUR_DEVIATION"}:
            hits = [any(label.get(r["record_id"]) in {"SPIKE", "BURST"} for r in d.evidence_refs) for d in found]
            positives = sum(1 for labs in truth.values() for x in labs if x in {"SPIKE", "BURST"})
            tp = len({(d.entity_id, d.values.get("day") or d.values.get("interval"))
                      for d, hit in zip(found, hits) if hit})
            m = _metrics(min(tp, positives), hits.count(False), max(0, positives - tp), rep.units_scored)
            m["fp_with_other_injected_anomaly"] = sum(
                1 for d, hit in zip(found, hits) if not hit and truth.get(subj_label.get(d.entity_id), set()))
        else:
            want = {"GRAPH_STRUCTURE": {"HUB"}, "RELATIONSHIP_NOVELTY": {"NOVEL"}}.get(name, {"HUB", "NOVEL"})
            flagged = {d.entity_id for d in found}
            pos = {eid for eid, lab in subj_label.items() if truth.get(lab, set()) & want}
            tp = len(flagged & pos)
            other = len({e for e in flagged - pos if truth.get(subj_label.get(e), set())})  # another injection
            m = _metrics(tp, len(flagged) - tp, len(pos) - tp, max(rep.units_scored - len(pos), 0)
                         if name not in {"GRAPH_STRUCTURE"} else max(rep.units_scored // 2 - len(pos), 0))
        if name in {"ISOLATION_FOREST", "LOCAL_OUTLIER_FACTOR", "GRAPH_STRUCTURE", "RELATIONSHIP_NOVELTY"}:
            m["fp_with_other_injected_anomaly"] = other
        out[name] = {**m, "status": rep.status, "units_scored": rep.units_scored, "detections": len(found),
                     "seconds": seconds}
    return out


def _sum(results):
    keys = ("tp", "fp", "fn", "negatives")
    total = {k: sum(r[k] for r in results) for k in keys}
    m = _metrics(total["tp"], total["fp"], total["fn"], total["negatives"])
    if all("fp_with_other_injected_anomaly" in r for r in results):
        m["fp_with_other_injected_anomaly"] = sum(r["fp_with_other_injected_anomaly"] for r in results)
    return m


def study(seeds=(1, 2, 3), scenarios=None) -> dict:
    scenarios = scenarios or SCENARIOS
    report = {"seeds": list(seeds), "scenarios": {}, "sensitivity": {}, "defaults": resolve_policy({})}
    preps = {}
    for sname, sc in scenarios.items():
        preps[sname] = [prepare(seed, **sc) for seed in seeds]
        per = [evaluate(pr) for pr in preps[sname]]
        report["scenarios"][sname] = {
            "records_per_case": [pr["records"] for pr in preps[sname]],
            "prepare_seconds": [pr["prepare_seconds"] for pr in preps[sname]],
            "detectors": {d: {**_sum([r[d] for r in per]), "status": [r[d]["status"] for r in per],
                              "seconds": [r[d]["seconds"] for r in per]} for d in per[0]}}
    for det, (key, values) in SWEEPS.items():
        report["sensitivity"][det] = {"parameter": key, "points": {}}
        for value in values:
            for sname in scenarios:
                res = [evaluate(pr, {key: value}, [det])[det] for pr in preps[sname]]
                report["sensitivity"][det]["points"].setdefault(str(value), {})[sname] = _sum(res)
    return report
