"""Module 07 Behaviour Analysis Agent: features, baselines, changes, missing data, collection changes,
periodicity, sequences, explainability, prohibited inference, incremental runs, orchestration, API.

All data is synthetic (dfap.trinetra.behaviour.synthetic).
"""
from __future__ import annotations

import sqlite3
from collections import Counter

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.behaviour import analysis as BA
from dfap.trinetra.behaviour.evaluation import run as evaluate_run
from dfap.trinetra.behaviour.service import BehaviourService
from dfap.trinetra.behaviour.synthetic import generate
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.resolution.service import EntityResolutionService
from tests.trinetra_fixtures import CASE, OTHER_CASE, TOKEN, Harness


def _case(tmp_path, **scenario):
    files, meta = generate(seed=scenario.pop("seed", 3), **scenario)
    h = Harness(tmp_path)
    for name, raw in files.items():
        h.ingest(name, raw)
    er = EntityResolutionService(h.engine)
    er.resolve(credential=TOKEN, case_id=CASE)
    service = BehaviourService(h.engine)
    service.run(credential=TOKEN, case_id=CASE)
    truth = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id") for r in h.engine.case_records(CASE, True)}
    return h, er, service, meta, truth


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    h, er, service, meta, truth = _case(tmp_path_factory.mktemp("clean"))
    yield h, er, service, meta, truth
    h.close()


def _scenario_of(f, meta, truth):
    pid = Counter(truth.get(r["record_id"]) for r in f["evidence_refs"]).most_common(1)[0][0]
    return meta["truth"].get(pid)


# --------------------------------------------------------------------------- features and baselines
def test_features_are_evidence_backed_and_coverage_aware(clean):
    h, _, service, _, _ = clean
    out = service.output_internal(CASE)
    stored = {r["record_id"]: r["provenance"]["row_sha256"] for r in h.engine.case_records(CASE, True)}
    subject = max(out["entities"].values(), key=lambda e: e["temporal_profile"]["events"])
    feats = service.features(credential=TOKEN, case_id=CASE, entity_id=subject["entity_id"])["features"]
    assert {"calls", "distinct_call_counterparts", "mean_call_duration_seconds"} <= set(feats)
    for cell in feats["calls"]:
        assert all(r in stored for r in cell["record_ids"])
        assert cell["observations"] >= len(cell["record_ids"])
    assert "Hours are UTC" in subject["temporal_profile"]["note"]
    assert sum(subject["temporal_profile"]["hour_histogram_utc"]) == subject["temporal_profile"]["events"]


def test_baselines_report_insufficient_data_instead_of_inventing(clean):
    _, _, service, meta, truth = clean
    out = service.output_internal(CASE)
    statuses = Counter(b["status"] for b in out["baselines"])
    assert statuses["ESTABLISHED"] > 0 and statuses["INSUFFICIENT_DATA"] > 0
    for b in out["baselines"]:
        if b["status"] == "INSUFFICIENT_DATA":
            assert b["reason"] and "median" not in b
        else:
            assert {"n", "median", "mad", "mean", "stdev", "q25", "q75"} <= set(b) and b["n"] >= 4
            assert b["baseline_id"].startswith("BEH-") and b["policy_version"] == BA.POLICY_VERSION
    sparse_ids = {e for e, s in meta["truth"].items() if s == "SPARSE"}
    sparse_entities = {f["entity_id"] for f in out["findings"]
                       if Counter(truth.get(r["record_id"]) for r in f["evidence_refs"]).most_common(1)[0][0]
                       in sparse_ids}
    assert not sparse_entities  # nothing is concluded about the sparse subject


def test_value_features_are_not_tested_per_interval():
    base = BA.baseline([(f"W{i}", float(v)) for i, v in enumerate([100, 120, 90, 110, 105, 95, 115, 100])],
                       BA.DEFAULTS)
    assert BA.deviations("amount_total:INR", [(f"W{i}", 100.0) for i in range(8)] + [("W9", 10_000.0)],
                         base, BA.DEFAULTS, is_count=False) == []
    assert "NOT_APPLICABLE" in base["deviation_test"]


# --------------------------------------------------------------------------- change detection
def test_true_changes_detected_and_stable_subjects_mostly_quiet(clean):
    _, _, service, meta, truth = clean
    out = service.output_internal(CASE)
    flagged = {}
    for f in out["findings"]:
        if f["kind"] in {"ACTIVITY_CHANGE", "BASELINE_DEVIATION"} and f["status"] == "INFERRED":
            flagged.setdefault(_scenario_of(f, meta, truth), set()).add(f["entity_id"])
    assert len(flagged.get("CHANGE", ())) == 3 and len(flagged.get("DROP", ())) == 2
    assert not flagged.get("STABLE")  # seed 3: no inferred change for any of the 12 stable subjects
    change = next(f for f in out["findings"] if f["kind"] == "ACTIVITY_CHANGE" and f["values"]["feature"] == "calls")
    assert change["values"]["p_adjusted"] < 0.01 and change["values"]["candidates_tested"] > 1
    assert change["values"]["split_interval"] >= "2026-W10"


