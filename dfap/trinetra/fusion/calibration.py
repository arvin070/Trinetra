"""Platt calibration of correlation belief against labeled pairs.

Without a fitted calibrator TRINETRA reports belief as Dempster-Shafer
evidence mass and says so (``UNCALIBRATED``). A calibrator is fitted either on
labeled synthetic ground truth (``dfap.trinetra.fusion.evaluation``) or on an
investigator's ACCEPT/REJECT decisions for one case
(``FusionService.fit_calibration``). Its training size, label source, Brier
score and expected calibration error are reported with every calibrated
value, so the claim can be checked. The accept/candidate/reject decision rule
keeps using belief; calibration adds a probability, it never silently changes
which correlations are accepted.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from dfap.trinetra.errors import ValidationFailed

MIN_PAIRS = 20


def brier(probabilities: list[float], labels: list[int]) -> float:
    return sum((p - y) ** 2 for p, y in zip(probabilities, labels)) / len(labels) if labels else 0.0


def expected_calibration_error(probabilities: list[float], labels: list[int], bins: int = 10) -> float:
    """Equal-width ECE: sum over bins of |mean confidence - observed frequency| weighted by bin size."""
    if not labels:
        return 0.0
    buckets: dict[int, list[tuple[float, int]]] = {}
    for p, y in zip(probabilities, labels):
        buckets.setdefault(min(int(p * bins), bins - 1), []).append((p, y))
    total = len(labels)
    return sum(len(b) / total * abs(sum(p for p, _ in b) / len(b) - sum(y for _, y in b) / len(b))
               for b in buckets.values())


@dataclass(frozen=True)
class PlattCalibrator:
    """Sigmoid map from belief to probability: p = 1 / (1 + exp(-(a*belief + b)))."""

    a: float
    b: float
    training_pairs: int
    positives: int
    brier_uncalibrated: float
    brier_calibrated: float
    label_source: str
    ece_uncalibrated: float = 0.0
    ece_calibrated: float = 0.0
    in_sample: bool = True
    calibration_id: str | None = None
    version: str = "trinetra.calibration.platt.v1"

    def probability(self, belief: float) -> float:
        z = self.a * belief + self.b
        if z < -700:
            return 0.0
        if z > 700:
            return 1.0
        return 1 / (1 + math.exp(-z))

    def describe(self) -> dict:
        return {"method": self.version, "calibration_id": self.calibration_id,
                "training_pairs": self.training_pairs, "positives": self.positives,
                "brier_uncalibrated": round(self.brier_uncalibrated, 4),
                "brier_calibrated": round(self.brier_calibrated, 4),
                "ece_uncalibrated": round(self.ece_uncalibrated, 4), "ece_calibrated": round(self.ece_calibrated, 4),
                "metrics_in_sample": self.in_sample, "label_source": self.label_source}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "PlattCalibrator":
        return cls(**data)

    def with_id(self, calibration_id: str) -> "PlattCalibrator":
        return PlattCalibrator(**{**asdict(self), "calibration_id": calibration_id})

    @classmethod
    def fit(cls, beliefs: list[float], labels: list[int], label_source: str) -> "PlattCalibrator":
        if len(beliefs) != len(labels) or len(beliefs) < MIN_PAIRS:
            raise ValidationFailed(f"Calibration needs at least {MIN_PAIRS} labeled pairs")
        if any(y not in (0, 1) for y in labels) or any(not 0 <= b <= 1 for b in beliefs):
            raise ValidationFailed("Calibration labels must be 0/1 and beliefs within [0, 1]")
        positives = sum(labels)
        if positives == 0 or positives == len(labels):
            raise ValidationFailed("Calibration needs both positive and negative labels")
        a, b = _platt_newton(beliefs, labels)
        draft = cls(a, b, len(labels), positives, 0.0, 0.0, label_source)
        calibrated = [draft.probability(x) for x in beliefs]
        return cls(a, b, len(labels), positives, brier(beliefs, labels), brier(calibrated, labels), label_source,
                   expected_calibration_error(beliefs, labels), expected_calibration_error(calibrated, labels))

    def evaluate(self, beliefs: list[float], labels: list[int]) -> dict:
        """Out-of-sample check on pairs the calibrator was not fitted on."""
        calibrated = [self.probability(x) for x in beliefs]
        return {"pairs": len(labels), "positives": sum(labels),
                "brier_uncalibrated": round(brier(beliefs, labels), 4),
                "brier_calibrated": round(brier(calibrated, labels), 4),
                "ece_uncalibrated": round(expected_calibration_error(beliefs, labels), 4),
                "ece_calibrated": round(expected_calibration_error(calibrated, labels), 4)}


def _platt_newton(scores: list[float], labels: list[int], iterations: int = 100) -> tuple[float, float]:
    """Platt (1999) sigmoid fit with smoothed targets, solved by damped Newton steps.

    The smoothed targets t+ = (N+ + 1)/(N+ + 2) and t- = 1/(N- + 2) keep the
    fit finite even when the labels are perfectly separable.
    """
    positives = sum(labels)
    negatives = len(labels) - positives
    hi, lo = (positives + 1) / (positives + 2), 1 / (negatives + 2)
    targets = [hi if y else lo for y in labels]
    a, b = 1.0, math.log((negatives + 1) / (positives + 1)) * -1

    def loss(a_, b_):
        total = 0.0
        for x, t in zip(scores, targets):
            z = a_ * x + b_
            total += (math.log1p(math.exp(z)) if z < 30 else z) - t * z
        return total

    current = loss(a, b)
    for _ in range(iterations):
        ga = gb = haa = hab = hbb = 0.0
        for x, t in zip(scores, targets):
            z = a * x + b
            p = 1 / (1 + math.exp(-z)) if z > -700 else 0.0
            d, w = p - t, max(p * (1 - p), 1e-12)
            ga, gb = ga + d * x, gb + d
            haa, hab, hbb = haa + w * x * x, hab + w * x, hbb + w
        haa, hbb = haa + 1e-12, hbb + 1e-12
        det = haa * hbb - hab * hab
        if abs(ga) < 1e-9 and abs(gb) < 1e-9:
            break
        if det <= 0:
            da, db = ga / haa, gb / hbb
        else:
            da, db = (hbb * ga - hab * gb) / det, (haa * gb - hab * ga) / det
        step = 1.0
        while step > 1e-8:
            na, nb = a - step * da, b - step * db
            value = loss(na, nb)
            if value <= current:
                break
            step /= 2
        else:
            break
        if abs(current - value) < 1e-12:
            a, b, current = na, nb, value
            break
        a, b, current = na, nb, value
    return a, b


def apply_calibration(fusion_output: dict, calibrator: PlattCalibrator | None) -> dict:
    for c in fusion_output["correlations"]:
        conf = c.get("confidence") or {}
        if conf.get("belief") is None:
            continue
        if calibrator is None:
            conf["calibration"] = "UNCALIBRATED"
            conf["calibrated_probability"] = None
        else:
            conf["calibration"] = calibrator.version
            conf["calibrated_probability"] = round(calibrator.probability(conf["belief"]), 4)
    fusion_output["calibration"] = calibrator.describe() if calibrator else {"method": "UNCALIBRATED"}
    fusion_output["input"]["calibration_id"] = calibrator.calibration_id if calibrator else None
    return fusion_output
