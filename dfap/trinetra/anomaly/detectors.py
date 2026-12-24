"""Anomaly detectors (program Module 08).

Statistical (event values per subject and feature, log1p scale, so each subject is compared with its
own history and distributions that differ between people are not mixed):
  ROBUST_MAD  median/MAD robust z (``dfap.investigation.detectors.robust_z_score``, reused)
  IQR         Tukey fences (distance above Q3 in IQRs)
  ZSCORE      mean/standard deviation z (evaluated for comparison; affected by masking)
Timing and sequence:
  RARE_HOUR          events at an hour of day the subject otherwise almost never uses (UTC)
  TRANSACTION_BURST  many transactions in a short window, Poisson tail test against the subject's own
                     daily rate, Bonferroni over active days
  PASS_THROUGH       an incoming transfer followed within a window by an outgoing transfer of a similar
                     amount from the same account, recurring
  DAILY_FREQUENCY    daily event count against the same weekday's history (weekly seasonality),
                     covered days only (missing collection is not a zero)
  BEHAVIOUR_DEVIATION  count-feature deviations from the M07 Behaviour Analysis run (reused, not recomputed)
Machine learning (entity level, case population, transient fit):
  ISOLATION_FOREST, LOCAL_OUTLIER_FACTOR  scikit-learn, robust-scaled activity-profile features
Graph (M06 knowledge graph):
  GRAPH_STRUCTURE       unusually many distinct counterparts or interactions relative to other parties
  RELATIONSHIP_NOVELTY  many counterparts first observed in the latest part of the case window
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
from scipy import stats

from dfap.investigation.detectors import robust_z_score
from dfap.trinetra.anomaly.framework import Detection, DetectionInput, Detector, DetectorReport
from dfap.trinetra.anomaly.units import VALUE_UNITS

MAX_REFS = 20
DOMAIN_OF_FEATURE = {"call_duration_seconds": "CDR", "bytes_sent": "IPDR", "bytes_received": "IPDR"}
GROUP = {"CDR": "communication", "EMAIL": "communication", "SOCIAL": "communication", "FINANCIAL": "financial",
         "IPDR": "network", "NETWORK_LOG": "network", "DEVICE_LOG": "network"}
def robust_z_all(x) -> np.ndarray:
    """Robust z of every value (median/MAD via dfap.investigation.detectors.robust_z_score).

    When over half the values are identical the MAD is 0; the scale then falls back to
    1.2533 x the mean absolute deviation from the median (consistent for normal data), not to the
    standard deviation, which the outliers themselves inflate.
    """
    x = np.asarray(x, dtype=float)
    med = float(np.median(x))
    mad = float(np.median(np.abs(x - med)))
    fallback = max(1.2533 * float(np.mean(np.abs(x - med))), 1e-4)
    return np.array([robust_z_score(v, med, mad, fallback) for v in x])


VALUE_ALTERNATIVES = ["A legitimate one-off event (a large purchase, a long call, a backup or software update).",
                      "A data-entry, unit or currency error in the source record.",
                      "The subject's history in this evidence may be too short to show its normal range."]


def _label(data, eid):
    return (data.labels.get(eid) or (eid, None))[0]


def _feature_domain(feature):
    return "FINANCIAL" if feature.startswith("amount:") else DOMAIN_OF_FEATURE.get(feature, "OTHER")


def _fmt(x):
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.2f}"


# --------------------------------------------------------------------------- statistical
class ValueOutlierDetector(Detector):
    kind = "STATISTICAL"
    domains = ("FINANCIAL", "CDR", "IPDR")
    method = "MAD"

    def __init__(self, name, method, description):
        self.name, self.method, self.description = name, method, description
        self.config_keys = ("min_group_size", "tails", {"MAD": "mad_threshold", "IQR": "iqr_k",
                                                         "ZSCORE": "zscore_threshold"}[method])

    def _scores(self, x, policy):
        if self.method == "MAD":
            return robust_z_all(x), float(np.median(x)), policy["mad_threshold"], "ROBUST_Z"
        if self.method == "IQR":
            q1, q3 = np.percentile(x, [25, 75])
            iqr = max(q3 - q1, 1e-9)
            above = (x - q3) / iqr
            below = (q1 - x) / iqr
            return np.where(x >= q3, above, -below), float(np.median(x)), policy["iqr_k"], "IQR_DISTANCE"
        mean, sd = float(np.mean(x)), float(np.std(x)) or 1e-9
        return (x - mean) / sd, mean, policy["zscore_threshold"], "Z_SCORE"

    def detect(self, data: DetectionInput):
        p = data.policy
        report, out = DetectorReport(self.name), []
        for sid, evs in data.events.items():
            groups = defaultdict(list)
            for e in evs:
                for feature, value in e["values"].items():
                    groups[feature].append((value, e))
            for feature, items in groups.items():
                if len(items) < p["min_group_size"]:
                    report.insufficient_groups += 1
                    continue
                raw = np.array([v for v, _ in items])
                x = np.log1p(np.maximum(raw, 0))
                scores, centre, threshold, score_type = self._scores(x, p)
                report.units_scored += len(items)
                report.scores.extend(float(s) for s in scores)
                typical = float(np.expm1(centre))
                for (value, e), s in zip(items, scores):
                    flagged = s >= threshold or (p["tails"] == "both" and s <= -threshold)
                    if not flagged:
                        continue
                    direction = "HIGH" if s > 0 else "LOW"
                    unit = VALUE_UNITS.get(feature, feature.split(":")[1] if ":" in feature else "")
                    name = "amount" if feature.startswith("amount:") else feature.replace("_", " ")
                    out.append(Detection(
                        detector=self.name, level="EVENT", domain=_feature_domain(feature), key=f"{e['record_id']}:{feature}",
                        entity_id=sid, entity_label=_label(data, sid),
                        statement=f"Record {e['record_id']} has {name} {_fmt(value)} {unit}, against a typical "
                                  f"{_fmt(typical)} {unit} for this subject ({len(items)} records; "
                                  f"{score_type.lower().replace('_', ' ')} {s:.1f}).",
                        score=round(float(s), 3), score_type=score_type, threshold=threshold, direction=direction,
                        features=[{"feature": feature, "value": value, "reference": round(typical, 3),
                                   "deviation": round(float(s), 3), "unit": unit,
                                   "reference_kind": "subject median" if self.method != "ZSCORE" else "subject mean",
                                   "scale": "log1p"}],
                        evidence_refs=[e["ref"]], alternatives=VALUE_ALTERNATIVES,
                        values={"group_size": len(items), "feature": feature, "at": e["at"]}))
        return out, report


# --------------------------------------------------------------------------- timing / sequence
class RareHourDetector(Detector):
    name, kind, version = "RARE_HOUR", "TEMPORAL", "1"
    domains = ("FINANCIAL", "CDR", "IPDR", "EMAIL", "SOCIAL")
    description = "Events at an hour of day (UTC, ±1 h band) the subject otherwise almost never uses."
    config_keys = ("rare_hour_min_events", "rare_hour_max_share")

    def detect(self, data):
        p = data.policy
        report, out = DetectorReport(self.name), []
        for sid, evs in data.events.items():
            by_group = defaultdict(list)
            for e in evs:
                by_group[GROUP.get(e["domain"], "other")].append(e)
            for group, items in by_group.items():
                n = len(items)
                if n < p["rare_hour_min_events"]:
                    report.insufficient_groups += 1
                    continue
                hours = Counter(e["hour"] for e in items)
                report.units_scored += n
                limit = max(2, math.ceil(p["rare_hour_max_share"] * n))
                flagged_hours = {}
                for h in range(24):  # the ±1 h band around h holds at most `limit` of the subject's events
                    band = sum(hours[(h + d) % 24] for d in (-1, 0, 1))
                    if hours[h] and band <= limit:
                        flagged_hours[h] = band
                for h, band in sorted(flagged_hours.items()):
                    hits = [e for e in items if e["hour"] == h]
                    share = hours[h] / n
                    report.scores.append(share)
                    for e in hits:
                        out.append(Detection(
                            detector=self.name, level="EVENT", domain=e["domain"], key=f"{e['record_id']}:hour",
                            entity_id=sid, entity_label=_label(data, sid),
                            statement=f"Record {e['record_id']} occurred at {h:02d}:00–{h:02d}:59 UTC; only "
                                      f"{band} of the subject's {n} {group} records fall within an hour of that time.",
                            score=round(1 - band / n, 4), score_type="ONE_MINUS_BAND_SHARE",
                            threshold=round(1 - limit / n, 4), direction="RARE",
                            features=[{"feature": "hour_of_day_utc", "value": h, "reference": hours.most_common(1)[0][0],
                                       "deviation": round(band / n, 4), "unit": "hour",
                                       "reference_kind": "subject's most common hour"}],
                            evidence_refs=[e["ref"]],
                            alternatives=["Hours are UTC; a time-zone difference or travel shifts local time.",
                                          "An occasional late or early event is common in ordinary activity.",
                                          "Source clocks may be wrong or set to another zone."],
                            values={"events_in_group": n, "events_within_1h": band, "at": e["at"]}))
        return out, report


class BurstDetector(Detector):
    name, kind, version = "TRANSACTION_BURST", "TEMPORAL", "1"
    domains = ("FINANCIAL",)
    description = ("Many transactions within a short window, Poisson tail test against the subject's own rate on "
                   "active days, Bonferroni-adjusted over active days.")
    config_keys = ("burst_window_minutes", "burst_min_events", "alpha", "min_group_size")

    def detect(self, data):
        p = data.policy
        window = p["burst_window_minutes"] * 60
        report, out = DetectorReport(self.name), []
        for sid, evs in data.events.items():
            items = sorted((e for e in evs if e["domain"] == "FINANCIAL"), key=lambda e: e["ts"])
            days = sorted({e["day"] for e in items})
            if len(items) < p["min_group_size"] or len(days) < 5:
                report.insufficient_groups += 1
                continue
            report.units_scored += len(items)
            # expected events in one window on an active day, from the subject's median active-day count
            per_day = np.median(list(Counter(e["day"] for e in items).values()))
            lam = max(per_day, 1.0) * window / (12 * 3600)  # activity assumed spread over ~12 h of a day
            best, j = None, 0
            for i, e in enumerate(items):
                while items[j]["ts"] < e["ts"] - window:
                    j += 1
                count = i - j + 1
                if best is None or count > best[0]:
                    best = (count, j, i)
            if best is None:
                continue
            count, a, b = best
            p_value = float(stats.poisson.sf(count - 1, lam))
            adjusted = min(1.0, p_value * len(days))
            report.scores.append(count)
            if count < p["burst_min_events"] or adjusted >= p["alpha"]:
                continue
            burst = items[a:b + 1]
            out.append(Detection(
                detector=self.name, level="PATTERN", domain="FINANCIAL", key=f"{sid}:{burst[0]['record_id']}",
                entity_id=sid, entity_label=_label(data, sid),
                statement=f"{count} transactions were recorded within {p['burst_window_minutes']} minutes from "
                          f"{burst[0]['at']}, against about {lam:.1f} expected from this subject's usual daily rate.",
                score=round(-math.log10(max(adjusted, 1e-300)), 3), score_type="NEG_LOG10_ADJUSTED_P",
                threshold=round(-math.log10(p["alpha"]), 3), direction="HIGH",
                features=[{"feature": "transactions_in_window", "value": count, "reference": round(lam, 2),
                           "deviation": round(count / max(lam, 1e-9), 2), "unit": "transactions",
                           "reference_kind": "expected from subject's median active-day rate"}],
                evidence_refs=[e["ref"] for e in burst][:MAX_REFS],
                alternatives=["Batch processing or posting delays can stamp many transactions together.",
                              "Splitting one payment into instalments, or a recurring payroll or bill run.",
                              "Timestamps may be rounded or assigned at settlement, not at initiation."],
                values={"p_value": p_value, "p_adjusted": adjusted, "active_days": len(days),
                        "window_start": burst[0]["at"], "window_end": burst[-1]["at"]}))
        return out, report


class PassThroughDetector(Detector):
    name, kind, version = "PASS_THROUGH", "SEQUENCE", "1"
    domains = ("FINANCIAL",)
    description = ("An incoming transfer followed within a window by an outgoing transfer of a similar amount "
                   "from the same account, occurring repeatedly.")
    config_keys = ("pass_through_window_hours", "pass_through_tolerance", "pass_through_min_occurrences")

    def detect(self, data):
        p = data.policy
        window = p["pass_through_window_hours"] * 3600
        report, out = DetectorReport(self.name), []
        for account, slot in sorted(data.accounts.items()):
            ins = sorted(slot["in"], key=lambda e: e["ts"])
            outs = sorted(slot["out"], key=lambda e: e["ts"])
            if not ins or not outs:
                continue
            report.units_scored += len(ins)
            used, pairs = set(), []
            for e in ins:
                amt = next((v for k, v in e["values"].items() if k.startswith("amount:")), None)
                if amt is None or amt <= 0:
                    continue
                for o in outs:
                    if o["record_id"] in used or not 0 < o["ts"] - e["ts"] <= window or o["currency"] != e["currency"]:
                        continue
                    oamt = next((v for k, v in o["values"].items() if k.startswith("amount:")), None)
                    if oamt is not None and abs(oamt - amt) <= p["pass_through_tolerance"] * amt:
                        used.add(o["record_id"])
                        pairs.append((e, o, amt, oamt))
                        break
            report.scores.append(len(pairs))
            if len(pairs) < p["pass_through_min_occurrences"]:
                continue
            owner = slot["owner"]
            share = len(pairs) / len(ins)
            hours = [round((o["ts"] - e["ts"]) / 3600, 2) for e, o, _, _ in pairs]
            out.append(Detection(
                detector=self.name, level="PATTERN", domain="FINANCIAL", key=f"account:{account}",
                entity_id=owner, entity_label=_label(data, owner) if owner else None,
                statement=f"Account {account}: {len(pairs)} of {len(ins)} incoming transfers were followed within "
                          f"{p['pass_through_window_hours']} h by an outgoing transfer within "
                          f"{p['pass_through_tolerance']:.0%} of the same amount (median gap {np.median(hours):.1f} h).",
                score=float(len(pairs)), score_type="MATCHED_PAIRS",
                threshold=float(p["pass_through_min_occurrences"]), direction="PATTERN",
                features=[{"feature": "matched_in_out_pairs", "value": len(pairs), "reference": len(ins),
                           "deviation": round(share, 3), "unit": "pairs",
                           "reference_kind": "incoming transfers to the account"}],
                evidence_refs=[r for e, o, _, _ in pairs for r in (e["ref"], o["ref"])][:MAX_REFS],
                alternatives=["Transfers between a person's own accounts, or a payment intermediary or agent.",
                              "Shared household or business expenses passed on to another party.",
                              "The pairing is by amount and time only; the funds are not shown to be the same."],
                values={"account": account, "pairs": len(pairs), "incoming": len(ins), "outgoing": len(outs),
                        "gaps_hours": hours[:20]}))
        return out, report


class DailyFrequencyDetector(Detector):
    name, kind, version = "DAILY_FREQUENCY", "TEMPORAL", "1"
    domains = ("CDR", "FINANCIAL", "IPDR", "EMAIL", "SOCIAL")
    description = ("Daily event count against the median of the same weekday (weekly seasonality) on days the case "
                   "has evidence for the domain; Poisson tail test, Bonferroni over days.")
    config_keys = ("min_same_weekday_days", "daily_min_excess", "daily_alpha")

    def detect(self, data):
        p = data.policy
        report, out = DetectorReport(self.name), []
        for sid, evs in data.events.items():
            by_domain = defaultdict(list)
            for e in evs:
                by_domain[e["domain"]].append(e)
            for domain, items in by_domain.items():
                covered = sorted(data.day_coverage.get(domain, ()))
                if len(covered) < 7 * p["min_same_weekday_days"]:
                    report.insufficient_groups += 1
                    continue
                counts = Counter(e["day"] for e in items)
                weekday_of = {d: _weekday(d) for d in covered}
                tests = 0
                candidates = []
                for d in covered:
                    same = [counts.get(x, 0) for x in covered if weekday_of[x] == weekday_of[d] and x != d]
                    if len(same) < p["min_same_weekday_days"]:
                        continue
                    tests += 1
                    expected = max(float(np.median(same)), 0.5)
                    observed = counts.get(d, 0)
                    report.scores.append(observed - expected)
                    if observed - expected < p["daily_min_excess"]:
                        continue
                    candidates.append((d, observed, expected, float(stats.poisson.sf(observed - 1, expected))))
                report.units_scored += tests
                for d, observed, expected, pv in candidates:
                    adjusted = min(1.0, pv * max(tests, 1))
                    if adjusted >= p["daily_alpha"]:
                        continue
                    day_events = [e for e in items if e["day"] == d]
                    out.append(Detection(
                        detector=self.name, level="ENTITY_INTERVAL", domain=domain, key=f"{sid}:{domain}:{d}",
                        entity_id=sid, entity_label=_label(data, sid),
                        statement=f"{observed} {domain} records on {d} ({_WEEKDAYS[weekday_of[d]]}), against a median "
                                  f"of {expected:g} on the same weekday in this evidence.",
                        score=round(-math.log10(max(adjusted, 1e-300)), 3), score_type="NEG_LOG10_ADJUSTED_P",
                        threshold=round(-math.log10(p["daily_alpha"]), 3), direction="HIGH",
                        features=[{"feature": f"daily_{domain.lower()}_records", "value": observed,
                                   "reference": expected, "deviation": round(observed / expected, 2),
                                   "unit": "records", "reference_kind": "same-weekday median"}],
                        evidence_refs=[e["ref"] for e in day_events][:MAX_REFS],
                        alternatives=["A one-off occasion (an event, an emergency, a holiday) raises activity.",
                                      "Duplicate or re-exported records in the source for that day.",
                                      "Days without evidence are excluded; collection on neighbouring days may differ."],
                        values={"day": d, "p_value": pv, "p_adjusted": adjusted, "days_tested": tests}))
        return out, report


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _weekday(day):
    from datetime import date
    return date.fromisoformat(day).weekday()


class BehaviourDeviationDetector(Detector):
    name, kind, version = "BEHAVIOUR_DEVIATION", "TEMPORAL", "1"
    domains = ("CDR", "FINANCIAL", "IPDR", "EMAIL", "SOCIAL")
    description = "Count-feature baseline deviations from the latest M07 Behaviour Analysis run (reused)."

    def detect(self, data):
        report = DetectorReport(self.name)
        if not data.behaviour:
            report.status, report.note = "NOT_AVAILABLE", "No Behaviour Analysis run for this case."
            return [], report
        out = []
        # units = subject-feature-interval cells M07 tested (established count baselines x covered intervals)
        report.units_scored = sum(len(data.behaviour["intervals"]) for bl in data.behaviour["baselines"]
                                  if bl["status"] == "ESTABLISHED" and not bl["feature"].startswith(("amount_", "mean_")))
        for f in data.behaviour["findings"]:
            if f["kind"] != "BASELINE_DEVIATION":
                continue
            v = f["values"]
            report.scores.append(abs(v.get("robust_z") or 0))
            out.append(Detection(
                detector=self.name, level="ENTITY_INTERVAL", domain="MULTI", key=f"{f['finding_id']}",
                entity_id=f["entity_id"], entity_label=f["entity_label"], statement=f["statement"],
                score=round(float(v.get("robust_z") or 0), 3), score_type="ROBUST_Z",
                threshold=float(data.behaviour["parameters"]["z_threshold"]), direction=v.get("direction"),
                features=[{"feature": v["feature"], "value": v["value"], "reference": v["baseline_median"],
                           "deviation": v.get("robust_z"), "unit": f"per {data.behaviour['interval']}",
                           "reference_kind": "M07 baseline median"}],
                evidence_refs=f["evidence_refs"][:MAX_REFS], alternatives=f["alternative_explanations"],
                status=f["status"], values={"behaviour_finding_id": f["finding_id"],
                                            "behaviour_version": data.behaviour.get("run_version"),
                                            "interval": v.get("interval"),
                                            "poisson_tail_p": v.get("poisson_tail_p")}))
        return out, report


# --------------------------------------------------------------------------- machine learning
PROFILE_FEATURES = ("calls_per_active_day", "distinct_call_counterparts", "median_call_duration_log",
                    "transactions_per_active_day", "distinct_beneficiaries", "sessions_per_active_day",
                    "distinct_destinations", "night_share")


def entity_profiles(data, min_events):
    rows, ids, refs = [], [], {}
    for sid, evs in sorted(data.events.items()):
        if len(evs) < min_events:
            continue
        days = len({e["day"] for e in evs}) or 1
        calls = [e for e in evs if e["domain"] == "CDR"]
        txns = [e for e in evs if e["domain"] == "FINANCIAL"]
        sessions = [e for e in evs if GROUP.get(e["domain"]) == "network"]
        durations = [e["values"]["call_duration_seconds"] for e in calls if "call_duration_seconds" in e["values"]]
        row = {"calls_per_active_day": len(calls) / days,
               "distinct_call_counterparts": len({c for e in calls for c in e["counterparts"]}),
               "median_call_duration_log": math.log1p(np.median(durations)) if durations else np.nan,
               "transactions_per_active_day": len(txns) / days,
               "distinct_beneficiaries": len({c for e in txns for c in e["counterparts"]}),
               "sessions_per_active_day": len(sessions) / days,
               "distinct_destinations": len({c for e in sessions for c in e["counterparts"]}),
               "night_share": sum(1 for e in evs if e["hour"] < 6) / len(evs)}
        rows.append([row[f] for f in PROFILE_FEATURES])
        ids.append(sid)
        refs[sid] = [e["ref"] for e in evs[:MAX_REFS]]
    return np.array(rows, dtype=float) if rows else np.zeros((0, len(PROFILE_FEATURES))), ids, refs


class ProfileOutlierDetector(Detector):
    kind, version = "MACHINE_LEARNING", "1"
    domains = ("CDR", "FINANCIAL", "IPDR")

    def __init__(self, name, algorithm, description):
        self.name, self.algorithm, self.description = name, algorithm, description
        self.config_keys = ("min_entities", "min_entity_events", "ml_z_threshold", "random_state",
                            "isolation_forest_estimators" if algorithm == "IF" else "lof_neighbors")

    def detect(self, data):
        import sklearn
        from sklearn.ensemble import IsolationForest
        from sklearn.neighbors import LocalOutlierFactor
        from sklearn.preprocessing import RobustScaler

        p = data.policy
        report = DetectorReport(self.name)
        X, ids, refs = entity_profiles(data, p["min_entity_events"])
        if len(ids) < p["min_entities"]:
            report.status = "INSUFFICIENT_DATA"
            report.note = f"{len(ids)} subjects with >= {p['min_entity_events']} events; {p['min_entities']} needed."
            return [], report
        medians = np.nanmedian(X, axis=0)
        missing = np.isnan(X)
        X = np.where(missing, medians, X)                      # a missing domain takes the case median
        scaler = RobustScaler(quantile_range=(25.0, 75.0)).fit(X)
        Z = scaler.transform(X)
        Z = np.where(np.abs(Z) > 1e6, np.sign(Z) * 1e6, Z)
        if self.algorithm == "IF":
            model = IsolationForest(n_estimators=int(p["isolation_forest_estimators"]), contamination="auto",
                                    random_state=int(p["random_state"]), max_features=1.0, n_jobs=1).fit(Z)
            raw = -model.score_samples(Z)
        else:
            model = LocalOutlierFactor(n_neighbors=min(int(p["lof_neighbors"]), len(ids) - 1))
            model.fit(Z)
            raw = -model.negative_outlier_factor_
        z = robust_z_all(raw)
        report.units_scored, report.scores = len(ids), [float(v) for v in z]
        report.training = {"scope": "TRANSIENT_PER_RUN_UNSUPERVISED", "population": len(ids),
                           "features": list(PROFILE_FEATURES), "sklearn": sklearn.__version__,
                           "imputed_cells": int(missing.sum()), "persisted": False}
        out = []
        for i, sid in enumerate(ids):
            if z[i] < p["ml_z_threshold"]:
                continue
            top = sorted(range(len(PROFILE_FEATURES)), key=lambda j: -abs(Z[i, j]))[:3]
            feats = [{"feature": PROFILE_FEATURES[j], "value": round(float(X[i, j]), 4),
                      "reference": round(float(medians[j]), 4), "deviation": round(float(Z[i, j]), 2),
                      "unit": "IQRs from case median", "reference_kind": "case median",
                      "imputed": bool(missing[i, j])} for j in top]
            text = "; ".join(f"{f['feature'].replace('_', ' ')} {f['value']:g} (case median {f['reference']:g})"
                             for f in feats)
            out.append(Detection(
                detector=self.name, level="ENTITY", domain="MULTI", key=f"{sid}",
                entity_id=sid, entity_label=_label(data, sid),
                statement=f"The subject's recorded activity profile is unusual among the {len(ids)} subjects of this "
                          f"case ({self.name.replace('_', ' ').lower()} outlier score, robust z {z[i]:.1f}). "
                          f"Largest differences: {text}.",
                score=round(float(z[i]), 3), score_type="ROBUST_Z_OF_OUTLIER_SCORE",
                threshold=float(p["ml_z_threshold"]), direction="HIGH", features=feats,
                evidence_refs=refs[sid],
                alternatives=["Businesses, shared or family devices, and switchboards have atypical profiles.",
                              "Uneven evidence collection across subjects changes their profiles.",
                              "The comparison is only with the other subjects present in this case's evidence."],
                values={"raw_outlier_score": round(float(raw[i]), 4), "population": len(ids)}))
        return out, report


# --------------------------------------------------------------------------- graph
def _party_graph(graph):
    """Per person/organization: interaction edges reached through the identifiers it uses."""
    nodes = graph["nodes"]
    uses = defaultdict(set)           # party -> identifier nodes
    owner = defaultdict(set)          # identifier -> parties
    interactions = defaultdict(list)  # identifier -> [edge]
    for e in graph["edges"]:
        if e["status"] not in {"OBSERVED", "VERIFIED"}:
            continue
        if e["edge_type"] == "USES_IDENTIFIER":
            uses[e["source"]].add(e["target"])
            owner[e["target"]].add(e["source"])
        elif e["edge_type"] in {"CALLED", "CONNECTED_TO", "TRANSFERRED_TO", "INTERACTED_WITH", "EMAILED",
                                "ACCESSED"}:
            interactions[e["source"]].append(e)
            interactions[e["target"]].append(e)
    parties = {}
    for party, idents in uses.items():
        if nodes.get(party, {}).get("node_type") not in {"PERSON", "ORGANIZATION"}:
            continue
        counterparts, edges = {}, []
        for ident in idents:
            for e in interactions.get(ident, ()):
                other = e["target"] if e["source"] == ident else e["source"]
                if other in idents:
                    continue
                key = min(owner.get(other) or {other})  # collapse a counterpart's identifiers onto its party
                edges.append(e)
                first = e.get("first_seen")
                counterparts[key] = min(counterparts.get(key) or first or "", first or "") or None
        parties[party] = {"counterparts": counterparts, "edges": edges,
                          "interactions": sum(e["evidence_count"] for e in edges)}
    return parties


class GraphStructureDetector(Detector):
    name, kind, version = "GRAPH_STRUCTURE", "GRAPH", "1"
    domains = ("GRAPH",)
    description = ("Distinct counterparts and interaction volume per person or organization (OBSERVED/VERIFIED "
                   "edges of the M06 graph), robust z on log1p scale against the case's other parties.")
    config_keys = ("graph_z_threshold", "min_entities")

    def detect(self, data):
        p = data.policy
        report = DetectorReport(self.name)
        if not data.graph:
            report.status, report.note = "NOT_AVAILABLE", "No knowledge graph version for this case."
            return [], report
        parties = _party_graph(data.graph)
        active = {k: v for k, v in parties.items() if v["counterparts"]}
        if len(active) < p["min_entities"]:
            report.status, report.note = "INSUFFICIENT_DATA", f"{len(active)} connected parties."
            return [], report
        out = []
        for metric in ("distinct_counterparts", "interactions"):
            values = {k: (len(v["counterparts"]) if metric == "distinct_counterparts" else v["interactions"])
                      for k, v in active.items()}
            x = np.log1p(np.array(list(values.values()), dtype=float))
            med = float(np.median(x))
            zs = dict(zip(values, robust_z_all(x)))
            report.units_scored += len(values)
            for party, value in values.items():
                z = float(zs[party])
                report.scores.append(z)
                if z < p["graph_z_threshold"]:
                    continue
                edges = sorted(active[party]["edges"], key=lambda e: -e["evidence_count"])
                refs = [r for e in edges for r in e.get("evidence_refs", [])[:2]][:MAX_REFS]
                typical = float(np.expm1(med))
                out.append(Detection(
                    detector=self.name, level="GRAPH", domain="GRAPH", key=f"{party}:{metric}",
                    entity_id=party, entity_label=(data.graph["nodes"].get(party) or {}).get("label"),
                    statement=f"In graph v{data.graph['version']}, this party has {value} "
                              f"{metric.replace('_', ' ')} against a case median of {typical:.0f} among "
                              f"{len(values)} connected parties (robust z {z:.1f}).",
                    score=round(z, 3), score_type="ROBUST_Z", threshold=float(p["graph_z_threshold"]), direction="HIGH",
                    features=[{"feature": metric, "value": value, "reference": round(typical, 2),
                               "deviation": round(z, 2), "unit": "count", "reference_kind": "case median",
                               "scale": "log1p"}],
                    evidence_refs=refs,
                    alternatives=["An unusual position in the graph is not evidence of wrongdoing: businesses, "
                                  "shared phones, switchboards and family organisers are hubs.",
                                  "The graph contains only parties present in this case's evidence.",
                                  "More evidence collected for one party inflates its connections."],
                    values={"graph_version": data.graph["version"], "metric": metric,
                            "top_edges": [e["edge_id"] for e in edges[:10]]}))
        return out, report


class RelationshipNoveltyDetector(Detector):
    name, kind, version = "RELATIONSHIP_NOVELTY", "GRAPH", "1"
    domains = ("GRAPH",)
    description = ("Counterparts first observed in the latest fraction of the case window, against the party's "
                   "established counterparts and against the case's other parties (robust z).")
    config_keys = ("novelty_recent_fraction", "novelty_min_new", "novelty_min_established", "graph_z_threshold",
                   "min_entities")

    def detect(self, data):
        p = data.policy
        report = DetectorReport(self.name)
        if not data.graph:
            report.status, report.note = "NOT_AVAILABLE", "No knowledge graph version for this case."
            return [], report
        parties = _party_graph(data.graph)
        firsts = [f for v in parties.values() for f in v["counterparts"].values() if f]
        if len(parties) < p["min_entities"] or not firsts:
            report.status, report.note = "INSUFFICIENT_DATA", f"{len(parties)} parties with dated edges."
            return [], report
        start, end = min(firsts), max(firsts)
        t0, t1 = _epoch(start), _epoch(end)
        cutoff = t1 - (t1 - t0) * p["novelty_recent_fraction"]
        counts = {}
        for party, v in parties.items():
            new = [c for c, f in v["counterparts"].items() if f and _epoch(f) >= cutoff]
            old = [c for c, f in v["counterparts"].items() if f and _epoch(f) < cutoff]
            counts[party] = (new, old)
        zs = dict(zip(counts, robust_z_all(np.log1p([len(n) for n, _ in counts.values()]))))
        report.units_scored = len(counts)
        out = []
        for party, (new, old) in sorted(counts.items()):
            z = float(zs[party])
            report.scores.append(z)
            if len(new) < p["novelty_min_new"] or len(old) < p["novelty_min_established"] or z < p["graph_z_threshold"]:
                continue
            edges = [e for e in parties[party]["edges"] if e.get("first_seen") and _epoch(e["first_seen"]) >= cutoff]
            refs = [r for e in edges for r in e.get("evidence_refs", [])[:1]][:MAX_REFS]
            out.append(Detection(
                detector=self.name, level="GRAPH", domain="GRAPH", key=f"{party}",
                entity_id=party, entity_label=(data.graph["nodes"].get(party) or {}).get("label"),
                statement=f"{len(new)} of this party's {len(new) + len(old)} counterparts were first observed after "
                          f"{_iso(cutoff)} (the latest {p['novelty_recent_fraction']:.0%} of the case window), "
                          f"against {len(old)} established earlier (robust z {z:.1f} among {len(counts)} parties).",
                score=round(z, 3), score_type="ROBUST_Z", threshold=float(p["graph_z_threshold"]), direction="HIGH",
                features=[{"feature": "new_counterparts", "value": len(new), "reference": len(old),
                           "deviation": round(z, 2), "unit": "counterparts",
                           "reference_kind": "established counterparts"}],
                evidence_refs=refs,
                alternatives=["A new job, move, business or phone number brings many new contacts at once.",
                              "Evidence for the latest period may come from a source with wider coverage.",
                              "First observation in this evidence is not the start of the real relationship."],
                values={"graph_version": data.graph["version"], "cutoff": _iso(cutoff),
                        "new": len(new), "established": len(old)}))
        return out, report


def _epoch(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def default_registry():
    from dfap.trinetra.anomaly.framework import DetectorRegistry
    reg = DetectorRegistry()
    reg.register(ValueOutlierDetector("ROBUST_MAD", "MAD", "Robust z (median/MAD) of event values per subject and "
                                      "feature, log1p scale; reuses dfap.investigation.detectors.robust_z_score."))
    reg.register(ValueOutlierDetector("IQR", "IQR", "Tukey fence distance above Q3 in IQRs per subject and feature, "
                                      "log1p scale."))
    reg.register(ValueOutlierDetector("ZSCORE", "ZSCORE", "Mean/standard deviation z per subject and feature, log1p "
                                      "scale (comparison method; sensitive to masking)."))
    for cls in (RareHourDetector, BurstDetector, PassThroughDetector, DailyFrequencyDetector,
                BehaviourDeviationDetector, GraphStructureDetector, RelationshipNoveltyDetector):
        reg.register(cls())
    reg.register(ProfileOutlierDetector("ISOLATION_FOREST", "IF", "scikit-learn IsolationForest on robust-scaled "
                                        "subject activity profiles (configuration follows dfap.m3.anomaly)."))
    reg.register(ProfileOutlierDetector("LOCAL_OUTLIER_FACTOR", "LOF", "scikit-learn LocalOutlierFactor on "
                                        "robust-scaled subject activity profiles."))
    return reg
