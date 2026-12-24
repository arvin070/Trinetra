"""Case-scoped service around the Digital Footprint Fusion Agent.

Runs are versioned and immutable: each run stores its full output, the digest
of the evidence and reviews it consumed, and a delta against the previous
version. Re-running with unchanged inputs returns the existing version, so
fusion is incremental: new evidence or new review decisions produce a new
version whose delta lists what changed. Original evidence is never modified.

Calibration: an investigator may fit a case-scoped Platt calibrator on their
own ACCEPT/REJECT decisions (at least 20, both classes). The latest decision
in ``trinetra_fusion_calibrations`` is in force; withdrawing it returns the
case to uncalibrated belief. The calibration in force is part of a run's
inputs, so fitting or withdrawing one produces a new version.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.agents.base import AgentContext, AgentRegistry
from dfap.trinetra.agents.fusion_agent import DigitalFootprintFusionAgent
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.fusion.calibration import PlattCalibrator
from dfap.trinetra.fusion.core import FUSION_VERSION, delta

REVIEW_LABELS = {"CONFIRMED_BY_REVIEW": 1, "REJECTED_BY_REVIEW": 0}


def default_registry(guard) -> AgentRegistry:
    return AgentRegistry(lambda principal, permission, case_id:
                         guard.policy.require(principal, permission, case_id=case_id))


class FusionService:
    def __init__(self, engine, calibrator=None, registry: AgentRegistry | None = None, parameters=None):
        self.engine, self.guard, self.repository = engine, engine.guard, engine.repository
        self.audit, self.parameters, self.default_calibrator = engine.audit, parameters, calibrator
        apply_migrations(self.repository)
        self.agent = DigitalFootprintFusionAgent(lambda case_id: engine.case_records(case_id), calibrator)
        self.registry = registry or default_registry(self.guard)
        if self.agent.descriptor.agent_id not in {d["agent_id"] for d in self.registry.descriptors()}:
            self.registry.register(self.agent)

    def _db(self):
        return self.repository.connection

    def _reviews(self, case_id) -> dict:
        latest = {}
        for row in self._db().execute("SELECT * FROM trinetra_fusion_reviews WHERE case_id=? ORDER BY at, review_id",
                                      (case_id,)):
            latest[row["correlation_id"]] = dict(row)
        return latest

    def _latest(self, case_id):
        return self._db().execute("SELECT * FROM trinetra_fusion_runs WHERE case_id=? ORDER BY version DESC LIMIT 1",
                                  (case_id,)).fetchone()

    def _calibration_row(self, case_id):
        return self._db().execute("SELECT * FROM trinetra_fusion_calibrations WHERE case_id=? "
                                  "ORDER BY created_at DESC, rowid DESC LIMIT 1", (case_id,)).fetchone()

    def _calibrator(self, case_id) -> PlattCalibrator | None:
        row = self._calibration_row(case_id)
        if row is None:
            return self.default_calibrator
        if row["action"] == "WITHDRAWN":
            return None
        return PlattCalibrator.from_dict(json.loads(row["model"]))

    @staticmethod
    def _render(row, unchanged=False) -> dict:
        output = json.loads(row["output"])
        if sha256_text(row["output"]) != row["output_sha256"]:
            from dfap.trinetra.errors import EvidenceIntegrityError
            raise EvidenceIntegrityError()
        return {"run_id": row["run_id"], "version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "output_sha256": row["output_sha256"],
                "delta": json.loads(row["delta"]), "unchanged": unchanged, **output}

    def run(self, *, credential: str, case_id: str) -> dict:
        return self.run_for(self.guard.require(credential, case_id, READ), case_id)

    def run_for(self, user, case_id: str) -> dict:
        """Run for a principal the caller has already authorized for ``case_id`` (orchestrator use)."""
        with self.repository.lock:
            reviews = self._reviews(case_id)
            context = AgentContext(user.user_id, case_id, is_human=bool(getattr(user, "is_human", False)))
            result = self.registry.invoke(self.agent.descriptor.agent_id, context,
                                          {"reviews": reviews, "parameters": self.parameters,
                                           "calibrator": self._calibrator(case_id)})
            output = result.output
            output["agent"] = {"agent_id": result.agent_id, "agent_version": result.agent_version,
                               "request_id": result.request_id, "claims": len(result.claims),
                               "elapsed_seconds": round(result.elapsed_seconds, 4)}
            with self.repository.transaction():
                latest = self._latest(case_id)
                if (latest and latest["input_digest"] == output["input"]["record_digest"]
                        and latest["review_digest"] == output["input"]["review_digest"]
                        and latest["fusion_version"] == FUSION_VERSION
                        and json.loads(latest["output"])["input"].get("calibration_id")
                        == output["input"]["calibration_id"]):
                    return self._render(latest, unchanged=True)
                previous = json.loads(latest["output"]) if latest else None
                version = (latest["version"] + 1) if latest else 1
                change = {"previous_version": latest["version"] if latest else None, **delta(previous, output)}
                body = canonical_json(output)
                run_id = f"FUS-{uuid.uuid4().hex[:16].upper()}"
                self._db().execute("INSERT INTO trinetra_fusion_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                   (run_id, case_id, version, datetime.now(timezone.utc).isoformat(), user.user_id,
                                    FUSION_VERSION, output["input"]["record_digest"],
                                    output["input"]["review_digest"], body, sha256_text(body),
                                    canonical_json(change)))
                self.audit.log_event("FUSION_RUN_CREATED", "TRINETRAFusionRun", case_id, user.user_id,
                                     {"run_id": run_id, "version": version, "output_sha256": sha256_text(body),
                                      "input_digest": output["input"]["record_digest"]})
                return self._render(self._latest(case_id))

    def get_run(self, *, credential: str, case_id: str, version: int | None = None) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            row = (self._latest(case_id) if version is None else self._db().execute(
                "SELECT * FROM trinetra_fusion_runs WHERE case_id=? AND version=?", (case_id, version)).fetchone())
            if row is None:
                raise NotFound("Fusion run not found")
            return self._render(row)

    def list_runs(self, *, credential: str, case_id: str) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT run_id, version, created_at, created_by, fusion_version, input_digest, "
                                      "review_digest, output_sha256, delta FROM trinetra_fusion_runs "
                                      "WHERE case_id=? ORDER BY version", (case_id,)).fetchall()
        return [{**{k: r[k] for k in r.keys() if k != "delta"}, "delta": json.loads(r["delta"])} for r in rows]

    def review_queue(self, *, credential: str, case_id: str) -> list[dict]:
        run = self.get_run(credential=credential, case_id=case_id)
        wanted = set(run["review_queue"])
        return [c for c in run["correlations"] if c["correlation_id"] in wanted]

    def review(self, *, credential: str, case_id: str, correlation_id: str, decision: str, reason: str) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        if decision not in {"ACCEPT", "REJECT"}:
            raise ValidationFailed("decision must be ACCEPT or REJECT")
        reason = self._reason(reason)
        with self.repository.transaction():
            latest = self._latest(case_id)
            if latest is None:
                raise NotFound("No fusion run exists for this case")
            output = json.loads(latest["output"])
            if correlation_id not in {c["correlation_id"] for c in output["correlations"]}:
                raise NotFound("Correlation not found in the latest fusion run")
            review = {"review_id": f"REV-{uuid.uuid4().hex[:16].upper()}", "case_id": case_id,
                      "correlation_id": correlation_id, "decision": decision, "reason": reason,
                      "reviewer": user.user_id, "at": datetime.now(timezone.utc).isoformat(),
                      "reviewed_run_version": latest["version"]}
            self._db().execute("INSERT INTO trinetra_fusion_reviews VALUES (?,?,?,?,?,?,?,?)", tuple(review.values()))
            self.audit.log_event("FUSION_CORRELATION_REVIEWED", "TRINETRAFusionReview", case_id, user.user_id,
                                 {"review_id": review["review_id"], "correlation_id": correlation_id,
                                  "decision": decision})
        return {**review, "applies_on_next_run": True}

    # --- calibration ---------------------------------------------------------

    def get_calibration(self, *, credential: str, case_id: str) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            row = self._calibration_row(case_id)
            calibrator = self._calibrator(case_id)
        source = "CASE" if row is not None and row["action"] == "FITTED" else (
            "WITHDRAWN" if row is not None else ("SERVICE_DEFAULT" if calibrator else "NONE"))
        return {"case_id": case_id, "in_force": source,
                "calibration": calibrator.describe() if calibrator else {"method": "UNCALIBRATED"},
                "decided_at": row["created_at"] if row else None, "decided_by": row["created_by"] if row else None,
                "reason": row["reason"] if row else None}

    def fit_calibration(self, *, credential: str, case_id: str, reason: str) -> dict:
        """Fit a Platt calibrator on this case's investigator decisions in the latest run."""
        user = self.guard.require_human(credential, case_id, READ)
        reason = self._reason(reason)
        with self.repository.transaction():
            latest = self._latest(case_id)
            if latest is None:
                raise NotFound("No fusion run exists for this case")
            output = json.loads(latest["output"])
            labeled = sorted((c["correlation_id"], c["confidence"]["belief"], REVIEW_LABELS[c["status"]])
                             for c in output["correlations"]
                             if c["status"] in REVIEW_LABELS and (c.get("confidence") or {}).get("belief") is not None)
            source = (f"investigator ACCEPT/REJECT decisions in fusion run v{latest['version']} of {case_id}; "
                      "reviewed correlations are not a random sample, so these metrics are in-sample and "
                      "may be biased")
            fitted = PlattCalibrator.fit([b for _, b, _ in labeled], [y for _, _, y in labeled], source)
            calibration_id = f"CAL-{uuid.uuid4().hex[:16].upper()}"
            fitted = fitted.with_id(calibration_id)
            labels_sha = sha256_text(canonical_json(labeled))
            self._db().execute("INSERT INTO trinetra_fusion_calibrations VALUES (?,?,?,?,?,?,?,?,?)",
                               (calibration_id, case_id, datetime.now(timezone.utc).isoformat(), user.user_id,
                                "FITTED", reason, latest["version"], canonical_json(fitted.to_dict()), labels_sha))
            self.audit.log_event("FUSION_CALIBRATION_FITTED", "TRINETRAFusionCalibration", case_id, user.user_id,
                                 {"calibration_id": calibration_id, "training_pairs": fitted.training_pairs,
                                  "labels_sha256": labels_sha, "run_version": latest["version"]})
        return {"calibration_id": calibration_id, "labels_sha256": labels_sha, "applies_on_next_run": True,
                **fitted.describe()}

    def withdraw_calibration(self, *, credential: str, case_id: str, reason: str) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        reason = self._reason(reason)
        with self.repository.transaction():
            row = self._calibration_row(case_id)
            if row is None or row["action"] != "FITTED":
                raise NotFound("No case calibration is in force")
            calibration_id = f"CAL-{uuid.uuid4().hex[:16].upper()}"
            self._db().execute("INSERT INTO trinetra_fusion_calibrations VALUES (?,?,?,?,?,?,?,?,?)",
                               (calibration_id, case_id, datetime.now(timezone.utc).isoformat(), user.user_id,
                                "WITHDRAWN", reason, None, None, None))
            self.audit.log_event("FUSION_CALIBRATION_WITHDRAWN", "TRINETRAFusionCalibration", case_id, user.user_id,
                                 {"calibration_id": calibration_id, "withdrawn": row["calibration_id"]})
        return {"calibration_id": calibration_id, "withdrawn": row["calibration_id"], "applies_on_next_run": True}

    @staticmethod
    def _reason(reason) -> str:
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValidationFailed("A written reason (1-2000 characters) is required")
        return reason.strip()
