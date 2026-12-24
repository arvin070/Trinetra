"""Digital Footprint Fusion Agent: correlation semantics, conflicts, incremental versions, reviews, API."""
import hashlib
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.fusion.calibration import PlattCalibrator
from dfap.trinetra.fusion.core import fuse
from dfap.trinetra.fusion.service import FusionService
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness
from tests.trinetra_fusion_fixtures import BANK, CDR, EXHIBITS, SOCIAL


@pytest.fixture
def world(tmp_path):
    h = Harness(tmp_path)
    for name, raw in (("cdr.csv", CDR), ("bank.csv", BANK), ("social.csv", SOCIAL), ("exhibits.csv", EXHIBITS)):
        assert h.ingest(name, raw)["status"] == "COMPLETED"
    service = FusionService(h.engine)
    yield h, service
    h.close()


def corr(run, kind, *keys, status=None):
    found = [c for c in run["correlations"] if c["type"] == kind
             and (not keys or {c["source"], c["target"]} == set(keys))
             and (status is None or c["status"] == status)]
    return found


def footprint_of(run, key):
    return next(f for f in run["footprints"] if key in f["identifiers"])


def test_deterministic_correlations_are_confirmed_with_source_references(world):
    h, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    co = corr(run, "CO_ATTRIBUTED", "IMEI:490154203237518", "PHONE:+15550101")[0]
    assert co["status"] == "CONFIRMED" and co["method"] == "DETERMINISTIC" and co["identity_bearing"]
    assert "not proof of a single owner" in co["explanation"]
    calls = [c for c in run["correlations"] if c["type"] == "CALLED" and c["source"] == "PHONE:+15550101"]
    assert calls and calls[0]["directed"] and calls[0]["status"] == "CONFIRMED"
    transfer = next(c for c in run["correlations"] if c["type"] == "TRANSFERRED_TO" and c["source"] == "ACCOUNT:ACC778801")
    assert transfer["amounts"] == {"INR": "2500"}
    # every correlation cites stored, unmodified source rows of this case
    stored = {r["record_id"]: r["row_sha256"] for r in h.repo.connection.execute(
        "SELECT record_id, row_sha256 FROM trinetra_records WHERE case_id=?", (CASE,))}
    for c in run["correlations"]:
        assert c["source_refs"], c["correlation_id"]
        for ref in c["source_refs"]:
            assert ref["case_id"] == CASE and stored[ref["record_id"]] == ref["row_sha256"]