def test_missing_evidence_is_not_read_as_a_decrease(tmp_path):
    h, _, service, meta, truth = _case(tmp_path, seed=3, gap_weeks=(5, 6))
    out = service.output_internal(CASE)
    cdr_weeks = out["coverage"]["CDR"]
    assert "2026-W06" not in cdr_weeks and "2026-W07" not in cdr_weeks  # gap weeks are missing, not zero
    stable_decreases = [f for f in out["findings"] if _scenario_of(f, meta, truth) == "STABLE"
                        and f["kind"] in {"ACTIVITY_CHANGE", "BASELINE_DEVIATION"} and f["status"] == "INFERRED"
                        and f["values"].get("direction") == "DECREASE"]
    assert not stable_decreases
    h.close()


def test_collection_change_is_reported_as_uncertain(tmp_path):
    h, _, service, meta, truth = _case(tmp_path, seed=3, second_operator_week=9)
    out = service.output_internal(CASE)
    stable = [f for f in out["findings"] if _scenario_of(f, meta, truth) == "STABLE"
              and f["kind"] in {"ACTIVITY_CHANGE", "BASELINE_DEVIATION"}]
    assert stable and all(f["status"] == "UNCERTAIN" for f in stable)
    assert all("collection" in f["alternative_explanations"][0] for f in stable)
    h.close()


# --------------------------------------------------------------------------- patterns
def test_periodicity_and_recurring_sequences(clean):
    _, _, service, meta, truth = clean
    out = service.output_internal(CASE)
    periodic = [f for f in out["findings"] if f["kind"] == "PERIODIC_ACTIVITY"]
    assert any(f["values"]["kind"] == "HOUR_OF_DAY_CONCENTRATION" and f["uncertainty"]["chi_square_p"] < 0.001
               for f in periodic)
    sequences = [f for f in out["findings"] if f["kind"] == "RECURRING_SEQUENCE"]
    assert sequences and {_scenario_of(f, meta, truth) for f in sequences} == {"SEQUENCE"}
    seq = sequences[0]
    assert seq["values"]["first"]["domain"] == "CDR" and seq["values"]["then"]["domain"] == "FINANCIAL"
    assert seq["uncertainty"]["binomial_p"] < 0.01
    assert any("Temporal order only" in a for a in seq["alternative_explanations"])


# --------------------------------------------------------------------------- explainability and safeguards
def test_findings_are_explainable_and_evidence_backed(clean):
    h, _, service, _, _ = clean
    out = service.output_internal(CASE)
    stored = {r["record_id"]: r["provenance"]["row_sha256"] for r in h.engine.case_records(CASE, True)}
    assert out["findings"]
    for f in out["findings"]:
        assert f["statement"] and f["method"] and f["values"] and f["alternative_explanations"]
        assert f["evidence_refs"] and all(stored[r["record_id"]] == r["row_sha256"] for r in f["evidence_refs"])
        assert f["status"] in {"INFERRED", "UNCERTAIN"} and "not assessments of character" in f["interpretation"]
        text = " ".join([f["statement"], *f["alternative_explanations"]])
        assert not BA.PROHIBITED.search(text)


@pytest.mark.parametrize("text", ["subject appears dangerous", "likely criminal pattern", "religion inferred",
                                  "personality type", "risk of offending"])
def test_prohibited_inference_is_rejected(text):
    with pytest.raises(ValueError, match="profiling or protected-trait"):
        BA.guard_text(text)


def test_incremental_runs_reuse_unchanged_subjects(tmp_path):
    h, er, service, _, _ = _case(tmp_path, seed=5)
    again = service.run(credential=TOKEN, case_id=CASE)
    assert again["unchanged"] and again["version"] == 1
    h.ingest("extra.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                          b"2026-02-02T10:00:00Z,+15550000042,+15558000001,30,Kiran Test\n"
                          b"2026-02-09T10:00:00Z,+15550000042,+15558000001,30,Kiran Test\n")
    er.resolve(credential=TOKEN, case_id=CASE)
    v2 = service.run(credential=TOKEN, case_id=CASE)
    assert v2["version"] == 2 and v2["summary"]["subjects_reused"] > 0
    assert v2["summary"]["subjects_recomputed"] < v2["summary"]["subjects"]
    assert service.summary(credential=TOKEN, case_id=CASE, version=1)["version"] == 1  # previous result kept
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_behaviour_runs SET output='{}'")
    user = h.auth.authenticate(TOKEN)
    with pytest.raises(ValidationFailed, match="no longer the latest"):
        service.run_for(user, CASE, expected_er_version=1)
    h.close()


