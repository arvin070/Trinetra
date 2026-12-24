"""Labeled synthetic evaluation of the Behaviour Analysis Agent (Module 07)."""
from __future__ import annotations

import tempfile
import time
from collections import Counter
from pathlib import Path

from dfap.trinetra.behaviour.synthetic import generate

CHANGE_KINDS = {"ACTIVITY_CHANGE", "BASELINE_DEVIATION"}


def run(seed: int = 3, **scenario) -> dict:
    """Ingest a synthetic case, resolve entities, run behaviour analysis and score it against ground truth."""
    from dfap.trinetra.behaviour.service import BehaviourService
    from dfap.trinetra.resolution.service import EntityResolutionService
    from tests.trinetra_fixtures import CASE, TOKEN, Harness

    files, meta = generate(seed=seed, **scenario)
    with tempfile.TemporaryDirectory() as tmp:
        h = Harness(Path(tmp))
        try:
            for name, raw in files.items():
                h.ingest(name, raw)
            EntityResolutionService(h.engine).resolve(credential=TOKEN, case_id=CASE)
            service = BehaviourService(h.engine)
            start = time.perf_counter()
            service.run(credential=TOKEN, case_id=CASE)
            seconds = time.perf_counter() - start
            out = service.output_internal(CASE)
            truth_of = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id")
                        for r in h.engine.case_records(CASE, include_duplicates=True)}
            return score(out, truth_of, meta, seconds)
        finally:
            h.close()


def score(out, truth_of, meta, seconds) -> dict:
    subject_truth = {}
    for f in out["findings"]:
        owner = Counter(truth_of.get(r["record_id"]) for r in f["evidence_refs"]).most_common(1)[0][0]
        subject_truth.setdefault(f["entity_id"], owner)
    by_subject = {}
    for f in out["findings"]:
        by_subject.setdefault(f["entity_id"], []).append(f)
    scenario_of = meta["truth"]
    flagged_inferred, flagged_any = set(), set()
    for eid, fs in by_subject.items():
        pid = subject_truth.get(eid)
        if any(f["kind"] in CHANGE_KINDS and f["values"].get("feature") == "calls" for f in fs):
            flagged_any.add(pid)
        if any(f["kind"] in CHANGE_KINDS and f["status"] == "INFERRED" for f in fs):
            flagged_inferred.add(pid)
    people = {s: [p for p, sc in scenario_of.items() if sc == s] for s in set(scenario_of.values())}
    changed = people.get("CHANGE", []) + people.get("DROP", [])
    stable = people.get("STABLE", [])
    sequences = {subject_truth.get(f["entity_id"]) for f in out["findings"] if f["kind"] == "RECURRING_SEQUENCE"}
    insufficient = Counter(b["status"] for b in out["baselines"])
    return {"subjects": len(out["entities"]), "findings": len(out["findings"]),
            "true_changes": len(changed), "detected_changes": sum(1 for p in changed if p in flagged_any),
            "detection_rate": round(sum(1 for p in changed if p in flagged_any) / len(changed), 3) if changed else None,
            "stable_subjects": len(stable),
            "stable_with_inferred_change_findings": sum(1 for p in stable if p in flagged_inferred),
            "false_positive_rate": round(sum(1 for p in stable if p in flagged_inferred) / len(stable), 3)
            if stable else None,
            "stable_with_uncertain_findings_only": sum(1 for p in stable if p in flagged_any and p not in flagged_inferred),
            "sequence_found_for": sorted(scenario_of.get(p, "?") for p in sequences if p),
            "sparse_subjects": len(people.get("SPARSE", [])),
            "baselines": dict(insufficient), "seconds": round(seconds, 3)}


SCENARIOS = {
    "clean": {},
    "missing_weeks_5_6": {"gap_weeks": (5, 6)},
    "second_operator_from_week_9": {"second_operator_week": 9},
    "smaller_change_x2": {"change_factor": 2.0},
}


def study(seeds=(3, 5, 7, 9, 11)) -> dict:
    out = {}
    for name, scenario in SCENARIOS.items():
        runs = [run(seed, **scenario) for seed in seeds]
        out[name] = {"runs": runs,
                     "detection_rate": round(sum(r["detected_changes"] for r in runs) /
                                             sum(r["true_changes"] for r in runs), 3),
                     "false_positive_rate": round(sum(r["stable_with_inferred_change_findings"] for r in runs) /
                                                  sum(r["stable_subjects"] for r in runs), 3),
                     "sequence_recovered": sum(1 for r in runs if r["sequence_found_for"] == ["SEQUENCE"]),
                     "seeds": list(seeds)}
    return out