def test_cross_source_consistency(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    same = corr(run, "SAME_IDENTIFIER_ACROSS_SOURCES", "PHONE:+15550101")[0]
    assert same["status"] == "CONFIRMED" and same["domains"] == ["CDR", "SOCIAL"]
    asha = footprint_of(run, "PHONE:+15550101")
    assert {"IMEI:490154203237518", "PHONE:+15550102", "SOCIAL_HANDLE:x:asha_r"} <= set(asha["identifiers"])
    assert set(asha["domains"]) == {"CDR", "SOCIAL"}


def test_inferred_relationships_are_reported_but_not_merged(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    inferred = corr(run, "POSSIBLE_SAME_IDENTIFIER", "PHONE:+919876543210", "PHONE:9876543210")[0]
    assert inferred["status"] == "INFERRED" and inferred["confidence"]["belief"] >= 0.75
    assert {f["feature"] for f in inferred["features"]} >= {"phone_national_digits", "actor_name_agreement"}
    assert inferred["confidence"]["calibration"] == "UNCALIBRATED"
    asha = footprint_of(run, "PHONE:+919876543210")
    assert "PHONE:9876543210" not in asha["identifiers"]
    assert any(l["correlation_id"] == inferred["correlation_id"] for l in asha["inferred_links"])


def test_conflicting_identifier_is_preserved_and_never_bridges(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    conflict = corr(run, "IDENTIFIER_ATTRIBUTION_CONFLICT", "PHONE:+15550150")[0]
    assert conflict["status"] == "CONTRADICTED" and conflict["review_required"]
    assert {g["representative"] for g in conflict["name_groups"]} == {"Meera Shah", "Vikram Iyer"}
    assert len(conflict["hypotheses"]) == 2
    assert footprint_of(run, "PHONE:+15550150")["status"] == "CONTESTED"
    assert "PHONE:+15550150" not in footprint_of(run, "IMEI:356938035643809")["identifiers"]
    assert "PHONE:+15550150" in run["summary"]["contested_identifiers"]


def test_false_correlations_are_rejected_with_explanations(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    shared_nat = [c for c in corr(run, "TEMPORAL_CO_OCCURRENCE") if c["via_identifier"] == "IP_ADDRESS:10.0.0.5"][0]
    assert shared_nat["status"] == "REJECTED"
    assert "non_global_address" in shared_nat["explanation"] and "actor_name_disagreement" in shared_nat["explanation"]
    other_country = corr(run, "POSSIBLE_SAME_IDENTIFIER", "PHONE:+449876543210", "PHONE:+919876543210")[0]
    assert other_country["status"] == "REJECTED" and "different country codes" in other_country["explanation"]
    ravi, kiran = footprint_of(run, "ACCOUNT:ACC990011"), footprint_of(run, "SOCIAL_HANDLE:x:unrelated")
    assert ravi["footprint_id"] != kiran["footprint_id"]


def test_conflicted_evidence_is_held_for_review_not_accepted(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    held = corr(run, "POSSIBLE_SAME_IDENTIFIER", "PHONE:+449876543210", "PHONE:9876543210")[0]
    assert held["status"] == "CANDIDATE" and held["confidence"]["conflict"] > 0.3
    assert held["correlation_id"] in run["review_queue"]


def test_competing_hypotheses_are_preserved(tmp_path):
    h = Harness(tmp_path)
    raw = (b"call_id,timestamp,caller_num,receiver_num,duration_sec\n"
           b"A,2026-03-01T10:00:00Z,+919876543210,+15550199,10\n"
           b"B,2026-03-01T11:00:00Z,+449876543210,+15550199,10\n")
    exhibit = b"item_id,phone,collected_at\nEX-1,9876543210,2026-03-02T00:00:00Z\n"
    h.ingest("cdr.csv", raw)
    h.ingest("exhibit.csv", exhibit)
    out = fuse(CASE, h.engine.case_records(CASE))
    rivals = [c for c in out["correlations"] if c["type"] == "POSSIBLE_SAME_IDENTIFIER"
              and "PHONE:9876543210" in (c["source"], c["target"])]
    assert len(rivals) == 2 and all(c["status"] == "CANDIDATE" for c in rivals)
    assert rivals[0]["competing_groups"] == rivals[1]["competing_groups"]
    h.close()


def test_missing_records_and_timestamps_are_reported(tmp_path):
    h = Harness(tmp_path)
    h.ingest("ex.csv", b"item_id,description,phone\nEX-1,notebook,\nEX-2,handset,+15550101\n")
    out = fuse(CASE, h.engine.case_records(CASE))
    assert len(out["unlinked_records"]) == 1 and "no usable identifier" in out["unlinked_records"][0]["reason"]
    assert any("no timestamp" in item for item in out["limitations"])
    assert fuse(CASE, [])["footprints"] == []
    h.close()


def test_fusion_is_deterministic_and_does_not_touch_evidence(world):
    h, _ = world
    before = [(r[0], hashlib.sha256(r[1]).hexdigest()) for r in
              h.repo.connection.execute("SELECT evidence_id, raw FROM trinetra_evidence ORDER BY evidence_id")]
    records = h.engine.case_records(CASE)
    first = json.dumps(fuse(CASE, records), sort_keys=True)
    second = json.dumps(fuse(CASE, list(reversed(records))), sort_keys=True)
    assert first == second
    after = [(r[0], hashlib.sha256(r[1]).hexdigest()) for r in
             h.repo.connection.execute("SELECT evidence_id, raw FROM trinetra_evidence ORDER BY evidence_id")]
    assert before == after


def test_incremental_versions_duplicates_and_deltas(world):
    h, service = world
    v1 = service.run(credential=TOKEN, case_id=CASE)
    assert v1["version"] == 1 and v1["delta"]["previous_version"] is None
    again = service.run(credential=TOKEN, case_id=CASE)
    assert again["version"] == 1 and again["unchanged"]
    # Re-exported duplicate rows are excluded, so fusion input is unchanged.
    h.ingest("cdr_dup.csv", b"timestamp,calling_number,called_number,call_duration,subscriber_name,handset_imei,call_id\n"
                            b"2026-03-01T10:00:00Z,+15550101,+15550199,120,Asha Rao,490154203237518,C1\n")
    assert service.run(credential=TOKEN, case_id=CASE)["unchanged"]
    h.ingest("mail.csv", b"sent_at,from,to,message_id\n2026-03-04T08:00:00Z,asha@example.test,ops@example.test,m9\n")
    v2 = service.run(credential=TOKEN, case_id=CASE)
    assert v2["version"] == 2 and v2["delta"]["previous_version"] == 1 and v2["delta"]["added_correlations"]
    assert service.get_run(credential=TOKEN, case_id=CASE, version=1)["version"] == 1
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        h.repo.connection.execute("UPDATE trinetra_fusion_runs SET output='{}'")


def test_investigator_review_corrects_uncertain_correlations(world):
    h, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    inferred = corr(run, "POSSIBLE_SAME_IDENTIFIER", "PHONE:+919876543210", "PHONE:9876543210")[0]
    held = corr(run, "POSSIBLE_SAME_IDENTIFIER", "PHONE:+449876543210", "PHONE:9876543210")[0]
    with pytest.raises(ValidationFailed):
        service.review(credential=TOKEN, case_id=CASE, correlation_id=inferred["correlation_id"],
                       decision="ACCEPT", reason=" ")
    with pytest.raises(ValidationFailed):
        service.review(credential=TOKEN, case_id=CASE, correlation_id=inferred["correlation_id"],
                       decision="MAYBE", reason="x")
    with pytest.raises(NotFound):
        service.review(credential=TOKEN, case_id=CASE, correlation_id="COR-NOPE", decision="ACCEPT", reason="x")
    service.review(credential=TOKEN, case_id=CASE, correlation_id=inferred["correlation_id"], decision="ACCEPT",
                   reason="Exhibit label matches subscriber records")
    service.review(credential=TOKEN, case_id=CASE, correlation_id=held["correlation_id"], decision="REJECT",
                   reason="Different subscriber per operator response")
    v2 = service.run(credential=TOKEN, case_id=CASE)
    accepted = next(c for c in v2["correlations"] if c["correlation_id"] == inferred["correlation_id"])
    rejected = next(c for c in v2["correlations"] if c["correlation_id"] == held["correlation_id"])
    assert accepted["status"] == "CONFIRMED_BY_REVIEW" and accepted["algorithm_status"] == "INFERRED"
    assert rejected["status"] == "REJECTED_BY_REVIEW" and rejected["review"]["reviewer"] == "inv-001"
    assert "PHONE:9876543210" in footprint_of(v2, "PHONE:+919876543210")["identifiers"]
    assert {"correlation_id": held["correlation_id"], "from": "CANDIDATE", "to": "REJECTED_BY_REVIEW"} in \
        v2["delta"]["status_changes"]
    events = [e.action for e in h.audit.get_events_for_entity(CASE)]
    assert events.count("FUSION_CORRELATION_REVIEWED") == 2 and "FUSION_RUN_CREATED" in events


def test_contradiction_alias_acceptance_allows_bridging(world):
    _, service = world
    run = service.run(credential=TOKEN, case_id=CASE)
    conflict = corr(run, "IDENTIFIER_ATTRIBUTION_CONFLICT", "PHONE:+15550150")[0]
    service.review(credential=TOKEN, case_id=CASE, correlation_id=conflict["correlation_id"], decision="ACCEPT",
                   reason="Same subscriber confirmed by KYC documents")
    v2 = service.run(credential=TOKEN, case_id=CASE)
    assert "PHONE:+15550150" not in v2["summary"]["contested_identifiers"]
    assert "PHONE:+15550150" in footprint_of(v2, "IMEI:356938035643809")["identifiers"]


def test_case_scope_and_authorization(world):
    h, service = world
    with pytest.raises(AuthorizationDenied):
        service.run(credential=TOKEN, case_id=OTHER_CASE)
    other = service.run(credential=SECOND, case_id=OTHER_CASE)
    assert other["footprints"] == [] and other["summary"]["identifiers"] == 0
    run = service.run(credential=TOKEN, case_id=CASE)
    with pytest.raises(NotFound):  # a correlation from one case cannot be reviewed in another
        service.review(credential=SECOND, case_id=OTHER_CASE, correlation_id=run["correlations"][0]["correlation_id"],
                       decision="ACCEPT", reason="x")


def test_agent_claims_are_grounded(world):
    h, service = world
    from dfap.trinetra.agents.base import AgentContext
    result = service.registry.invoke(service.agent.descriptor.agent_id, AgentContext("inv-001", CASE), {})
    assert result.claims and all(c.evidence and all(e.case_id == CASE for e in c.evidence) for c in result.claims)
    assert result.review_required


def test_calibration_requires_labels_and_reports_its_basis(world):
    _, service = world
    beliefs = [i / 40 for i in range(40)]
    labels = [1 if b > 0.55 else 0 for b in beliefs]
    calibrator = PlattCalibrator.fit(beliefs, labels, "synthetic labeled pairs")
    assert calibrator.probability(0.9) > calibrator.probability(0.2)
    assert calibrator.brier_calibrated <= calibrator.brier_uncalibrated
    with pytest.raises(ValidationFailed):
        PlattCalibrator.fit([0.1] * 30, [0] * 30, "one class")
    with pytest.raises(ValidationFailed):
        PlattCalibrator.fit([0.1, 0.9], [0, 1], "too small")
    calibrated = FusionService(service.engine, calibrator=calibrator, registry=None)
    run = calibrated.agent.run(type("C", (), {"case_id": CASE, "request_id": "R"})(), {})
    probable = [c for c in run.output["correlations"] if c["confidence"].get("belief") is not None]
    assert all(0 <= c["confidence"]["calibrated_probability"] <= 1 for c in probable)
    assert run.output["calibration"]["training_pairs"] == 40


def test_http_api(world):
    h, service = world
    client = TestClient(create_app(engine=h.engine, fusion=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/fusion"
    assert client.post(f"{base}/runs").status_code == 401
    created = client.post(f"{base}/runs", headers=auth)
    assert created.status_code == 201 and created.json()["version"] == 1
    assert client.get(f"{base}/runs/latest", headers=auth).json()["version"] == 1
    assert client.get(f"{base}/runs/9", headers=auth).status_code == 404
    assert client.get(f"{base}/runs/abc", headers=auth).status_code == 422
    queue = client.get(f"{base}/review-queue", headers=auth).json()
    assert queue and all(item.get("review_required") for item in queue)
    target = queue[0]["correlation_id"]
    reviewed = client.post(f"{base}/correlations/{target}/review", headers=auth,
                           json={"decision": "REJECT", "reason": "synthetic review"})
    assert reviewed.status_code == 200 and reviewed.json()["applies_on_next_run"]
    assert client.post(f"/api/trinetra/v1/cases/{OTHER_CASE}/fusion/runs", headers=auth).status_code == 403


# --- calibration, labeled synthetic benchmark, run history ------------------

from dfap.trinetra.fusion.calibration import expected_calibration_error  # noqa: E402
from dfap.trinetra.fusion.evaluation import (  # noqa: E402
    calibration_benchmark, generate, label_correlations, run_synthetic_evaluation,
)


@pytest.mark.parametrize("seed", [7, 23])
def test_synthetic_benchmark_has_no_false_accepted_links(seed):
    metrics = run_synthetic_evaluation(seed=seed, people=60)["metrics"]
    assert set(metrics["ingestion"].values()) == {"COMPLETED"}
    # hard negatives are really present and labeled, for both probabilistic correlation types
    assert metrics["false_links"] >= 10
    assert all(metrics["by_type"][k]["labeled"] > 0 for k in metrics["by_type"])
    assert metrics["false_correlation_rate"] == 0.0
    assert metrics["inferred_precision"] == 1.0
    assert metrics["footprints_mixing_people"] == 0
    assert metrics["true_links_surfaced"] >= 0.9


def test_held_out_calibration_improves_brier_and_ece():
    result = calibration_benchmark(train_seeds=(3, 5), test_seeds=(11,), people=40)
    held_out = result["held_out"]
    assert held_out["pairs"] >= 50 and 0 < held_out["positives"] < held_out["pairs"]
    assert held_out["brier_calibrated"] < held_out["brier_uncalibrated"]
    assert held_out["ece_calibrated"] < held_out["ece_uncalibrated"]
    curve = list(result["calibrated_curve"].values())
    assert curve == sorted(curve)  # monotone: more evidence never lowers the probability


def test_platt_fit_is_finite_on_separable_labels():
    beliefs = [i / 40 for i in range(40)]
    labels = [1 if b > 0.55 else 0 for b in beliefs]
    calibrator = PlattCalibrator.fit(beliefs, labels, "separable synthetic labels")
    assert abs(calibrator.a) < 100 and abs(calibrator.b) < 100
    assert 0.5 < calibrator.probability(0.9) < 1 and 0 < calibrator.probability(0.2) < 0.5
    assert PlattCalibrator.from_dict(calibrator.to_dict()) == calibrator
    with pytest.raises(ValidationFailed):
        PlattCalibrator.fit([0.5] * 25, [2] * 25, "bad labels")
    assert expected_calibration_error([1.0, 0.0], [1, 0]) == 0.0
    assert expected_calibration_error([0.9] * 10, [0] * 10) == pytest.approx(0.9)


@pytest.fixture
def labeled_case(tmp_path):
    h = Harness(tmp_path)
    for name, raw in generate(seed=5, people=40).items():
        assert h.ingest(name, raw)["status"] == "COMPLETED"
    service = FusionService(h.engine)
    yield h, service
    h.close()


def _review_by_truth(h, service, run, count):
    labeled = label_correlations(run, h.engine.case_records(CASE))
    positives = [x for x in labeled if x["label"] == 1][: count // 2]
    negatives = [x for x in labeled if x["label"] == 0][: count - len(positives)]
    for x in positives + negatives:
        service.review(credential=TOKEN, case_id=CASE, correlation_id=x["correlation_id"],
                       decision="ACCEPT" if x["label"] else "REJECT", reason="synthetic ground truth")
    return len(positives), len(negatives)


def test_case_calibration_from_investigator_reviews(labeled_case):
    h, service = labeled_case
    first = service.run(credential=TOKEN, case_id=CASE)
    assert first["calibration"] == {"method": "UNCALIBRATED"} and first["input"]["calibration_id"] is None
    assert service.get_calibration(credential=TOKEN, case_id=CASE)["in_force"] == "NONE"
    with pytest.raises(ValidationFailed):  # no reviews yet
        service.fit_calibration(credential=TOKEN, case_id=CASE, reason="too early")
    _review_by_truth(h, service, first, 10)
    reviewed = service.run(credential=TOKEN, case_id=CASE)
    with pytest.raises(ValidationFailed):  # 10 decisions are fewer than the 20 required
        service.fit_calibration(credential=TOKEN, case_id=CASE, reason="still too few")
    _review_by_truth(h, service, reviewed, 30)
    reviewed = service.run(credential=TOKEN, case_id=CASE)
    with pytest.raises(ValidationFailed):
        service.fit_calibration(credential=TOKEN, case_id=CASE, reason="   ")
    fitted = service.fit_calibration(credential=TOKEN, case_id=CASE, reason="fit on my review decisions")
    assert fitted["training_pairs"] >= 20 and fitted["metrics_in_sample"] is True
    assert "not a random sample" in fitted["label_source"] and fitted["applies_on_next_run"]

    calibrated = service.run(credential=TOKEN, case_id=CASE)
    assert calibrated["version"] == reviewed["version"] + 1 and not calibrated["unchanged"]
    assert calibrated["input"]["calibration_id"] == fitted["calibration_id"]
    assert calibrated["calibration"]["calibration_id"] == fitted["calibration_id"]
    probable = [c for c in calibrated["correlations"] if c["confidence"].get("belief") is not None]
    assert probable and all(0 <= c["confidence"]["calibrated_probability"] <= 1 for c in probable)
    # calibration adds a probability; it never changes which correlations are accepted
    assert ({c["correlation_id"]: c["status"] for c in calibrated["correlations"]}
            == {c["correlation_id"]: c["status"] for c in reviewed["correlations"]})
    assert service.run(credential=TOKEN, case_id=CASE)["unchanged"] is True
    assert service.get_calibration(credential=TOKEN, case_id=CASE)["in_force"] == "CASE"

    withdrawn = service.withdraw_calibration(credential=TOKEN, case_id=CASE, reason="labels were biased")
    assert withdrawn["withdrawn"] == fitted["calibration_id"]
    with pytest.raises(NotFound):
        service.withdraw_calibration(credential=TOKEN, case_id=CASE, reason="nothing in force")
    after = service.run(credential=TOKEN, case_id=CASE)
    assert after["calibration"] == {"method": "UNCALIBRATED"} and after["version"] == calibrated["version"] + 1
    assert service.get_calibration(credential=TOKEN, case_id=CASE)["in_force"] == "WITHDRAWN"

    history = [r["version"] for r in service.list_runs(credential=TOKEN, case_id=CASE)]
    assert history == list(range(1, after["version"] + 1))
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("UPDATE trinetra_fusion_calibrations SET reason='x'")
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("DELETE FROM trinetra_fusion_calibrations")
    with pytest.raises(AuthorizationDenied):
        service.get_calibration(credential=TOKEN, case_id=OTHER_CASE)


def test_calibration_and_history_http_api(labeled_case):
    h, service = labeled_case
    client = TestClient(create_app(engine=h.engine, fusion=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/fusion"
    first = client.post(f"{base}/runs", headers=auth).json()
    assert client.get(f"{base}/calibration").status_code == 401
    assert client.get(f"{base}/calibration", headers=auth).json()["in_force"] == "NONE"
    assert client.post(f"{base}/calibration", headers=auth, json={"reason": "x"}).status_code == 422
    _review_by_truth(h, service, first, 30)
    client.post(f"{base}/runs", headers=auth)
    assert client.post(f"{base}/calibration", headers=auth, json={}).status_code == 422
    fitted = client.post(f"{base}/calibration", headers=auth, json={"reason": "fit on reviews"})
    assert fitted.status_code == 201
    client.post(f"{base}/runs", headers=auth)
    runs = client.get(f"{base}/runs", headers=auth).json()
    assert [r["version"] for r in runs] == [1, 2, 3] and "output" not in runs[0]
    assert client.get(f"{base}/runs/latest", headers=auth).json()["input"]["calibration_id"] == \
        fitted.json()["calibration_id"]
    assert client.post(f"{base}/calibration/withdraw", headers=auth,
                       json={"reason": "withdraw"}).json()["withdrawn"] == fitted.json()["calibration_id"]
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/fusion/runs", headers=auth).status_code == 403
