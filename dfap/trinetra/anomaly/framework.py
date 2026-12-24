"""Unified anomaly framework (program Module 08): schemas, policy, detector registry.

Every detector receives the same :class:`DetectionInput` and returns :class:`Detection` objects and a
:class:`DetectorReport`. A detection carries a detector-native score (robust z, IQR distance,
Poisson tail probability, IsolationForest/LOF outlier score), the threshold it crossed, the
algorithm and model version, feature explanations and evidence references. Scores measure how
unusual something is *within this case's evidence*. They are never probabilities of misconduct.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from dfap.trinetra.behaviour.analysis import PROHIBITED as BEHAVIOUR_PROHIBITED
from dfap.trinetra.errors import ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text

ANOMALY_VERSION = "trinetra.anomaly.v1"
POLICY_VERSION = "trinetra.anomaly.policy.v1"
LEVELS = ("EVENT", "PATTERN", "ENTITY_INTERVAL", "ENTITY", "GRAPH")
STATUSES = ("INFERRED", "UNCERTAIN")
REVIEW_DECISIONS = ("ACCEPTED", "REJECTED_FALSE_POSITIVE", "NEEDS_MORE_REVIEW")
INTERPRETATION = ("An anomaly score measures how unusual a record, pattern or relationship is relative to this "
                  "case's own evidence under the stated method. It is not a probability of misconduct, does not "
                  "establish intent or wrongdoing, and does not identify anyone as an offender. Every anomaly "
                  "requires investigator review.")
_EXTRA_PROHIBITED = re.compile(r"\b(fraud|fraudulent|fraudster|launder(ing|er)?|money mule|suspicious person|"
                               r"wrongdoer|culprit|perpetrator|illegal|illicit)\b", re.I)

DEFAULT_POLICY = {
    # Enabled by default after the labeled evaluation (docs/testing/M08_MODEL_EVALUATION.md): ROBUST_MAD
    # (best mean F1 and robust to masking), LOCAL_OUTLIER_FACTOR (recall 0.92 vs 0.33-0.50 for
    # IsolationForest). IQR, ZSCORE, ISOLATION_FOREST and RARE_HOUR (precision ~0.02) stay available.
    "detectors": ["ROBUST_MAD", "TRANSACTION_BURST", "PASS_THROUGH", "DAILY_FREQUENCY", "BEHAVIOUR_DEVIATION",
                  "LOCAL_OUTLIER_FACTOR", "GRAPH_STRUCTURE", "RELATIONSHIP_NOVELTY"],
    # statistical (event values, per subject and feature, log1p scale)
    "min_group_size": 20, "mad_threshold": 4.5, "iqr_k": 3.0, "zscore_threshold": 3.5, "tails": "upper",
    # timing
    "rare_hour_min_events": 40, "rare_hour_max_share": 0.01,
    # bursts and sequences
    "burst_window_minutes": 120, "burst_min_events": 6, "alpha": 0.01,
    "pass_through_window_hours": 24, "pass_through_tolerance": 0.10, "pass_through_min_occurrences": 2,
    # daily frequency with weekday seasonality
    "min_same_weekday_days": 4, "daily_min_excess": 5, "daily_alpha": 0.001,
    # entity-level machine learning
    "min_entities": 15, "min_entity_events": 30, "ml_z_threshold": 3.5, "isolation_forest_estimators": 200,
    "lof_neighbors": 20, "random_state": 42,
    # graph
    "graph_z_threshold": 3.5, "novelty_recent_fraction": 0.25, "novelty_min_new": 5, "novelty_min_established": 3,
    "drift_min_scores": 30, "max_anomalies": 5000,
}
FORBIDDEN_POLICY_KEYS = {"persist_fitted_models", "train_on_case_data", "train_on_feedback", "export_model",
                         "remote_model_endpoint"}
DETECTOR_NAMES = {"ROBUST_MAD", "IQR", "ZSCORE", "RARE_HOUR", "TRANSACTION_BURST", "PASS_THROUGH", "DAILY_FREQUENCY",
                  "BEHAVIOUR_DEVIATION", "ISOLATION_FOREST", "LOCAL_OUTLIER_FACTOR", "GRAPH_STRUCTURE",
                  "RELATIONSHIP_NOVELTY"}


def guard_text(text: str) -> str:
    match = BEHAVIOUR_PROHIBITED.search(text or "") or _EXTRA_PROHIBITED.search(text or "")
    if match:
        raise ValueError(f"Anomaly text may not label people or imply wrongdoing: {match.group(0)!r}")
    return text


def resolve_policy(overrides: dict | None) -> dict:
    overrides = dict(overrides or {})
    bad = FORBIDDEN_POLICY_KEYS & set(overrides)
    if bad:
        raise ValidationFailed(f"Not permitted: {', '.join(sorted(bad))}. Models are fitted transiently per run on "
                               "the case's own evidence and are never persisted, exported or trained on reviews.")
    unknown = set(overrides) - set(DEFAULT_POLICY)
    if unknown:
        raise ValidationFailed(f"Unknown policy keys: {', '.join(sorted(unknown))}")
    policy = {**DEFAULT_POLICY, **overrides}
    if not set(policy["detectors"]) <= DETECTOR_NAMES or not policy["detectors"]:
        raise ValidationFailed(f"detectors must be a non-empty subset of {sorted(DETECTOR_NAMES)}")
    if policy["tails"] not in {"upper", "both"}:
        raise ValidationFailed("tails must be 'upper' or 'both'")
    for key, value in policy.items():
        if key not in {"detectors", "tails"} and (not isinstance(value, (int, float)) or isinstance(value, bool)
                                                   or value <= 0):
            raise ValidationFailed(f"{key} must be a positive number")
    return policy


@dataclass
class DetectionInput:
    case_id: str
    events: dict            # subject -> [event dicts] (dfap.trinetra.anomaly.units)
    labels: dict            # entity id -> (label, type)
    accounts: dict          # account value -> {"in": [...], "out": [...], "owner": entity id}
    day_coverage: dict      # domain -> set(days)
    graph: dict | None      # {"version", "nodes", "edges"} or None
    behaviour: dict | None  # latest M07 output or None
    policy: dict


@dataclass
class Detection:
    detector: str
    level: str
    domain: str
    key: str                # stable key within the detector (anomaly id is derived from it)
    entity_id: str | None
    entity_label: str | None
    statement: str
    score: float
    score_type: str
    threshold: float
    direction: str | None
    features: list          # [{"feature", "value", "reference", "deviation", "unit"}]
    evidence_refs: list
    alternatives: list
    status: str = "INFERRED"
    values: dict = field(default_factory=dict)


@dataclass
class DetectorReport:
    detector: str
    status: str = "RAN"     # RAN | INSUFFICIENT_DATA | NOT_AVAILABLE
    units_scored: int = 0
    insufficient_groups: int = 0
    note: str = ""
    scores: list = field(default_factory=list)  # all scores, for drift monitoring
    training: dict | None = None                 # transient fit fingerprint (ML detectors)


class Detector:
    name = "BASE"
    version = "1"
    kind = "STATISTICAL"       # STATISTICAL | MACHINE_LEARNING | TEMPORAL | SEQUENCE | GRAPH
    domains = ()
    description = ""
    config_keys = ()

    def config(self, policy) -> dict:
        return {k: policy[k] for k in self.config_keys}

    def model_record(self, policy) -> dict:
        cfg = self.config(policy)
        body = {"detector": self.name, "version": self.version, "kind": self.kind, "config": cfg,
                "anomaly_version": ANOMALY_VERSION}
        return {**body, "model_id": f"MDL-{sha256_text(canonical_json(body))[:20].upper()}",
                "training_scope": "TRANSIENT_PER_RUN_UNSUPERVISED" if self.kind == "MACHINE_LEARNING"
                else "NONE_RULE_OR_STATISTIC", "description": self.description}

    def detect(self, data: DetectionInput) -> tuple[list[Detection], DetectorReport]:
        raise NotImplementedError


class DetectorRegistry:
    def __init__(self):
        self._detectors: dict[str, Detector] = {}

    def register(self, detector: Detector) -> Detector:
        if detector.name in self._detectors:
            raise ValueError(f"Detector already registered: {detector.name}")
        self._detectors[detector.name] = detector
        return detector

    def get(self, name: str) -> Detector:
        return self._detectors[name]

    def names(self) -> list[str]:
        return sorted(self._detectors)

    def describe(self, policy) -> list[dict]:
        return [self._detectors[n].model_record(policy) for n in self.names()]
