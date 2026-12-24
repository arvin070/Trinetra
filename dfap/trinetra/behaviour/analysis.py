"""Activity patterns, baselines and change detection (program Module 07).

Methods (all deterministic):

* **Baselines.** For each subject and feature, the first ``baseline_fraction`` of *covered*
  intervals. A baseline exists only with at least ``min_baseline_intervals`` covered intervals and
  some activity; otherwise the result is ``INSUFFICIENT_DATA`` with the reason. Statistics: n, median,
  MAD, mean, standard deviation, quartiles, minimum, maximum. Baselines are versioned by id.
* **Baseline deviations (count features).** Every later interval is scored with
  ``dfap.m3.baseline.EntityBaselineService.score_observation`` (robust z = (x − median) /
  (1.4826·MAD + ε), strictly earlier history). For count features the Poisson tail probability under
  the baseline mean is also required to pass a Bonferroni-corrected ``alpha``, with a minimum absolute
  change, so normal variation and tiny counts are not flagged. Value features (amounts, durations) are
  not tested per interval (no defensible single-interval test with short baselines); they are tested
  for sustained change only.
* **Change points.** For series of at least ``min_change_intervals`` covered intervals, every
  admissible split is tested with a two-sided Mann-Whitney U test. The best split is reported if its
  Bonferroni-adjusted p-value is below ``alpha`` and the medians differ by at least ``min_ratio``.
* **Alternative explanations.** The same split is evaluated case-wide in the same domain. If case
  volume changes in the same direction and by a similar factor, the change is reported as UNCERTAIN
  with "collection or coverage change" as the leading explanation. Gaps, few observations and weekly
  mix are listed too.
* **Periodicity.** Hour-of-day and weekday concentration: a chi-square test against uniform, with at
  least 24 or 14 events; lag-7 autocorrelation of the daily series, with at least 28 covered days.
* **Recurring sequences.** Ordered pairs (domain:counterpart → domain:counterpart) within
  ``sequence_window_hours``, recurring on at least ``min_sequence_support`` distinct days.
* **Cross-domain co-variation.** Spearman correlation of per-interval series of two domains, with
  at least 8 covered intervals. Reported as co-variation; correlation does not establish causation.

What this module never does: psychological profiling, protected-trait inference, dangerousness or
criminality assessment. ``guard_text`` rejects such wording in any finding.
"""
from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict
from datetime import datetime

from scipy import stats as sps

from dfap.m3.baseline import EntityBaselineService

BEHAVIOUR_VERSION = "trinetra.behaviour.v1"
POLICY_VERSION = "trinetra.behaviour.policy.v1"
DEFAULTS = {"interval": "week", "baseline_fraction": 0.5, "min_baseline_intervals": 4, "z_threshold": 3.5,
            "alpha": 0.01, "min_abs_change": 3.0, "min_change_intervals": 8, "min_segment": 3, "min_ratio": 1.5,
            "coverage_ratio_tolerance": 1.5, "sequence_window_hours": 24.0, "min_sequence_support": 3,
            "max_findings_per_entity": 40}
PROHIBITED = re.compile(
    r"\b(criminal|criminality|guilt|guilty|dangerous|dangerousness|threat level|offender|suspect profile|"
    r"psychological|psychology|personality|mental|deviant|radical|extremist|terrorist|predator|"
    r"religion|religious|caste|ethnicity|ethnic|race|racial|gender|sexual orientation|nationality|"
    r"likely to offend|risk of offending)\b", re.I)
_BASELINE = EntityBaselineService()


def guard_text(text: str) -> str:
    match = PROHIBITED.search(text or "")
    if match:
        raise ValueError(f"Behaviour findings may not contain profiling or protected-trait language: {match.group(0)!r}")
    return text


def _series(cells: dict, intervals: list[str]) -> list[tuple[str, float]]:
    return [(k, cells[k]["value"]) for k in intervals if k in cells]


def baseline(series, p) -> dict:
    covered = [v for _, v in series]
    n_base = max(p["min_baseline_intervals"], int(len(covered) * p["baseline_fraction"]))
    base = covered[:n_base]
    if len(covered) < p["min_baseline_intervals"] + 1 or len(base) < p["min_baseline_intervals"]:
        return {"status": "INSUFFICIENT_DATA", "covered_intervals": len(covered),
                "reason": f"{len(covered)} covered interval(s); at least {p['min_baseline_intervals'] + 1} are needed "
                          "for a baseline and one interval to compare"}
    if not any(base):
        return {"status": "INSUFFICIENT_DATA", "covered_intervals": len(covered),
                "reason": "no activity in the baseline window; a zero baseline is not established behaviour"}
    q = statistics.quantiles(base, n=4) if len(base) >= 2 else [base[0]] * 3
    median = statistics.median(base)
    return {"status": "ESTABLISHED", "intervals": [k for k, _ in series[:n_base]], "n": len(base),
            "nonzero_share": round(sum(1 for x in base if x) / len(base), 3),
            "median": median, "mad": statistics.median([abs(x - median) for x in base]),
            "mean": round(statistics.fmean(base), 4), "stdev": round(statistics.pstdev(base), 4),
            "q25": q[0], "q75": q[2], "min": min(base), "max": max(base), "n_base": n_base}


