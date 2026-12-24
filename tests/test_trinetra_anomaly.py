"""Module 08 Anomaly Detection Agent: framework and policy, statistical, temporal, sequence, ML and graph
detectors, explainability, investigator review, model management and drift, incremental runs, case
isolation, orchestration, API and the labeled evaluation targets.

All data is synthetic (dfap.trinetra.anomaly.synthetic): fabricated identifiers, injected anomalies.
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.anomaly import framework as F
from dfap.trinetra.anomaly.detectors import (BurstDetector, DailyFrequencyDetector, ProfileOutlierDetector,
                                             ValueOutlierDetector, default_registry, robust_z_all)
from dfap.trinetra.anomaly.evaluation import evaluate, prepare
from dfap.trinetra.anomaly.service import AnomalyService
from dfap.trinetra.anomaly.synthetic import generate
from dfap.trinetra.api import create_app
from dfap.trinetra.behaviour.service import BehaviourService
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.graph.service import GraphService
from dfap.trinetra.resolution.service import EntityResolutionService
from tests.trinetra_fixtures import CASE, OTHER_CASE, TOKEN, Harness


def _pipeline(h, files):
    for name, raw in files.items():
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    fusion.run(credential=TOKEN, case_id=CASE)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    er.resolve(credential=TOKEN, case_id=CASE)
    graph = GraphService(h.engine)
    graph.build(credential=TOKEN, case_id=CASE)
    BehaviourService(h.engine).run(credential=TOKEN, case_id=CASE)
    return fusion, er, graph


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    h = Harness(tmp_path_factory.mktemp("anomaly"))
    files, meta = generate(seed=1)
    fusion, er, graph = _pipeline(h, files)
    service = AnomalyService(h.engine, graph=graph)
    service.run(credential=TOKEN, case_id=CASE)
    label = {r["record_id"]: r["raw_fields"].get("synthetic_label", "") for r in h.engine.case_records(CASE, True)}
    yield h, service, meta, label, (fusion, er, graph)
    h.close()


def _labels(a, label):
    return {label.get(r["record_id"]) for r in a["evidence_refs"]} - {"", None}


# --------------------------------------------------------------------------- framework and policy
def test_registry_policy_and_model_records():
    reg = default_registry()
    assert set(reg.names()) == F.DETECTOR_NAMES
    p = F.resolve_policy({})
    rec = reg.get("ROBUST_MAD").model_record(p)
    assert rec == reg.get("ROBUST_MAD").model_record(F.resolve_policy({}))  # deterministic id
    assert rec["model_id"] != reg.get("ROBUST_MAD").model_record(F.resolve_policy({"mad_threshold": 5}))["model_id"]
    assert reg.get("ISOLATION_FOREST").model_record(p)["training_scope"] == "TRANSIENT_PER_RUN_UNSUPERVISED"
    for bad in ({"train_on_feedback": True}, {"persist_fitted_models": True}, {"unknown": 1},
                {"mad_threshold": -1}, {"detectors": ["NOPE"]}, {"tails": "lower"}):
        with pytest.raises(ValidationFailed):
            F.resolve_policy(bad)
    with pytest.raises(ValueError):
        reg.register(ValueOutlierDetector("ROBUST_MAD", "MAD", "duplicate"))


def test_robust_z_handles_tied_values():
    z = robust_z_all([19] * 18 + [16, 18, 20, 25, 29, 33, 77])
    assert z[-1] > 5 and abs(z[0]) < 1e-9  # MAD is 0; the mean-absolute-deviation fallback still separates 77


# --------------------------------------------------------------------------- statistical, per-subject scale
def _events(subject, values, feature="amount:INR", start_day=1):
    return [{"record_id": f"R-{subject}-{i}", "ref": {"case_id": CASE, "evidence_id": "E", "record_id":
             f"R-{subject}-{i}", "row_sha256": "x"}, "domain": "FINANCIAL", "at": f"2026-01-{start_day:02d}T10:00:00Z",
             "ts": 1_767_000_000 + i * 86_400, "hour": 10, "weekday": i % 7, "day": f"2026-02-{1 + i % 28:02d}",
             "values": {feature: v}, "currency": "INR", "counterparts": []} for i, v in enumerate(values)]


def _input(events, **policy):
    return F.DetectionInput(CASE, events, {k: (k, "PERSON") for k in events}, {}, {}, None, None,
                            F.resolve_policy(policy))


def test_value_outliers_use_each_subjects_own_scale():
    import random
    rng = random.Random(4)
    small = [round(rng.lognormvariate(5, 0.4), 2) for _ in range(40)]           # ~150 INR
    large = [round(rng.lognormvariate(10, 0.4), 2) for _ in range(40)]          # ~22,000 INR: ordinary for them
    found, rep = ValueOutlierDetector("ROBUST_MAD", "MAD", "").detect(
        _input({"S": _events("S", small + [150 * 30]), "L": _events("L", large)}))
    assert [d.evidence_refs[0]["record_id"] for d in found] == ["R-S-40"]       # the heavy user is not flagged
    assert found[0].features[0]["reference_kind"] == "subject median" and found[0].score >= 4.5
    found, rep = ValueOutlierDetector("ROBUST_MAD", "MAD", "").detect(_input({"T": _events("T", small[:10] + [9e6])}))
    assert found == [] and rep.insufficient_groups == 1                         # too few records: not scored


def test_value_detectors_find_injected_values(case):
    h, service, _, label, _ = case
    out = service.output_internal(CASE)
    mad = [a for a in out["anomalies"] if a["detector"] == "ROBUST_MAD"]
    hit = [a for a in mad if _labels(a, label) & {"EXTREME_AMOUNT", "LONG_CALL", "LARGE_UPLOAD"}]
    assert len(hit) >= 8 and len(hit) / len(mad) >= 0.75
    a = hit[0]
    assert a["score_type"] == "ROBUST_Z" and a["score_is_probability"] is False and a["score"] >= a["threshold"]
    assert a["features"][0]["reference"] > 0 and a["domain"] in {"FINANCIAL", "CDR", "IPDR"}


# --------------------------------------------------------------------------- temporal and sequence
def test_burst_pass_through_and_daily_frequency(case):
    _, service, _, label, _ = case
    out = service.output_internal(CASE)
    by = {}
    for a in out["anomalies"]:
        by.setdefault(a["detector"], []).append(a)
    assert {"BURST"} == set().union(*(_labels(a, label) for a in by["TRANSACTION_BURST"]))
    assert len(by["TRANSACTION_BURST"]) == 2 and by["TRANSACTION_BURST"][0]["values"]["p_adjusted"] < 0.01
    assert len(by["PASS_THROUGH"]) == 2 and all("PASS_THROUGH" in _labels(a, label) for a in by["PASS_THROUGH"])
    assert any("amount and time only" in x for x in by["PASS_THROUGH"][0]["alternative_explanations"])
    spikes = [a for a in by["DAILY_FREQUENCY"] if _labels(a, label) & {"SPIKE", "BURST"}]
    assert len(spikes) >= 3 and spikes[0]["features"][0]["reference_kind"] == "same-weekday median"


def test_daily_frequency_ignores_days_without_evidence():
    events = {"S": [e for e in _events("S", [1.0] * 56) for e in [e]]}
    for i, e in enumerate(events["S"]):
        e["domain"], e["day"] = "CDR", f"2026-02-{1 + i % 28:02d}"
    covered = {f"2026-02-{d:02d}" for d in range(1, 29)}
    data = _input(events)
    data.day_coverage = {"CDR": covered | {f"2026-03-{d:02d}" for d in range(1, 15)}}  # March covered, no events
    found, rep = DailyFrequencyDetector().detect(data)
    assert found == [] and rep.units_scored > 0
    data.day_coverage = {"CDR": {"2026-02-01"}}
    assert DailyFrequencyDetector().detect(data)[1].insufficient_groups == 1


def test_burst_requires_history():
    found, rep = BurstDetector().detect(_input({"S": _events("S", [10.0] * 5)}))
    assert found == [] and rep.insufficient_groups == 1


# --------------------------------------------------------------------------- ML and graph
def test_machine_learning_detectors_are_transient_and_abstain(case):
    _, service, meta, _, _ = case
    out = service.output_internal(CASE)
    for name in ("ISOLATION_FOREST", "LOCAL_OUTLIER_FACTOR"):
        info = out["detectors"].get(name)
        if info is None:
            continue
        assert info["training"]["scope"] == "TRANSIENT_PER_RUN_UNSUPERVISED" and info["training"]["persisted"] is False
    hub = {n.lower() for n, labs in meta["subjects"].items() if "HUB" in labs}
    ml = [a for a in out["anomalies"] if a["kind"] == "MACHINE_LEARNING"]
    assert ml and {a["entity_label"].lower() for a in ml} & hub
    assert all(len(a["features"]) == 3 and "case median" in a["statement"] for a in ml)
    few = {f"S{i}": _events(f"S{i}", [1.0] * 40) for i in range(5)}
    found, rep = ProfileOutlierDetector("ISOLATION_FOREST", "IF", "").detect(_input(few))
    assert found == [] and rep.status == "INSUFFICIENT_DATA"


def test_graph_detectors_explain_without_inferring_wrongdoing(case):
    _, service, meta, _, _ = case
    out = service.output_internal(CASE)
    hubs = {n.lower() for n, labs in meta["subjects"].items() if "HUB" in labs}
    novel = {n.lower() for n, labs in meta["subjects"].items() if "NOVEL" in labs}
    structure = [a for a in out["anomalies"] if a["detector"] == "GRAPH_STRUCTURE"]
    assert {a["entity_label"].lower() for a in structure} == hubs
    assert all("not evidence of wrongdoing" in a["alternative_explanations"][0] for a in structure)
    assert all(a["values"]["graph_version"] == 1 and a["evidence_refs"] for a in structure)
    nov = [a for a in out["anomalies"] if a["detector"] == "RELATIONSHIP_NOVELTY"]
    assert novel <= {a["entity_label"].lower() for a in nov}


# --------------------------------------------------------------------------- explainability and safeguards
def test_every_anomaly_is_explained_and_evidence_backed(case):
    h, service, _, _, _ = case
    out = service.output_internal(CASE)
    stored = {r["record_id"]: r["provenance"]["row_sha256"] for r in h.engine.case_records(CASE, True)}
    models = {m["model_id"]: m for m in out["models"]}
    assert out["anomalies"]
    for a in out["anomalies"]:
        assert a["evidence_refs"] and all(stored[r["record_id"]] == r["row_sha256"] for r in a["evidence_refs"])
        assert a["model_id"] in models and models[a["model_id"]]["detector"] == a["detector"]
        assert a["score_is_probability"] is False and "not a probability of misconduct" in a["interpretation"]
        assert a["features"] and a["alternative_explanations"] and a["detector_version"]
        F.guard_text(" ".join([a["statement"], *a["alternative_explanations"]]))
    assert set(out["detectors"]) == set(F.DEFAULT_POLICY["detectors"]) and "RARE_HOUR" not in out["detectors"]
    assert all(v["status"] == "RAN" for v in out["detectors"].values())


@pytest.mark.parametrize("text", ["likely fraud", "a money mule account", "criminal network", "laundering pattern",
                                  "the perpetrator"])
def test_labelling_language_is_rejected(text):
    with pytest.raises(ValueError, match="may not label"):
        F.guard_text(text)


# --------------------------------------------------------------------------- review
def test_investigator_review_queue_and_false_positive_tracking(case):
    h, service, _, _, _ = case
    queue = service.review_queue(credential=TOKEN, case_id=CASE, limit=500)
    first, second, third = queue["items"][:3]
    assert queue["items"] == sorted(queue["items"], key=lambda a: (-a["severity_ratio"], a["anomaly_id"]))
    service.review(credential=TOKEN, case_id=CASE, anomaly_id=first["anomaly_id"], decision="ACCEPTED",
                   reason="Confirmed against the source statement")
    service.review(credential=TOKEN, case_id=CASE, anomaly_id=second["anomaly_id"],
                   decision="REJECTED_FALSE_POSITIVE", reason="Known scheduled backup")
    service.review(credential=TOKEN, case_id=CASE, anomaly_id=third["anomaly_id"], decision="NEEDS_MORE_REVIEW",
                   reason="Need the bank's statement")
    after = service.review_queue(credential=TOKEN, case_id=CASE, limit=500)
    ids = {a["anomaly_id"] for a in after["items"]}
    assert after["total"] == queue["total"] - 2 and third["anomaly_id"] in ids and first["anomaly_id"] not in ids
    fb = service.feedback_summary(credential=TOKEN, case_id=CASE)["by_detector"]
    assert sum(v["REJECTED_FALSE_POSITIVE"] for v in fb.values()) == 1
    assert fb[second["detector"]]["reviewed_false_positive_rate"] is not None
    service.review(credential=TOKEN, case_id=CASE, anomaly_id=second["anomaly_id"], decision="ACCEPTED",
                   reason="Backup schedule did not cover this upload")
    history = service.review_history(credential=TOKEN, case_id=CASE, anomaly_id=second["anomaly_id"])
    assert [r["decision"] for r in history] == ["REJECTED_FALSE_POSITIVE", "ACCEPTED"]
    listed = service.anomalies(credential=TOKEN, case_id=CASE, review_status="ACCEPTED", limit=500)
    assert {first["anomaly_id"], second["anomaly_id"]} <= {a["anomaly_id"] for a in listed["items"]}
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_anomaly_reviews SET decision='ACCEPTED'")
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("DELETE FROM trinetra_anomaly_reviews")
    for bad in ({"decision": "GUILTY", "reason": "nope nope"}, {"decision": "ACCEPTED", "reason": "x"}):
        with pytest.raises(ValidationFailed):
            service.review(credential=TOKEN, case_id=CASE, anomaly_id=first["anomaly_id"], **bad)
    with pytest.raises(NotFound):
        service.review(credential=TOKEN, case_id=CASE, anomaly_id="ANM-NOPE", decision="ACCEPTED", reason="valid reason")
    h.auth._users["inv-001"].is_human = False
    try:
        with pytest.raises(AuthorizationDenied, match="Human reviewer"):
            service.review(credential=TOKEN, case_id=CASE, anomaly_id=first["anomaly_id"], decision="ACCEPTED",
                           reason="automated attempt")
    finally:
        h.auth._users["inv-001"].is_human = True


# --------------------------------------------------------------------------- versions, incremental, drift, models
def test_incremental_versions_reviews_carry_over_and_drift(tmp_path):
    h = Harness(tmp_path)
    files, _ = generate(seed=2)
    fusion, er, graph = _pipeline(h, files)
    service = AnomalyService(h.engine, graph=graph)
    v1 = service.run(credential=TOKEN, case_id=CASE)
    assert v1["version"] == 1 and service.run(credential=TOKEN, case_id=CASE)["unchanged"]
    target = service.anomalies(credential=TOKEN, case_id=CASE, detector="ROBUST_MAD")["items"][0]
    service.review(credential=TOKEN, case_id=CASE, anomaly_id=target["anomaly_id"], decision="ACCEPTED",
                   reason="Checked against the source export")
    h.ingest("late.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                         b"2026-03-30T10:00:00Z,+15550099999,+15558000001,30,Late Caller\n")
    er.resolve(credential=TOKEN, case_id=CASE)
    graph.build(credential=TOKEN, case_id=CASE)
    v2 = service.run(credential=TOKEN, case_id=CASE)
    assert v2["version"] == 2 and not v2["unchanged"]
    delta = service.delta(credential=TOKEN, case_id=CASE)["delta"]
    assert target["anomaly_id"] in delta["persisting"]
    again = service.anomaly(credential=TOKEN, case_id=CASE, anomaly_id=target["anomaly_id"])
    assert again["version"] == 2 and again["first_detected_version"] == 1 and again["review"]["decision"] == "ACCEPTED"
    assert v2["drift"]["ROBUST_MAD"]["status"] in {"STABLE", "DRIFT_DETECTED"}
    assert "ks_statistic" in v2["drift"]["ROBUST_MAD"]
    assert service.summary(credential=TOKEN, case_id=CASE, version=1)["version"] == 1
    models = service.models(credential=TOKEN, case_id=CASE)
    assert {m["detector"] for m in models["models"]} == set(models["policy"]["detectors"])
    assert all(m["registered_at"] for m in models["models"])
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_anomaly_models SET config='{}'")
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("DELETE FROM trinetra_anomalies")
    with pytest.raises(ValidationFailed, match="Not permitted"):
        service.run(credential=TOKEN, case_id=CASE, policy={"train_on_case_data": True})
    with pytest.raises(ValidationFailed, match="no longer the latest"):
        service.run_for(h.auth.authenticate(TOKEN), CASE, expected_er_version=1)
    h.close()


def test_requires_resolution_and_case_access(tmp_path):
    h = Harness(tmp_path)
    service = AnomalyService(h.engine)
    with pytest.raises(NotFound, match="resolve entities first"):
        service.run(credential=TOKEN, case_id=CASE)
    with pytest.raises(AuthorizationDenied):
        service.run(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthenticationRequired):
        service.anomalies(credential="forged", case_id=CASE)
    h.close()


# --------------------------------------------------------------------------- orchestration, API
def test_orchestration_integration(tmp_path):
    from dfap.trinetra.orchestration import build_orchestration
    from tests.test_trinetra_orchestration import SETTLED, wait

    h = Harness(tmp_path)
    for name, raw in generate(seed=1)[0].items():
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings)
    try:
        assert orc.catalog.describe("A10-ANOMALY-DETECTION")["status"]["state"] == "AVAILABLE"
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "M08 integration"})["workflow_id"], states=SETTLED,
            timeout=120)
        tasks = {t["step_id"]: t for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
        assert tasks["anomaly_detection"]["state"] == "COMPLETED"
        assert tasks["anomaly_detection"]["started_at"] >= tasks["behaviour_analysis"]["finished_at"]
        out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["anomaly_detection"]
        assert out["artifacts"]["behaviour_version"] == 1 and out["artifacts"]["graph_version"] == 1
        assert out["findings"] and all(f["review_required"] and f["evidence_refs"] for f in out["findings"])
        assert all(f["confidence"]["score_is_probability"] is False for f in out["findings"])
        events = [e["event_type"] for e in orc.engine.list_events(credential=TOKEN, workflow_id=wf["workflow_id"],
                                                                   limit=500)]
        assert "ANOMALY_DETECTED" in events
        ctx = orc.context.snapshot(CASE)["context"]
        assert ctx["anomalies"] and "ANOMALY_DETECTION" in ctx["agent_outputs"]
        client = TestClient(create_app(engine=h.engine, orchestration=orc))
        r = client.get(f"/api/trinetra/v1/cases/{CASE}/anomalies/summary",
                       headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200 and r.json()["version"] == 1
    finally:
        orc.close()
        h.close()


def test_api_routes(case):
    h, service, _, _, _ = case
    client = TestClient(create_app(engine=h.engine, anomaly=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/anomalies"
    assert client.get(base).status_code == 401
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/anomalies", headers=auth).status_code == 403
    listing = client.get(f"{base}?detector=ROBUST_MAD&limit=5", headers=auth).json()
    assert listing["total"] >= 1 and all(a["detector"] == "ROBUST_MAD" for a in listing["items"])
    assert client.get(f"{base}?domain=FINANCIAL&min_severity=1.5", headers=auth).status_code == 200
    aid = listing["items"][0]["anomaly_id"]
    one = client.get(f"{base}/{aid}", headers=auth).json()
    assert one["anomaly_id"] == aid and one["features"] and one["evidence_refs"]
    assert client.get(f"{base}/ANM-NOPE", headers=auth).status_code == 404
    assert client.get(f"{base}/summary", headers=auth).json()["detectors"]
    assert client.get(f"{base}/versions", headers=auth).json()[0]["version"] == 1
    assert client.get(f"{base}/models", headers=auth).json()["models"]
    assert client.get(f"{base}/review-queue?limit=3", headers=auth).json()["items"]
    r = client.post(f"{base}/{aid}/reviews", headers=auth, json={"decision": "NEEDS_MORE_REVIEW",
                                                                 "reason": "Awaiting operator confirmation"})
    assert r.status_code == 201 and r.json()["decision"] == "NEEDS_MORE_REVIEW"
    assert client.get(f"{base}/{aid}/reviews", headers=auth).json()[-1]["decision"] == "NEEDS_MORE_REVIEW"
    assert client.post(f"{base}/{aid}/reviews", headers=auth, json={"decision": "MAYBE", "reason": "xxxxx"}).status_code \
        == 422
    assert client.get(f"{base}/feedback", headers=auth).json()["by_detector"]
    assert client.get(f"{base}?limit=9999", headers=auth).status_code == 422
    assert client.post(f"{base}/run", headers=auth, json={"policy": {"export_model": True}}).status_code == 422


# --------------------------------------------------------------------------- labeled evaluation
def test_labeled_evaluation_targets():
    result = evaluate(prepare(seed=3))
    assert result["ROBUST_MAD"]["recall"] >= 0.8 and result["ROBUST_MAD"]["precision"] >= 0.75
    assert result["TRANSACTION_BURST"]["f1"] == 1.0 and result["PASS_THROUGH"]["f1"] == 1.0
    assert result["GRAPH_STRUCTURE"]["recall"] == 1.0
    assert result["RARE_HOUR"]["precision"] < 0.2  # measured: why RARE_HOUR is not enabled by default
