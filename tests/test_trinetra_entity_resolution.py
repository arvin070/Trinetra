"""Entity Resolution Agent: matching rules, shared identifiers, reversible operations, cross-case, metrics."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.resolution.core import name_similarity, resolve
from dfap.trinetra.resolution.evaluation import evaluate, generate, run_synthetic_evaluation
from dfap.trinetra.resolution.service import CrossCaseAuthorization, EntityResolutionService
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness

CDR = (b"timestamp,caller_num,receiver_num,duration_sec,caller_name,imei\n"
       b"2026-03-01T10:00:00Z,+15550101,+15550199,10,Asha Rao,490154203237518\n"
       b"2026-03-01T11:00:00Z,+1 555 0101,+15550198,10,A. Rao,490154203237518\n"      # same phone, initial
       b"2026-03-01T12:00:00Z,+15550150,+15550199,10,Vikram Iyer,356938035643809\n"
       b"2026-03-05T12:00:00Z,+15550150,+15550177,10,Meera Shah,356938035643810\n"    # reassigned number
       b"2026-03-01T13:00:00Z,+15550160,+15550199,10,Ravi Menon,353918050000002\n"
       b"2026-03-01T14:00:00Z,+15550161,+15550199,10,Kiran Menon,353918050000002\n"   # household handset
       b"2026-03-01T15:00:00Z,+15550170,+15550199,10,Priya Nair,353918050000010\n"
       b"2026-03-01T16:00:00Z,+15550171,+15550199,10,Priya Nair,353918050000011\n")   # namesake
BANK = (b"timestamp,sender_acc,beneficiary_acc,amount,currency,sender_name,registered_mobile,bank_name\n"
        b"2026-03-01T10:05:00Z,ACC-7788-01,ACC990011,2500,INR,Asha Rao,+15550101,First Synthetic Bank Ltd\n"
        b"2026-03-02T10:05:00Z,ACC778801,ACC990011,300,INR,Rao Asha,,First Synthetic Bank\n")
SOCIAL = (b"timestamp,user_handle,target_handle,platform,display_name,phone\n"
          b"2026-03-01T10:09:00Z,@asha_r,@news,X,Asha Rao,+15550101\n")


@pytest.fixture
def world(tmp_path):
    h = Harness(tmp_path)
    for name, raw in (("cdr.csv", CDR), ("bank.csv", BANK), ("social.csv", SOCIAL)):
        assert h.ingest(name, raw)["status"] == "COMPLETED"
    service = EntityResolutionService(h.engine)
    yield h, service
    h.close()


def person(run, name):
    return [e for e in run["entities"] if e["entity_type"] == "PERSON" and name in e["name_variants"]]


def entity_of(run, unit):
    return next(e for e in run["entities"] if e["entity_id"] == run["assignments"][unit])


@pytest.mark.parametrize("a,b,level", [
    ("Asha Rao", "asha rao", "EXACT"), ("Asha Rao", "Rao Asha", "HIGH"), ("Asha Rao", "A. Rao", "PARTIAL"),
    ("Asha Rao", "Asha Roa", "HIGH"), ("Asha Rao", "Vikram Iyer", "DISAGREE"),
    ("S. Duarte", "L. Duarte", "DISAGREE"), ("Suresh Duarte", "Lakshmi Duarte", "DISAGREE"),
])
def test_name_similarity_levels(a, b, level):
    assert name_similarity(a, b)[1] == level


def test_exact_identifier_matching_and_duplicate_entity_records(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    phone = entity_of(run, "ID:PHONE:+15550101")
    assert phone["entity_type"] == "PHONE" and set(phone["raw_variants"]) == {"+15550101", "+1 555 0101"}
    assert phone["duplicate_records"] >= 3 and phone["match_links"][0]["method"] == "EXACT_NORMALIZED_IDENTIFIER"
    account = entity_of(run, "ID:ACCOUNT:ACC778801")
    assert account["entity_type"] == "FINANCIAL_ACCOUNT" and set(account["raw_variants"]) == {"ACC-7788-01", "ACC778801"}
    assert {e["entity_type"] for e in run["entities"]} >= {"PERSON", "PHONE", "FINANCIAL_ACCOUNT", "DEVICE",
                                                          "SOCIAL_ACCOUNT", "ORGANIZATION"}


def test_probabilistic_merge_builds_canonical_profile_with_sources(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    asha = person(run, "Asha Rao")
    assert len(asha) == 1
    profile = asha[0]
    assert {"Asha Rao", "A. Rao"} <= set(profile["name_variants"]) and profile["canonical_name"] == "Asha Rao"
    assert set(profile["domains"]) == {"CDR", "FINANCIAL", "SOCIAL"}
    assert all(m["row_sha256"] and m["record_id"] for m in profile["mentions"])
    link = next(l for l in profile["match_links"] if l["method"].startswith("FELLEGI_SUNTER"))
    assert link["probability"] >= 0.95 and any(f["feature"] == "strong_identifier" and f["agree"]
                                               for f in link["features"])
    assert profile["confidence"]["method"] == "MIN_LINK_POSTERIOR"


def test_reordered_name_merges_through_shared_account(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    # "Rao Asha" on the second bank row has no phone; same account is co-attributed but accounts link only
    # through the mention identifiers, so it auto-merges via the shared account (strong identifier).
    assert len(person(run, "Rao Asha")) == 1 and person(run, "Rao Asha")[0] is person(run, "Asha Rao")[0]


def test_shared_identifier_is_not_a_shared_identity(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    vikram, meera = person(run, "Vikram Iyer")[0], person(run, "Meera Shah")[0]
    assert vikram["entity_id"] != meera["entity_id"]
    shared = next(s for s in run["shared_identifiers"] if s["identifier"] == "ID:PHONE:+15550150")
    assert set(shared["entity_ids"]) == {vikram["entity_id"], meera["entity_id"]}
    assert shared["interpretation"] == "SHARED_IDENTIFIER_NOT_SHARED_IDENTITY"
    conflict = next(r for r in run["review_queue"] if r["kind"] == "SHARED_IDENTIFIER_CONFLICT")
    assert set(conflict["entity_ids"]) == {vikram["entity_id"], meera["entity_id"]} and conflict["blocking"]
    ravi, kiran = person(run, "Ravi Menon")[0], person(run, "Kiran Menon")[0]
    assert ravi["entity_id"] != kiran["entity_id"]  # shared household handset
    assert entity_of(run, "ID:IMEI:353918050000002")["status"] == "SHARED_IDENTIFIER"


def test_namesakes_are_not_merged_but_queued(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    namesakes = person(run, "Priya Nair")
    assert len(namesakes) == 2
    item = next(r for r in run["review_queue"] if set(r["entity_ids"]) == {e["entity_id"] for e in namesakes})
    assert item["kind"] == "POSSIBLE_MATCH" and "review" in item["explanation"].lower()


def test_organizations_resolve_by_normalized_name(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    orgs = [e for e in run["entities"] if e["entity_type"] == "ORGANIZATION"]
    assert len(orgs) == 1 and set(orgs[0]["name_variants"]) == {"First Synthetic Bank Ltd", "First Synthetic Bank"}


def test_reversible_merge_split_and_undo(world):
    h, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    namesakes = [e["entity_id"] for e in person(run, "Priya Nair")]
    with pytest.raises(ValidationFailed):
        service.merge(credential=TOKEN, case_id=CASE, entity_ids=namesakes, reason="")
    with pytest.raises(ValidationFailed):
        service.merge(credential=TOKEN, case_id=CASE, entity_ids=[namesakes[0],
                      run["assignments"]["ID:PHONE:+15550101"]], reason="mixed types")
    merge = service.merge(credential=TOKEN, case_id=CASE, entity_ids=namesakes, reason="Same KYC document")
    v2 = service.resolve(credential=TOKEN, case_id=CASE)
    merged = person(v2, "Priya Nair")
    assert len(merged) == 1 and merged[0]["confidence"]["method"] == "INVESTIGATOR"
    assert any(l["method"] == "INVESTIGATOR_MERGE" for l in merged[0]["match_links"])
    undo = service.undo(credential=TOKEN, case_id=CASE, operation_id=merge["operation_id"], reason="KYC was wrong")
    v3 = service.resolve(credential=TOKEN, case_id=CASE)
    assert len(person(v3, "Priya Nair")) == 2 and merge["operation_id"] in v3["operations"]["undone"]
    with pytest.raises(ValidationFailed):
        service.undo(credential=TOKEN, case_id=CASE, operation_id=merge["operation_id"], reason="again")
    with pytest.raises(ValidationFailed):
        service.undo(credential=TOKEN, case_id=CASE, operation_id=undo["operation_id"], reason="undo an undo")
    # Split an automatic merge and verify it is not re-merged by the algorithm.
    asha = person(v3, "Asha Rao")[0]
    initial = [m["mention_id"] for m in asha["mentions"] if m["name"] == "A. Rao"]
    split = service.split(credential=TOKEN, case_id=CASE, entity_id=asha["entity_id"], mention_ids=initial,
                          reason="Different handset owner per seizure memo")
    v4 = service.resolve(credential=TOKEN, case_id=CASE)
    assert person(v4, "A. Rao")[0]["entity_id"] != person(v4, "Asha Rao")[0]["entity_id"]
    service.undo(credential=TOKEN, case_id=CASE, operation_id=split["operation_id"], reason="memo corrected")
    v5 = service.resolve(credential=TOKEN, case_id=CASE)
    assert person(v5, "A. Rao")[0]["entity_id"] == person(v5, "Asha Rao")[0]["entity_id"]
    with pytest.raises(ValidationFailed):
        service.split(credential=TOKEN, case_id=CASE, entity_id=asha["entity_id"],
                      mention_ids=asha["mention_ids"], reason="all")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        h.repo.connection.execute("DELETE FROM trinetra_er_operations")
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        h.repo.connection.execute("UPDATE trinetra_er_runs SET output='{}'")
    actions = [e.action for e in h.audit.get_events_for_entity(CASE)]
    assert actions.count("ENTITY_MERGE") == 1 and actions.count("ENTITY_SPLIT") == 1 and actions.count("ENTITY_UNDO") == 2


def test_investigator_merge_of_contradictory_names_is_flagged(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    ids = [person(run, "Vikram Iyer")[0]["entity_id"], person(run, "Meera Shah")[0]["entity_id"]]
    service.merge(credential=TOKEN, case_id=CASE, entity_ids=ids, reason="Alias per informant statement")
    merged = person(service.resolve(credential=TOKEN, case_id=CASE), "Vikram Iyer")[0]
    assert merged["status"] == "CONTRADICTED" and merged["contradictions"]


def test_identifier_variant_review_and_manual_identifier_merge(tmp_path):
    h = Harness(tmp_path)
    h.ingest("cdr.csv", b"timestamp,caller_num,receiver_num,duration_sec\n"
                        b"2026-03-01T10:00:00Z,+919876543210,+15550199,10\n")
    h.ingest("ex.csv", b"item_id,phone,collected_at\nEX-1,9876543210,2026-03-02T00:00:00Z\n")
    service = EntityResolutionService(h.engine)
    run = service.resolve(credential=TOKEN, case_id=CASE)
    item = next(r for r in run["review_queue"] if r["kind"] == "POSSIBLE_SAME_IDENTIFIER")
    assert set(item["units"]) == {"ID:PHONE:+919876543210", "ID:PHONE:9876543210"}
    service.merge(credential=TOKEN, case_id=CASE, entity_ids=item["entity_ids"], reason="Operator confirms number")
    after = service.resolve(credential=TOKEN, case_id=CASE)
    assert after["assignments"]["ID:PHONE:+919876543210"] == after["assignments"]["ID:PHONE:9876543210"]
    h.close()


def test_resolution_is_deterministic_and_versioned(world):
    h, service = world
    records = h.engine.case_records(CASE)
    assert json.dumps(resolve(CASE, records), sort_keys=True) == json.dumps(resolve(CASE, records[::-1]),
                                                                             sort_keys=True)
    first = service.resolve(credential=TOKEN, case_id=CASE)
    again = service.resolve(credential=TOKEN, case_id=CASE)
    assert again["unchanged"] and again["version"] == first["version"] == 1
    h.ingest("more.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                         b"2026-03-09T10:00:00Z,+15550101,+15550111,5,Asha Rao\n")
    assert service.resolve(credential=TOKEN, case_id=CASE)["version"] == 2


def test_cross_case_linkage_requires_explicit_authorization(world):
    h, service = world
    h.ingest("other.csv", CDR, case=OTHER_CASE, token=SECOND)
    with pytest.raises(AuthorizationDenied):  # inv-001 is not a member of the other case
        service.compare_across_cases(credential=TOKEN, case_ids=[CASE, OTHER_CASE], authorization_id="X")
    admin = "admin-token"
    h.auth._tokens[admin] = "admin-001"
    grants = {}
    service.cross_case_lookup = grants.get
    with pytest.raises(AuthorizationDenied):
        service.compare_across_cases(credential=admin, case_ids=[CASE, OTHER_CASE], authorization_id="X")
    grants["XC-1"] = CrossCaseAuthorization("XC-1", (CASE, OTHER_CASE), "joint investigation", "order-ref",
                                            "legal-001", datetime.now(timezone.utc) + timedelta(hours=1))
    grants["XC-SELF"] = CrossCaseAuthorization("XC-SELF", (CASE, OTHER_CASE), "joint", "ref", "admin-001",
                                               datetime.now(timezone.utc) + timedelta(hours=1))
    grants["XC-OLD"] = CrossCaseAuthorization("XC-OLD", (CASE, OTHER_CASE), "joint", "ref", "legal-001",
                                              datetime.now(timezone.utc) - timedelta(seconds=1))
    for bad in ("XC-SELF", "XC-OLD"):
        with pytest.raises(AuthorizationDenied):
            service.compare_across_cases(credential=admin, case_ids=[CASE, OTHER_CASE], authorization_id=bad)
    result = service.compare_across_cases(credential=admin, case_ids=[CASE, OTHER_CASE], authorization_id="XC-1")
    assert result["status"] == "CANDIDATES_ONLY_NOT_MERGED" and "ID:PHONE:+15550101" in result["shared_identifiers"]
    # Each case's own resolution is unaffected.
    own = service.resolve(credential=TOKEN, case_id=CASE)
    assert all(m["case_id"] == CASE for e in own["entities"] for m in e.get("mentions", []))
    assert "CROSS_CASE_COMPARISON" in [e.action for e in h.audit.get_events_for_entity(OTHER_CASE)]


def test_agent_claims_cite_real_evidence(world):
    h, service = world
    from dfap.trinetra.agents.base import AgentContext
    result = service.registry.invoke(service.agent.descriptor.agent_id, AgentContext("inv-001", CASE), {})
    stored = {r[0] for r in h.repo.connection.execute("SELECT record_id FROM trinetra_records")}
    assert result.claims
    for claim in result.claims:
        assert claim.evidence and all(e.record_id in stored and e.case_id == CASE for e in claim.evidence)


@pytest.mark.parametrize("seed", [7, 23])  # seed 23 contains a phone reassigned within one family
def test_labeled_synthetic_evaluation_meets_safety_targets(seed):
    metrics = run_synthetic_evaluation(seed=seed, people=60)
    assert metrics["precision"] >= 0.98
    assert metrics["pairwise_false_merge_rate"] <= 0.001
    assert metrics["hard_negative_false_merges"] == 0
    assert metrics["recall_including_review_queue"] >= 0.85
    assert metrics["recall_auto_merge"] > 0.3


def test_evaluation_metrics_detect_a_false_merge():
    records = [{"record_id": f"R{i}", "raw_fields": {"synthetic_truth_id": t}} for i, t in enumerate("AAB")]
    entity = {"entity_type": "PERSON", "entity_id": "E1",
              "mentions": [{"mention_id": f"M{i}", "record_id": f"R{i}", "role": "ACTOR"} for i in range(3)]}
    metrics = evaluate({"entities": [entity], "review_queue": [], "shared_identifiers": []}, records)
    assert metrics["pairs"]["false_positive"] == 2 and metrics["precision"] == pytest.approx(1 / 3, abs=1e-3)
    assert metrics["cluster_false_merge_rate"] == 1.0
    assert generate(1, 10) == generate(1, 10)


def test_http_api(world):
    h, service = world
    client = TestClient(create_app(engine=h.engine, resolution=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/entities"
    assert client.get(base, headers=auth).status_code == 404  # nothing resolved yet
    assert client.post(f"{base}/resolve").status_code == 401
    assert client.post(f"{base}/resolve", headers=auth).status_code == 201
    people = client.get(base, params={"entity_type": "PERSON"}, headers=auth).json()
    assert people and all(e["entity_type"] == "PERSON" for e in people)
    one = client.get(f"{base}/{people[0]['entity_id']}", headers=auth).json()
    assert one["entity_id"] == people[0]["entity_id"] and "review_items" in one
    assert client.get(f"{base}/ENT-NOPE", headers=auth).status_code == 404
    queue = client.get(f"{base}/review-queue", headers=auth).json()
    pair = next(r for r in queue if r["kind"] == "POSSIBLE_MATCH")["entity_ids"]
    merged = client.post(f"{base}/merge", headers=auth, json={"entity_ids": pair, "reason": "synthetic"})
    assert merged.status_code == 201
    undo = client.post(f"{base}/operations/{merged.json()['operation_id']}/undo", headers=auth,
                       json={"reason": "synthetic undo"})
    assert undo.status_code == 201
    assert client.post(f"{base}/merge", headers=auth, content=b"not json").status_code == 422
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/entities", headers=auth).status_code == 403