def deviations(feature, series, base, p, is_count) -> list[dict]:
    if base["status"] != "ESTABLISHED":
        return []
    if not is_count:
        # Value features (amounts, durations): with typical baselines of ~8 intervals no single-interval test
        # is defensible (a distribution-free tail bound is ~2/(n+1)); they are tested for sustained change only.
        base["deviation_test"] = ("NOT_APPLICABLE: single-interval deviations are tested for count features; "
                                  "value features are tested for sustained change (change points)")
        return []
    history = [v for _, v in series[:base["n_base"]]]
    later = series[base["n_base"]:]
    out, tests = [], max(1, len(later))
    # Value features (amounts, durations) are heavy-tailed: score on a log scale and require the value to
    # lie outside the whole baseline range. Count features keep the linear scale plus a Poisson test.
    transform = (lambda x: x) if is_count else math.log1p
    t_history = [transform(v) for v in history]
    for key, value in later:
        if not is_count and base["min"] <= value <= base["max"]:
            continue
        scored = _BASELINE.score_observation("", feature, transform(value), t_history)
        z = scored["robust_z"]
        mean = statistics.fmean(history)
        if abs(value - base["median"]) < p["min_abs_change"]:
            continue
        if is_count:
            prob = sps.poisson.sf(value - 1, mean) if value > mean else sps.poisson.cdf(value, mean)
            if prob * tests >= p["alpha"]:
                continue
        else:
            prob = None
        if abs(z) < p["z_threshold"] or math.isinf(z):
            continue
        out.append({"interval": key, "value": value, "robust_z": round(z, 3), "baseline_median": base["median"],
                    "scale": "linear" if is_count else "log1p",
                    "poisson_tail_p": None if prob is None else float(f"{prob:.3g}"), "tests_corrected": tests,
                    "direction": "INCREASE" if value > base["median"] else "DECREASE",
                    "baseline_model": scored["model_version"]})
    return out


def change_point(series, p) -> dict | None:
    values = [v for _, v in series]
    n, m = len(values), p["min_segment"]
    if n < p["min_change_intervals"]:
        return None
    best = None
    candidates = list(range(m, n - m + 1))
    for k in candidates:
        a, b = values[:k], values[k:]
        if len(set(a + b)) < 2:
            continue
        res = sps.mannwhitneyu(a, b, alternative="two-sided")
        if best is None or res.pvalue < best[1]:
            best = (k, res.pvalue)
    if best is None:
        return None
    k, pv = best
    adj = min(1.0, pv * len(candidates))
    before, after = statistics.median(values[:k]), statistics.median(values[k:])
    ratio = (after + 0.5) / (before + 0.5)
    if adj >= p["alpha"] or (1 / p["min_ratio"] < ratio < p["min_ratio"]):
        return None
    return {"split_interval": series[k][0], "split_index": k, "before_median": before, "after_median": after,
            "ratio": round(ratio, 3), "p_value": float(f"{pv:.3g}"), "p_adjusted": float(f"{adj:.3g}"),
            "candidates_tested": len(candidates), "direction": "INCREASE" if after > before else "DECREASE"}


def case_volume_ratio(events_by_subject, domains, intervals, split_key) -> float | None:
    before = after = 0
    for evs in events_by_subject.values():
        for e in evs:
            if e["domain"] in domains:
                if e["interval"] < split_key:
                    before += 1
                else:
                    after += 1
    nb = sum(1 for k in intervals if k < split_key) or 1
    na = sum(1 for k in intervals if k >= split_key) or 1
    if before == 0:
        return None
    return round((after / na + 0.5) / (before / nb + 0.5), 3)


def case_interval_ratio(events_by_subject, domains, baseline_keys, key) -> float | None:
    """Case-wide volume in one interval relative to the case median over the baseline intervals."""
    per = defaultdict(int)
    for evs in events_by_subject.values():
        for e in evs:
            if e["domain"] in domains:
                per[e["interval"]] += 1
    base = [per.get(k, 0) for k in baseline_keys]
    if not base or statistics.median(base) == 0:
        return None
    return round((per.get(key, 0) + 0.5) / (statistics.median(base) + 0.5), 3)


