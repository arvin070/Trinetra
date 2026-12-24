"""Module 05 entity resolution benchmark: labeled evaluation, calibration study and scale timings.

Usage:
    python scripts/benchmark_trinetra_entity_resolution.py [--sizes 1000,10000,100000,1000000]
        [--memory-gb 6] [--timeout 2400] [--out docs/testing/M05_benchmark.json]

Each scale run executes in its own subprocess with an address-space limit and a timeout, so a size
that cannot be completed on this host is reported as such instead of being estimated.
All data is synthetic (dfap.trinetra.resolution.benchmark).
"""
import argparse
import json
import os
import platform
import resource
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _peak_rss_sampler(state):
    import psutil
    proc = psutil.Process()
    while not state["stop"]:
        state["peak"] = max(state["peak"], proc.memory_info().rss)
        time.sleep(0.05)


def one_size(records_target: int) -> dict:
    from dfap.trinetra.resolution.benchmark import evaluate_extended, synthetic_records
    from dfap.trinetra.resolution.core import resolve

    people = max(10, round(records_target / 6.6))
    state = {"stop": False, "peak": 0}
    sampler = threading.Thread(target=_peak_rss_sampler, args=(state,), daemon=True)
    sampler.start()
    t = time.perf_counter()
    records = synthetic_records(17, people, case_id="CASE-BENCH")
    records.sort(key=lambda r: r["record_id"])
    gen_s = time.perf_counter() - t
    base = [r for i, r in enumerate(records) if i % 100 != 0]
    new = [r for i, r in enumerate(records) if i % 100 == 0]
    t = time.perf_counter()
    first = resolve("CASE-BENCH", base, run_version=1)
    full_base_s = time.perf_counter() - t
    t = time.perf_counter()
    inc = resolve("CASE-BENCH", records, previous=first, run_version=2)
    inc_s = time.perf_counter() - t
    out = {"records": len(records), "people_generated": people, "mentions": inc["input"]["party_mentions"],
           "identifier_units": inc["input"]["identifier_units"], "generation_seconds": round(gen_s, 2),
           "full_resolution_99pct_seconds": round(full_base_s, 2),
           "incremental_plus_1pct_seconds": round(inc_s, 2),
           "incremental_rescored_pairs": inc["summary"]["rescored_pairs"],
           "incremental_reused_pairs": inc["summary"]["reused_pairs"],
           "candidate_generation": {k: v for k, v in inc["candidate_generation"].items() if k != "exclusions"},
           "exclusions": [{k: v for k, v in x.items() if k != "explanation"} for x in
                          inc["candidate_generation"]["exclusions"]][:20],
           "entities": inc["summary"]["entities"], "outcomes": inc["summary"]["outcomes"]}
    if len(records) <= 20_000:
        t = time.perf_counter()
        full = resolve("CASE-BENCH", records, run_version=2)
        out["full_resolution_100pct_seconds"] = round(time.perf_counter() - t, 2)
        part = lambda o: sorted(sorted(e.get("mention_ids") or e.get("units")) for e in o["entities"])  # noqa: E731
        out["incremental_equals_full"] = part(full) == part(inc)
    metrics = evaluate_extended(inc, records)
    out["quality"] = {k: metrics[k] for k in ("precision", "recall_auto_merge", "recall_including_review_queue",
                                               "f1", "pairwise_false_merge_rate", "false_split_rate",
                                               "person_split_rate", "candidate_generation_recall",
                                               "hard_negative_false_merges", "false_merges_by_truth_prefix",
                                               "posterior_brier", "posterior_ece")}
    state["stop"] = True
    sampler.join()
    out["peak_rss_bytes"] = state["peak"]
    out["peak_rss_gib"] = round(state["peak"] / 2**30, 2)
    return out


def run_child(size, memory_gb, timeout):
    env = dict(os.environ, PYTHONPATH=str(ROOT))

    def limit():
        cap = int(memory_gb * 2**30)
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))

    start = time.perf_counter()
    try:
        proc = subprocess.run([sys.executable, __file__, "--one", str(size)], env=env, capture_output=True, text=True,
                              timeout=timeout, preexec_fn=limit)
    except subprocess.TimeoutExpired:
        return {"records_target": size, "status": "NOT_COMPLETED", "reason": f"exceeded the {timeout} s time limit"}
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        reason = "MemoryError (address-space limit)" if "MemoryError" in (proc.stderr or "") else " | ".join(tail)
        return {"records_target": size, "status": "NOT_COMPLETED", "reason": f"{reason} [limit {memory_gb} GiB]",
                "seconds_before_failure": round(time.perf_counter() - start, 1)}
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    return {"records_target": size, "status": "COMPLETED", **result}


def environment():
    info = {"python": platform.python_version(), "platform": platform.platform(), "cpus": os.cpu_count()}
    try:
        import psutil
        info["memory_total_gib"] = round(psutil.virtual_memory().total / 2**30, 1)
        info["memory_available_gib_at_start"] = round(psutil.virtual_memory().available / 2**30, 1)
    except ImportError:
        pass
    try:
        info["cpu_model"] = next(line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo")
                                 if line.startswith("model name"))
    except (OSError, StopIteration):
        pass
    return info


def evaluation():
    from dfap.trinetra.resolution.benchmark import calibration_study, run_extended
    runs = []
    for seed, people in ((7, 60), (11, 60), (23, 60), (7, 150), (31, 300)):
        m = run_extended(seed, people)
        m.pop("_labels")
        m.pop("_posteriors")
        runs.append({k: m[k] for k in ("seed", "people_generated", "records", "mentions", "precision",
                                       "recall_auto_merge", "recall_including_review_queue", "f1",
                                       "pairwise_false_merge_rate", "cluster_false_merge_rate", "false_split_rate",
                                       "person_split_rate", "candidate_generation_recall", "reduction_ratio",
                                       "hard_negative_false_merges", "false_merges_by_truth_prefix",
                                       "posterior_brier", "posterior_ece", "outcome_confusion", "seconds",
                                       "peak_python_memory_bytes")})
        print(f"eval seed={seed} people={people} precision={m['precision']} recall_auto={m['recall_auto_merge']} "
              f"recall_review={m['recall_including_review_queue']} false_merge={m['pairwise_false_merge_rate']} "
              f"candidate_recall={m['candidate_generation_recall']} s={m['seconds']}", flush=True)
    calibration = calibration_study()
    print(f"calibration held-out {calibration['held_out']}", flush=True)
    return runs, calibration


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--one", type=int)
    parser.add_argument("--sizes", default="1000,10000,100000,1000000")
    parser.add_argument("--memory-gb", type=float, default=6.0)
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--out", default=str(ROOT / "docs/testing/M05_benchmark.json"))
    parser.add_argument("--skip-evaluation", action="store_true")
    args = parser.parse_args()
    if args.one:
        print(json.dumps(one_size(args.one)))
        return
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "environment": environment(),
              "dataset": "synthetic only (dfap.trinetra.resolution.benchmark); not evidence of real-world accuracy"}
    if not args.skip_evaluation:
        report["evaluation"], report["calibration"] = evaluation()
    report["scale"] = []
    for size in [int(x) for x in args.sizes.split(",")]:
        result = run_child(size, args.memory_gb, args.timeout)
        report["scale"].append(result)
        print(json.dumps({k: result.get(k) for k in ("records_target", "status", "records",
                                                     "full_resolution_99pct_seconds", "incremental_plus_1pct_seconds",
                                                     "peak_rss_gib", "reason")}), flush=True)
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True, default=str) + "\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