def test_requires_entity_resolution_and_case_access(tmp_path):
    h = Harness(tmp_path)
    service = BehaviourService(h.engine)
    with pytest.raises(NotFound, match="resolve entities first"):
        service.run(credential=TOKEN, case_id=CASE)
    with pytest.raises(AuthorizationDenied):
        service.run(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthenticationRequired):
        service.summary(credential="forged", case_id=CASE)
    h.close()


# --------------------------------------------------------------------------- orchestration, API, evaluation
def test_orchestration_integration(tmp_path):
    from dfap.trinetra.fusion.service import FusionService
    from dfap.trinetra.orchestration import build_orchestration
    from tests.test_trinetra_orchestration import SETTLED, wait

    files, _ = generate(seed=3)
    h = Harness(tmp_path)
    for name, raw in files.items():
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings)
    try:
        assert orc.catalog.describe("A09-BEHAVIOUR-ANALYSIS")["status"]["state"] == "AVAILABLE"
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "M07 integration"})["workflow_id"], states=SETTLED,
            timeout=60)
        tasks = {t["step_id"]: t for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
        assert tasks["behaviour_analysis"]["state"] == "COMPLETED"
        assert tasks["behaviour_analysis"]["started_at"] >= tasks["link_analysis"]["finished_at"]
        assert tasks["anomaly_detection"]["state"] == "COMPLETED"  # implemented in Module 08
        assert tasks["timeline_reconstruction"]["state"] == "COMPLETED"  # implemented in Module 09
        assert tasks["findings_verification"]["state"] == "COMPLETED"   # Module 11
        assert tasks["forensic_reporting"]["state"] == "WAITING_FOR_APPROVAL"   # Module 12: report drafted
        out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["behaviour_analysis"]
        assert out["artifacts"]["behaviour_version"] == 1 and out["artifacts"]["graph_version"] == 1
        assert out["findings"] and all(f["evidence_refs"] and f["confidence"]["method"] for f in out["findings"])
        events = [e["event_type"] for e in orc.engine.list_events(credential=TOKEN, workflow_id=wf["workflow_id"],
                                                                   limit=500)]
        assert "BEHAVIOUR_ANALYSIS_COMPLETED" in events
        assert "BEHAVIOUR_ANALYSIS" in orc.context.snapshot(CASE)["context"]["agent_outputs"]
    finally:
        orc.close()
        h.close()


def test_api_routes(clean):
    h, _, service, _, _ = clean
    client = TestClient(create_app(engine=h.engine, behaviour=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/behaviour"
    assert client.get(base).status_code == 401
    assert client.get(base, headers=auth).json()["version"] == 1
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/behaviour", headers=auth).status_code == 403
    subjects = client.get(f"{base}/subjects?limit=3", headers=auth).json()
    eid = subjects["items"][0]["entity_id"]
    assert client.get(f"{base}/subjects/{eid}", headers=auth).json()["baselines"]
    assert client.get(f"{base}/subjects/{eid}/features?feature=calls", headers=auth).json()["features"]["calls"]
    viz = client.get(f"{base}/subjects/{eid}/activity", headers=auth).json()
    assert viz["series"]["calls"][0].keys() == {"x", "y"} and len(viz["hour_histogram_utc"]) == 24
    findings = client.get(f"{base}/findings?kind=ACTIVITY_CHANGE", headers=auth).json()
    assert findings["total"] >= 1
    fid = findings["items"][0]["finding_id"]
    assert client.get(f"{base}/findings/{fid}", headers=auth).json()["finding_id"] == fid
    assert client.get(f"{base}/findings/BEH-NOPE", headers=auth).status_code == 404
    assert client.get(f"{base}/findings?limit=9999", headers=auth).status_code == 422
    assert client.post(f"{base}/run", headers=auth, json={"interval": "year"}).status_code == 422
    assert client.get(f"{base}/versions", headers=auth).json()[0]["version"] == 1


def test_labeled_evaluation_targets():
    result = evaluate_run(seed=7)
    assert result["detection_rate"] == 1.0 and result["false_positive_rate"] <= 0.1
    assert result["sequence_found_for"] == ["SEQUENCE"]
