"""AI and ML evaluation runner (program Module 16, M16.05). Synthetic, labelled data only.

* Entity resolution: ``dfap.trinetra.resolution.evaluation.run_synthetic_evaluation`` over several seeds -
  pairwise precision/recall, pairwise and cluster false-merge rates, false-split (missed pair) rate.
* Anomaly detection: ``dfap.trinetra.anomaly.evaluation.study`` - per detector precision/recall/F1 over seeds and
  scenarios (injected anomalies are the labels).
* Assistant: ``dfap.trinetra.assistant.evaluation.evaluate`` on the synthetic timeline case after the
  STANDARD_INVESTIGATION workflow and a gap analysis.

    venv/bin/python scripts/benchmarks/ml_evaluation.py --out docs/testing/benchmarks/m16_ml_evaluation.json
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def entity_resolution(seeds=(7, 23, 41), people=60):
    from dfap.trinetra.resolution.evaluation import run_synthetic_evaluation
    out = {}
    for seed in seeds:
        with tempfile.TemporaryDirectory() as tmp:
            r = run_synthetic_evaluation(seed=seed, people=people, workdir=tmp)
        m = r.get("metrics", r)
        pairs = m["pairs"]
        fn, tp = pairs["false_negative"], pairs["true_positive"]
        out[str(seed)] = {**{k: m[k] for k in ("party_mentions", "true_people", "predicted_person_entities",
                                               "precision", "recall_auto_merge", "pairwise_false_merge_rate",
                                               "cluster_false_merge_rate", "recall_including_review_queue",
                                               "hard_negative_false_merges", "review_items") if k in m},
                          "false_split_rate": round(fn / (tp + fn), 4) if tp + fn else 0.0, "pairs": pairs}
    return out


def anomaly(seeds=(1, 2, 3)):
    from dfap.trinetra.anomaly.evaluation import study
    s = study(seeds=seeds)
    return {"seeds": s["seeds"], "scenarios": {name: {"records_per_case": sc["records_per_case"],
                                                      "detectors": {d: {k: v[k] for k in ("precision", "recall", "f1",
                                                                                          "tp", "fp", "fn", "false_positive_rate") if k in v}
                                                                    for d, v in sc["detectors"].items()}}
                                               for name, sc in s["scenarios"].items()}}


def assistant():
    import logging
    logging.disable(logging.INFO)
    from trinetra_benchmark import Stack
    from dfap.trinetra.assistant.evaluation import evaluate
    from dfap.trinetra.timeline.synthetic import generate
    with tempfile.TemporaryDirectory() as tmp:
        st = Stack(Path(tmp))
        try:
            case = st.case("EVAL-ASSISTANT")
            files, _ = generate()
            st.admit(case, files)
            st.workflow(case)
            st.services.orchestration.ldra.analyse(credential=st.tok["inv"], case_id=case)
            return evaluate(st.services.assistant, credential=st.tok["inv"], case_id=case)
        finally:
            st.close()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    res = {"generated_at": datetime.now(timezone.utc).isoformat(), "entity_resolution": entity_resolution(),
           "anomaly_detection": anomaly(), "assistant": assistant()}
    text = json.dumps(res, indent=1, default=str)
    if a.out:
        Path(a.out).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