def periodicity(evs, daily_covered: list[str]) -> list[dict]:
    out = []
    hours = [0] * 24
    weekdays = [0] * 7
    for e in evs:
        hours[e["hour"]] += 1
        weekdays[e["weekday"]] += 1
    if len(evs) >= 24:
        chi = sps.chisquare(hours)
        if chi.pvalue < 0.001:
            top = sorted(range(24), key=lambda h: -hours[h])[:3]
            out.append({"kind": "HOUR_OF_DAY_CONCENTRATION", "peak_hours_utc": sorted(top),
                        "share_in_peak_hours": round(sum(hours[h] for h in top) / len(evs), 3),
                        "chi_square_p": float(f"{chi.pvalue:.3g}"), "events": len(evs)})
    if len(evs) >= 14:
        chi = sps.chisquare(weekdays)
        if chi.pvalue < 0.001:
            out.append({"kind": "WEEKDAY_CONCENTRATION", "weekday_histogram": weekdays,
                        "chi_square_p": float(f"{chi.pvalue:.3g}"), "events": len(evs)})
    if len(daily_covered) >= 28:
        per_day = defaultdict(int)
        for e in evs:
            per_day[e["day"]] += 1
        x = [per_day.get(d, 0) for d in daily_covered]
        if len(set(x)) > 1:
            r = _autocorr(x, 7)
            if r is not None and r >= 0.5:
                out.append({"kind": "WEEKLY_PERIODICITY", "lag7_autocorrelation": round(r, 3),
                            "covered_days": len(daily_covered)})
    return out


def _autocorr(x, lag):
    n = len(x) - lag
    if n < 3:
        return None
    a, b = x[:-lag], x[lag:]
    if statistics.pstdev(a) == 0 or statistics.pstdev(b) == 0:
        return None
    return statistics.correlation(a, b)


def recurring_sequences(evs, p, label) -> list[dict]:
    """Ordered counterpart pairs within a window, kept only if they recur more often than chance.

    Chance model: on the active days where the first event occurs, the second event's counterpart
    appears on a share d2/D of all active days. Support is tested with a one-sided binomial test,
    Bonferroni-corrected over every pair evaluated.
    """
    window = p["sequence_window_hours"] * 3600
    ordered = sorted(evs, key=lambda e: (e["at"], e["record_id"]))
    support, refs = defaultdict(set), defaultdict(list)
    days_with = defaultdict(set)
    for e in ordered:
        for c in e["counterparts"][:1]:
            days_with[(e["domain"], c)].add(e["day"])
    active_days = len({e["day"] for e in ordered}) or 1
    times = [datetime.fromisoformat(e["at"].replace("Z", "+00:00")) for e in ordered]
    for i, e1 in enumerate(ordered):
        for j in range(i + 1, min(i + 50, len(ordered))):
            if (times[j] - times[i]).total_seconds() > window:
                break
            e2 = ordered[j]
            for c1 in e1["counterparts"][:1]:
                for c2 in e2["counterparts"][:1]:
                    if (e1["domain"], c1) == (e2["domain"], c2):
                        continue
                    key = (e1["domain"], c1, e2["domain"], c2)
                    if e1["day"] not in support[key]:
                        support[key].add(e1["day"])
                        refs[key].extend([e1["record_id"], e2["record_id"]])
    tested = max(1, len(support))
    out = []
    for key, days in sorted(support.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(days) < p["min_sequence_support"]:
            continue
        trials = len(days_with[(key[0], key[1])])
        share = min(1.0, len(days_with[(key[2], key[3])]) / active_days)
        pv = sps.binomtest(len(days), trials, share, alternative="greater").pvalue if trials else 1.0
        if pv * tested >= p["alpha"]:
            continue
        out.append({"first": {"domain": key[0], "counterpart": key[1], "label": label(key[1])},
                    "then": {"domain": key[2], "counterpart": key[3], "label": label(key[3])},
                    "days": len(days), "first_day": min(days), "last_day": max(days),
                    "chance_share": round(share, 4), "binomial_p": float(f"{pv:.3g}"), "pairs_tested": tested,
                    "records": refs[key][:20], "window_hours": p["sequence_window_hours"]})
    return out[:10]


def cross_domain(features, intervals) -> list[dict]:
    pairs = [("calls", "transactions"), ("calls", "network_sessions"), ("transactions", "network_sessions"),
             ("emails_sent", "transactions")]
    out = []
    for a, b in pairs:
        if a not in features or b not in features:
            continue
        keys = [k for k in intervals if k in features[a] and k in features[b]]
        if len(keys) < 8:
            continue
        xa, xb = [features[a][k]["value"] for k in keys], [features[b][k]["value"] for k in keys]
        if len(set(xa)) < 2 or len(set(xb)) < 2:
            continue
        rho, pv = sps.spearmanr(xa, xb)
        if abs(rho) >= 0.6 and pv < 0.01:
            out.append({"features": [a, b], "spearman_rho": round(float(rho), 3), "p_value": float(f"{pv:.3g}"),
                        "intervals": len(keys)})
    return out
