"""Module 05 Entity Resolution Agent: data model, normalization, matching, blocking, linkage, clustering,
review, incremental resolution, storage, orchestration, API, security and labeled evaluation.

All data is synthetic (fabricated +1-555 numbers, example.test mail, RFC 5737 / RFC 1918 addresses).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.fusion.calibration import PlattCalibrator
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.orchestration import build_orchestration
from dfap.trinetra.orchestration.agent import TaskCancelled
from dfap.trinetra.resolution import similarity as S
from dfap.trinetra.resolution.benchmark import evaluate_extended, run_extended, synthetic_records
from dfap.trinetra.resolution.blocking import generate_candidates
from dfap.trinetra.resolution.core import build_units, name_similarity, resolve, score_pair, DEFAULT_PARAMETERS
from dfap.trinetra.resolution.identifiers import NormalizationRules, normalize_observation
from dfap.trinetra.resolution.model import validate_output
from dfap.trinetra.resolution.service import EntityResolutionService
from tests.test_trinetra_entity_resolution import BANK, CDR, SOCIAL
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness

P = DEFAULT_PARAMETERS


@pytest.fixture
def world(tmp_path):
    h = Harness(tmp_path)
    for name, raw in (("cdr.csv", CDR), ("bank.csv", BANK), ("social.csv", SOCIAL)):
        assert h.ingest(name, raw)["status"] == "COMPLETED"
    service = EntityResolutionService(h.engine)
    yield h, service
    h.close()


def persons(run, name):
    return [e for e in run["entities"] if e["entity_type"] == "PERSON" and name in e["name_variants"]]


def mention(name, idents=(), unit="MEN-00000000000000000001", when="2026-03-01T10:00:00+00:00", kind="PERSON"):
    return {"unit": unit, "entity_type": kind, "name": name, "identifiers": sorted(idents), "occurred_at": when,
            "ref": {"case_id": CASE, "evidence_id": "EVD-X", "record_id": "REC-X", "row_sha256": "0" * 64}}


# --------------------------------------------------------------------------- 01-02 model and normalization
def test_01_entity_schema_validation(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    counts = validate_output(run)
    assert counts["entities"] == len(run["entities"]) and counts["decisions"] == len(run["pair_decisions"])
    types = {e["entity_type"] for e in run["entities"]}
    assert {"PERSON", "ORGANIZATION", "PHONE", "FINANCIAL_ACCOUNT", "DEVICE", "SOCIAL_ACCOUNT"} <= types
    for e in run["entities"]:
        assert e["case_id"] == CASE and e["entity_version"] >= 1 and e["verification_status"]
        assert "canonical_attributes" in e and "alternative_attributes" in e and "lineage" in e
        if e["entity_type"] not in {"PERSON", "ORGANIZATION"}:
            assert e["ownership"] == "NOT_ESTABLISHED"
    assert set(run["relationships"]) == {"observed", "inferred", "verified", "disputed"}
    assert all(c["status"] == "CANDIDATE_NOT_RESOLVED" for c in run["candidate_entities"])


@pytest.mark.parametrize("kind,raw,expected,status", [
    ("PHONE", "+44 20 7946 0958", "+442079460958", "OK"),
    ("PHONE", "0044-20-7946-0958", "+442079460958", "OK"),
    ("PHONE", "tel:+1 (555) 010-1234", "+15550101234", "OK"),
    ("PHONE", "5550101234", "5550101234", "ASSUMED"),               # no country code: kept, flagged
    ("PHONE", "＋１５５５０１０１２３４", "+15550101234", "OK"),         # full-width Unicode digits
    ("PHONE", "call me", None, "INVALID"),
    ("EMAIL", "Asha Rao <Asha.Rao@Example.TEST>", "asha.rao@example.test", "OK"),
    ("EMAIL", "not-an-email", None, "INVALID"),
    ("IP_ADDRESS", "2001:0db8:0000:0000:0000:0000:0000:0001", "2001:db8::1", "OK"),
    ("IP_ADDRESS", "::ffff:198.51.100.7", "198.51.100.7", "OK"),
    ("IP_ADDRESS", "999.1.1.1", None, "INVALID"),
    ("MAC_ADDRESS", "aa-bb-cc-dd-ee-ff", "AA:BB:CC:DD:EE:FF", "OK"),
    ("IMEI", "490154203237518", "490154203237518", "OK"),
    ("IMEI", "490154203237519", "490154203237519", "AMBIGUOUS"),     # Luhn fails: kept, flagged
    ("SIM", "404 45 1234567890", "404451234567890", "OK"),
    ("SIM", "8991101200003204510", "8991101200003204510", "AMBIGUOUS"),
    ("ACCOUNT", "ACC 7788-01", "ACC778801", "OK"),
    ("SOCIAL_HANDLE", "@Asha_R", "asha_r", "OK"),
    ("NETWORK_SESSION", "sess-ABC.123", "sess-ABC.123", "OK"),
    ("CASE_IDENTIFIER", "suspect-A", "suspect-A", "OK"),
    ("PHONE", "", None, "MISSING"),
])
def test_02_identifier_normalization(kind, raw, expected, status):
    out = normalize_observation(kind, raw)
    assert (out.normalized, out.status) == (expected, status)
    assert out.ownership == "NOT_ESTABLISHED"
    if raw:
        assert out.original == raw  # original preserved beside the normalized value
        assert out.rules or out.status in {"INVALID", "MISSING"}


def test_02b_normalization_rules_unicode_and_lossy_options():
    assert normalize_observation("PHONE", "5550101234", NormalizationRules(default_country_code="1")).normalized \
        == "+15550101234"
    plain = normalize_observation("EMAIL", "a.rao+case7@example.test")
    assert plain.normalized == "a.rao+case7@example.test"  # lossy plus-tag stripping is opt-in
    stripped = normalize_observation("EMAIL", "a.rao+case7@example.test", NormalizationRules(email_strip_plus_tag=True))
    assert stripped.normalized == "a.rao@example.test" and stripped.status == "ASSUMED" and \
        any("lossy" in r for r in stripped.rules)
    name = normalize_observation("PERSON_NAME", "  Zoë\u200b  Ångström ")
    assert name.normalized == "Zoë Ångström" and "key=zoe angstrom" in name.note
    assert S.fold("ZOË   Ångström!") == "zoe angstrom"


# --------------------------------------------------------------------------- 03-07 matching
def test_03_exact_identifier_matching(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    phone = next(e for e in run["entities"] if e["entity_id"] == run["assignments"]["ID:PHONE:+15550101"])
    assert set(phone["raw_variants"]) == {"+15550101", "+1 555 0101"}
    assert phone["match_links"][0]["method"] == "EXACT_NORMALIZED_IDENTIFIER"
    # identifier equality is not identity equality: the phone entity is separate from the person entities
    asha = persons(run, "Asha Rao")[0]
    assert asha["entity_id"] != phone["entity_id"] and asha["entity_id"] in phone["linked_party_entities"]


def test_04_fuzzy_matching_metrics_and_no_name_only_merges():
    assert S.levenshtein_distance("kitten", "sitting") == 3
    assert S.jaro_winkler("martha", "marhta") == pytest.approx(0.9611, abs=1e-3)
    assert S.token_sort_similarity("rao asha", "asha rao") == 1.0
    assert S.token_set_similarity("asha k rao", "asha rao") == pytest.approx(2 / 3)
    assert S.ngram_similarity("night", "nacht") < S.ngram_similarity("night", "nights")
    assert S.soundex("Robert") == S.soundex("Rupert") == "R163"
    assert name_similarity("Priya Sharma", "Priya Sharmaa")[1] == "HIGH"   # transliteration variant
    assert name_similarity("Asha Rao", "A. Rao")[1] == "PARTIAL"
    assert name_similarity("Duarte Suresh", "L. Duarte")[1] == "DISAGREE"  # order-independent family check
    d = score_pair(mention("Priya Nair"), mention("Priya Nair", unit="MEN-00000000000000000002"), P)
    assert d["outcome"] == "AMBIGUOUS_MATCH"  # identical names alone never merge
    scores = next(f for f in d["features"] if f["feature"] == "name")["scores"]
    assert set(scores) >= set(S.ALGORITHMS) and scores["jaro_winkler"] == 1.0


def test_05_candidate_generation_explanations_and_exclusions():
    parties = {f"MEN-{i:020d}": {**mention(f"Asha Rao{'' if i % 2 else 'o'}", ["ID:PHONE:+15550101"],
                                          unit=f"MEN-{i:020d}")} for i in range(30)}
    gen = generate_candidates(parties, {"max_block_size": 10, "neighbourhood_window": 3})
    assert gen["pairs"] and all(keys for keys in gen["pairs"].values())
    windowed = [x for x in gen["exclusions"] if x["criterion"] == "OVERSIZED_BLOCK_SORTED_NEIGHBOURHOOD"]
    assert windowed and windowed[0]["members"] == 30 and "window" in windowed[0]["explanation"]
    assert len(gen["pairs"]) < 30 * 29 // 2  # bounded work, recorded rather than silent
    far = {"MEN-A": mention("Asha Rao", unit="MEN-A", when="2026-01-01T00:00:00+00:00"),
           "MEN-B": mention("Asha Rao", unit="MEN-B", when="2026-06-01T00:00:00+00:00")}
    timed = generate_candidates(far, {"time_window_days": 30})
    assert not timed["pairs"] and timed["exclusions"][0]["criterion"] == "TIME_WINDOW"
    dirty = generate_candidates(parties, dirty={"MEN-00000000000000000001"})
    assert all("MEN-00000000000000000001" in pair for pair in dirty["pairs"])


def test_06_blocking_effectiveness_on_labeled_data():
    m = run_extended(seed=7, people=60, measure_memory=False)
    assert m["candidate_generation_recall"] >= 0.99
    assert m["reduction_ratio"] >= 0.9 and m["candidate_pairs"] < m["all_pairs"]


def test_07_probabilistic_linkage_explained_and_uncalibrated_by_default():
    a = mention("Asha Rao", ["ID:PHONE:+15550101", "ID:IMEI:490154203237518"])
    b = mention("A. Rao", ["ID:PHONE:+15550101"], unit="MEN-00000000000000000002")
    d = score_pair(a, b, P)
    assert d["outcome"] == "HIGH_CONFIDENCE_CANDIDATE" and d["rule"] == "FS_POSTERIOR_WITH_STRONG_IDENTIFIER"
    assert d["probability_basis"] == "MODEL_POSTERIOR_UNCALIBRATED" and d["calibrated_probability"] is None
    weights = {f["feature"]: f["weight"] for f in d["features"]}
    assert d["match_weight"] == pytest.approx(sum(weights.values()), abs=1e-3)
    assert "strong_identifier" in d["matching_attributes"] and d["evidence_refs"]
    calibrator = PlattCalibrator.fit([i / 30 for i in range(30)], [int(i > 15) for i in range(30)], "test labels")
    calibrated = score_pair(a, b, P, calibrator=calibrator)
    assert calibrated["probability_basis"] == "CALIBRATED" and 0 <= calibrated["calibrated_probability"] <= 1


def test_08_missing_attributes_are_not_disagreements():
    a = mention("Asha Rao", ["ID:PHONE:+15550101", "ID:IMEI:490154203237518"])
    b = mention("Asha Rao", ["ID:PHONE:+15550101"], unit="MEN-00000000000000000002")  # no device recorded
    device = next(f for f in score_pair(a, b, P)["features"] if f["feature"] == "device")
    assert device["state"] == "MISSING" and device["weight"] == 0.0


def test_09_conflicting_attributes_are_reported():
    a = mention("Asha Rao", ["ID:PHONE:+15550101", "ID:IMEI:490154203237518"])
    b = mention("Asha Rao", ["ID:PHONE:+15550101", "ID:IMEI:353918050000002"], unit="MEN-00000000000000000002")
    d = score_pair(a, b, P)
    assert "device" in d["conflicting_attributes"]
    assert next(f for f in d["features"] if f["feature"] == "device")["state"] == "DISAGREE"


# --------------------------------------------------------------------------- 10-16 hard cases
def test_10_shared_phone_with_disagreeing_names(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    vikram, meera = persons(run, "Vikram Iyer")[0], persons(run, "Meera Shah")[0]
    assert vikram["entity_id"] != meera["entity_id"]
    kinds = {c["kind"] for c in run["conflicts"] if {vikram["entity_id"], meera["entity_id"]} <= set(c["entity_ids"])}
    assert {"REASSIGNED_IDENTIFIER", "CONFLICTING_OWNERSHIP"} <= kinds


def _case(tmp_path, csv_bytes, name="x.csv"):
    h = Harness(tmp_path)
    assert h.ingest(name, csv_bytes)["status"].startswith("COMPLETED")
    return h, EntityResolutionService(h.engine)


def test_11_shared_financial_account_is_not_identity(tmp_path):
    h, service = _case(tmp_path, b"timestamp,sender_acc,beneficiary_acc,amount,currency,sender_name\n"
                                  b"2026-03-01T10:00:00Z,ACC4455,ACC9,10,INR,Ravi Menon\n"
                                  b"2026-03-01T11:00:00Z,ACC4455,ACC9,10,INR,Kiran Desai\n")
    run = service.resolve(credential=TOKEN, case_id=CASE)
    assert len({e["entity_id"] for e in run["entities"] if e["entity_type"] == "PERSON"}) == 2
    account = next(e for e in run["entities"] if e["entity_type"] == "FINANCIAL_ACCOUNT" and
                   e["canonical_value"] == "ACC4455")
    assert account["status"] == "SHARED_IDENTIFIER" and len(account["linked_party_entities"]) == 2
    h.close()


def test_12_shared_ip_alone_never_merges(tmp_path):
    h, service = _case(tmp_path, b"timestamp,user_handle,target_handle,platform,display_name,ip\n"
                                  b"2026-03-01T10:00:00Z,@ravi_m,@news,X,Ravi Menon,10.77.0.1\n"
                                  b"2026-03-01T10:05:00Z,@ravi_k,@news,X,Ravi Kumar,10.77.0.1\n")
    run = service.resolve(credential=TOKEN, case_id=CASE)
    people = [e for e in run["entities"] if e["entity_type"] == "PERSON"]
    assert len(people) == 2
    d = run["pair_decisions"][0]
    assert d["outcome"] in {"INSUFFICIENT_EVIDENCE", "CONFLICTING_EVIDENCE", "AMBIGUOUS_MATCH"}
    assert d["outcome"] != "HIGH_CONFIDENCE_CANDIDATE"
    h.close()


def test_13_shared_devices(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    handset = next(e for e in run["entities"] if e["entity_id"] == run["assignments"]["ID:IMEI:353918050000002"])
    assert handset["status"] == "SHARED_IDENTIFIER" and handset["usage_patterns"] == ["CONCURRENT_SHARED_USE"]


def test_14_reassigned_identifier_validity_periods(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    usage = run["identifier_usage"]["ID:PHONE:+15550150"]
    assert usage["pattern"] == "SEQUENTIAL_POSSIBLE_REASSIGNMENT" and len(usage["periods"]) == 2
    d = next(d for d in run["pair_decisions"] if {persons(run, "Vikram Iyer")[0]["mention_ids"][0],
                                                  persons(run, "Meera Shah")[0]["mention_ids"][0]} == set(d["pair"]))
    assert d["excluded_identifiers"] and "different periods" in d["excluded_identifiers"][0]["reason"]
    assert d["outcome"] == "CONFLICTING_EVIDENCE"


def test_15_duplicate_records(tmp_path):
    rows = b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n" + \
        b"2026-03-01T10:00:00Z,+15550101,+15550199,10,Asha Rao\n" * 3
    h, service = _case(tmp_path, rows)
    run = service.resolve(credential=TOKEN, case_id=CASE)
    assert len(persons(run, "Asha Rao")) == 1 and len(persons(run, "Asha Rao")[0]["mention_ids"]) == 1
    assert run["input"]["records"] == 1  # exact duplicates were de-duplicated at ingestion, not re-counted
    h.close()


def test_16_no_unchecked_transitive_merging():
    # A~B share phone1, B~C share phone2, but A and C have disagreeing names.
    recs = []
    for i, (name, phones) in enumerate([("Asha Rao", ["+15550101"]), ("A. Rao", ["+15550101", "+15550102"]),
                                        ("Anil Rao", ["+15550102"])]):
        recs.append({"record_id": f"REC-{i}", "case_id": CASE, "evidence_id": "EVD-1", "domain": "CDR",
                     "occurred_at": f"2026-03-0{i + 1}T10:00:00+00:00",
                     "identifiers": [{"type": "PHONE", "value": p, "original": p, "field": "caller_number",
                                      "role": "ACTOR", "status": "OK"} for p in phones],
                     "names": [{"type": "PERSON_NAME", "value": name, "role": "ACTOR", "field": "caller_name"}],
                     "attributes": {}, "raw_fields": {}, "quality": {"duplicate_of": None},
                     "provenance": {"row_sha256": f"{i:064d}"}})
    out = resolve(CASE, recs)
    ids = {m["name"]: e["entity_id"] for e in out["entities"] if e["entity_type"] == "PERSON" for m in e["mentions"]}
    assert ids["Asha Rao"] != ids["Anil Rao"]
    held = [d for d in out["pair_decisions"] if d["rule"] == "TRANSITIVE_CONSISTENCY_CHECK"]
    assert held and held[0]["algorithm_outcome"] == "HIGH_CONFIDENCE_CANDIDATE" and held[0]["outcome"] == \
        "AMBIGUOUS_MATCH"
    assert any(c["kind"] == "TRANSITIVE_MERGE_REFUSED" for c in out["conflicts"])


# --------------------------------------------------------------------------- 17-20 profiles and review
def test_17_canonical_profile_generation(world):
    _, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    asha = persons(run, "Asha Rao")[0]
    assert asha["canonical_name"] == "Asha Rao"  # full form preferred over the initial "A. Rao"
    assert asha["canonical_attributes"]["name_rule"] == "MOST_FREQUENT_FULL_FORM_THEN_SOURCE_RELIABILITY"
    assert set(asha["alternative_attributes"]["names"]) >= {"A. Rao", "Rao Asha"}
    assert "PHONE" in asha["canonical_attributes"]["identifiers"]


def test_18_19_reversible_merge_and_split_with_lineage(world):
    h, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    namesakes = sorted(e["entity_id"] for e in persons(run, "Priya Nair"))
    merge = service.review(credential=TOKEN, case_id=CASE, action="MERGE", entity_ids=namesakes,
                           reason="Same KYC document")
    v2 = service.resolve(credential=TOKEN, case_id=CASE)
    merged = persons(v2, "Priya Nair")
    assert len(merged) == 1 and merged[0]["verification_status"] == "INVESTIGATOR_VERIFIED"
    assert merged[0]["lineage"]["change"] == "MERGED"
    split = service.review(credential=TOKEN, case_id=CASE, action="SPLIT", entity_ids=[merged[0]["entity_id"]],
                           mention_ids=[merged[0]["mention_ids"][0]], reason="Documents differ after all")
    v3 = service.resolve(credential=TOKEN, case_id=CASE)
    assert len(persons(v3, "Priya Nair")) == 2
    service.undo(credential=TOKEN, case_id=CASE, operation_id=split["operation_id"], reason="split was wrong")
    service.undo(credential=TOKEN, case_id=CASE, operation_id=merge["operation_id"], reason="merge was wrong")
    v5 = service.resolve(credential=TOKEN, case_id=CASE)
    assert sorted(e["entity_id"] for e in persons(v5, "Priya Nair")) == namesakes  # ids restored via lineage
    history = service.entity_history(credential=TOKEN, case_id=CASE, entity_id=namesakes[0])
    assert {d["kind"] for d in history["decisions"]} >= {"MERGE", "SPLIT", "UNDO"} or history["versions"]
    assert all(d["applied_in_run_version"] for d in history["decisions"] if d["kind"] in {"MERGE", "SPLIT"})


def test_20_human_review_decisions(world):
    h, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    namesakes = sorted(e["entity_id"] for e in persons(run, "Priya Nair"))
    item = next(r for r in run["review_queue"] if set(r["entity_ids"]) == set(namesakes))
    # REJECT: the pair can never be auto-merged, and the algorithm's view is kept beside the human outcome
    service.review(credential=TOKEN, case_id=CASE, action="REJECT", review_id=item["review_id"],
                   reason="Different fathers' names on KYC")
    v2 = service.resolve(credential=TOKEN, case_id=CASE)
    d = next(d for d in v2["pair_decisions"] if set(d["pair"]) == set(item["units"]))
    assert d["outcome"] == "REJECTED_MATCH" and d["rule"] == "INVESTIGATOR_DECISION" and d["algorithm_outcome"]
    tasks = service.review_tasks(credential=TOKEN, case_id=CASE)["items"]
    assert any(t["review_id"] == item["review_id"] and t["status"] in {"RESOLVED", "OBSOLETE"} for t in tasks)
    # ACCEPT -> verified association
    vikram, meera = persons(v2, "Vikram Iyer")[0], persons(v2, "Meera Shah")[0]
    service.review(credential=TOKEN, case_id=CASE, action="ACCEPT", entity_ids=[vikram["entity_id"],
                                                                                meera["entity_id"]],
                   reason="Alias confirmed by statement",
                   supporting_evidence=[{"evidence_id": vikram["mentions"][0]["evidence_id"],
                                         "record_id": vikram["mentions"][0]["record_id"]}])
    v3 = service.resolve(credential=TOKEN, case_id=CASE)
    joined = persons(v3, "Vikram Iyer")[0]
    assert "Meera Shah" in joined["name_variants"] and joined["verification_status"] == "INVESTIGATOR_VERIFIED"
    assert any(r["status"] == "VERIFIED_BY_INVESTIGATOR" for r in v3["relationships"]["verified"])
    # CORRECT_ATTRIBUTE needs evidence; protected attributes are refused
    asha = persons(v3, "Asha Rao")[0]
    ref = {"evidence_id": asha["mentions"][0]["evidence_id"], "record_id": asha["mentions"][0]["record_id"]}
    with pytest.raises(ValidationFailed, match="supporting evidence"):
        service.review(credential=TOKEN, case_id=CASE, action="CORRECT_ATTRIBUTE", entity_ids=[asha["entity_id"]],
                       attribute="canonical_name", value="Asha K. Rao", reason="KYC spelling")
    with pytest.raises(ValidationFailed, match="protected"):
        service.review(credential=TOKEN, case_id=CASE, action="CORRECT_ATTRIBUTE", entity_ids=[asha["entity_id"]],
                       attribute="religion", value="x", reason="never", supporting_evidence=[ref])
    with pytest.raises(ValidationFailed):  # evidence must belong to the reviewed entity
        service.review(credential=TOKEN, case_id=CASE, action="CORRECT_ATTRIBUTE", entity_ids=[asha["entity_id"]],
                       attribute="canonical_name", value="X", reason="bad",
                       supporting_evidence=[{"evidence_id": "EVD-OTHER", "record_id": "REC-OTHER"}])
    service.review(credential=TOKEN, case_id=CASE, action="CORRECT_ATTRIBUTE", entity_ids=[asha["entity_id"]],
                   attribute="canonical_name", value="Asha K. Rao", reason="KYC spelling", supporting_evidence=[ref])
    # DISPUTE and REQUEST_EVIDENCE
    service.review(credential=TOKEN, case_id=CASE, action="DISPUTE", entity_ids=[asha["entity_id"]],
                   reason="Seizure memo contradicts the bank KYC")
    with pytest.raises(ValidationFailed):
        service.review(credential=TOKEN, case_id=CASE, action="REQUEST_EVIDENCE", entity_ids=[asha["entity_id"]],
                       reason="need KYC", gap={"bad_field": "x"})
    service.review(credential=TOKEN, case_id=CASE, action="REQUEST_EVIDENCE", entity_ids=[asha["entity_id"]],
                   reason="Need the bank KYC file", gap={"target_type": "BANK_ACCOUNT", "target_value": "ACC778801",
                                                         "dataset_type": "BANK"})
    v4 = service.resolve(credential=TOKEN, case_id=CASE)
    asha4 = next(e for e in v4["entities"] if e["entity_id"] == asha["entity_id"])
    assert asha4["canonical_name"] == "Asha K. Rao" and asha4["canonical_attributes"]["name_rule"] == \
        "INVESTIGATOR_CORRECTION"
    assert asha4["verification_status"] == "DISPUTED" and v4["relationships"]["disputed"]
    assert v4["evidence_requests"][0]["gap"]["target_value"] == "ACC778801"
    with pytest.raises(ValidationFailed):
        service.review(credential=TOKEN, case_id=CASE, action="EXPLODE", entity_ids=[], reason="x")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        h.repo.connection.execute("UPDATE trinetra_er_review_actions SET reason='x'")
    actions = [e.action for e in h.audit.get_events_for_entity(CASE)]
    assert {"ENTITY_REVIEW_ACCEPT", "ENTITY_REVIEW_REJECT", "ENTITY_REVIEW_CORRECT_ATTRIBUTE",
            "ENTITY_REVIEW_DISPUTE", "ENTITY_REVIEW_REQUEST_EVIDENCE"} <= set(actions)


def test_20b_review_tasks_reopen_when_evidence_changes(world):
    h, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    namesakes = sorted(e["entity_id"] for e in persons(run, "Priya Nair"))
    item = next(r for r in run["review_queue"] if set(r["entity_ids"]) == set(namesakes))
    assert next(t for t in service.review_tasks(credential=TOKEN, case_id=CASE)["items"]
                if t["review_id"] == item["review_id"])["status"] == "OPEN"
    service.review(credential=TOKEN, case_id=CASE, action="REJECT", review_id=item["review_id"],
                   reason="Different people per KYC")
    service.resolve(credential=TOKEN, case_id=CASE)
    status = {t["review_id"]: t["status"] for t in service.review_tasks(credential=TOKEN, case_id=CASE)["items"]}
    assert status[item["review_id"]] in {"RESOLVED", "OBSOLETE"}
    # new evidence: one "Priya Nair" record uses the second namesake's phone and the first one's handset
    h.ingest("new.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name,imei\n"
                        b"2026-03-02T15:00:00Z,+15550171,+15550199,10,Priya Nair,353918050000010\n")
    after = service.resolve(credential=TOKEN, case_id=CASE)
    still = persons(after, "Priya Nair")
    assert len({e["entity_id"] for e in still}) == 2  # the investigator's rejection is not silently overridden
    status = {t["review_id"]: t["status"] for t in service.review_tasks(credential=TOKEN, case_id=CASE)["items"]}
    reopened = [rid for rid, s in status.items() if s in {"REOPENED", "OPEN"}]
    assert reopened  # the changed evidence is put back in front of a reviewer
    assert any(d["rule"] == "TRANSITIVE_CONSISTENCY_CHECK" or d["rule"] == "INVESTIGATOR_DECISION"
               for d in after["pair_decisions"])


# --------------------------------------------------------------------------- 21-26 provenance, versions, access
def test_21_evidence_provenance(world):
    h, service = world
    run = service.resolve(credential=TOKEN, case_id=CASE)
    stored = {r["record_id"]: r["provenance"]["row_sha256"] for r in h.engine.case_records(CASE, True)}
    for e in run["entities"]:
        for ref in e.get("mentions") or e.get("source_refs"):
            assert stored[ref["record_id"]] == ref["row_sha256"] and ref["case_id"] == CASE
    asha = persons(run, "Asha Rao")[0]
    page = service.entity_evidence(credential=TOKEN, case_id=CASE, entity_id=asha["entity_id"], limit=2)
    assert page["total"] == len(asha["mentions"]) and len(page["evidence_refs"]) == 2
    assert all(stored[r["record_id"]] == r["row_sha256"] for r in page["evidence_refs"])
    for d in run["pair_decisions"]:
        assert all(stored[r["record_id"]] == r["row_sha256"] for r in d["evidence_refs"])


def test_22_incremental_resolution(world):
    h, service = world
    first = service.resolve(credential=TOKEN, case_id=CASE)
    h.ingest("more.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name,imei\n"
                         b"2026-03-09T10:00:00Z,+15550101,+15550111,5,Asha Rao,490154203237518\n"
                         b"2026-03-09T11:00:00Z,+15550190,+15550111,5,Tomas Hale,353918050000099\n")
    inc = service.resolve(credential=TOKEN, case_id=CASE)
    assert inc["summary"]["incremental"] and inc["summary"]["reused_pairs"] > 0
    full = service.resolve(credential=TOKEN, case_id=CASE, mode="full")
    assert full["unchanged"]  # same inputs: incremental result equals the full result
    part = lambda o: sorted(sorted(e.get("mention_ids") or e.get("units")) for e in o["entities"])  # noqa: E731
    assert part(inc) == part(resolve(CASE, h.engine.case_records(CASE)))
    asha_before, asha_after = persons(first, "Asha Rao")[0], persons(inc, "Asha Rao")[0]
    assert asha_after["entity_id"] == asha_before["entity_id"] and asha_after["entity_version"] == 2
    status = service.status(credential=TOKEN, case_id=CASE)
    assert status["up_to_date"] and status["executions"][0]["mode"] in {"INCREMENTAL", "FULL"}


def test_23_entity_versioning_and_retention(tmp_path):
    h = Harness(tmp_path)
    h.ingest("cdr.csv", CDR)
    service = EntityResolutionService(h.engine, retention_versions=2)
    v1 = service.resolve(credential=TOKEN, case_id=CASE)
    unchanged = {e["entity_id"]: e["entity_version"] for e in v1["entities"]}
    for i in range(3):
        h.ingest(f"x{i}.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n" +
                 f"2026-03-1{i}T10:00:00Z,+1555077{i}0,+15550199,5,Person {chr(65 + i)} Test\n".encode())
        latest = service.resolve(credential=TOKEN, case_id=CASE)
    assert latest["version"] == 4
    same = [e for e in latest["entities"] if e["entity_id"] in unchanged and e["lineage"]["change"] == "UNCHANGED"]
    assert same and all(e["entity_version"] == unchanged[e["entity_id"]] for e in same)
    with pytest.raises(NotFound, match="pruned"):
        service.list_entities(credential=TOKEN, case_id=CASE, version=1)
    assert service.list_entities(credential=TOKEN, case_id=CASE, version=4)
    assert h.repo.connection.execute("SELECT count(*) FROM trinetra_er_runs WHERE case_id=?", (CASE,)).fetchone()[0] == 4
    with pytest.raises(sqlite3.DatabaseError):
        h.repo.connection.execute("DELETE FROM trinetra_er_lineage")
    h.close()


def test_24_concurrent_entity_updates(world):
    h, service = world
    service.resolve(credential=TOKEN, case_id=CASE)
    errors, results = [], []

    def worker(i):
        try:
            if i % 2:
                results.append(service.resolve(credential=TOKEN, case_id=CASE, mode="full")["version"])
            else:
                run = service._latest(TOKEN, CASE)
                ids = sorted(e["entity_id"] for e in persons(run, "Priya Nair"))
                if len(ids) == 2:
                    service.review(credential=TOKEN, case_id=CASE, action="DISPUTE", entity_ids=ids[:1],
                                   reason=f"note {i}")
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    versions = [r["version"] for r in h.repo.connection.execute("SELECT version FROM trinetra_er_runs WHERE case_id=?",
                                                                (CASE,))]
    assert len(versions) == len(set(versions))
    dupes = h.repo.connection.execute("SELECT run_version, entity_id, count(*) n FROM trinetra_er_entities "
                                      "GROUP BY case_id, run_version, entity_id HAVING n > 1").fetchall()
    assert not dupes


def test_25_case_level_authorization(world):
    _, service = world
    service.resolve(credential=TOKEN, case_id=CASE)
    with pytest.raises(AuthenticationRequired):
        service.list_entities(credential="forged", case_id=CASE)
    with pytest.raises(AuthorizationDenied):
        service.list_entities(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthorizationDenied):
        service.review(credential=TOKEN, case_id=OTHER_CASE, action="DISPUTE", entity_ids=["ENT-X"], reason="x")
    with pytest.raises(AuthorizationDenied):
        service.resolve(credential=TOKEN, case_id=OTHER_CASE)


def test_26_cross_case_isolation(world):
    h, service = world
    h.ingest("other.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                          b"2026-03-01T10:00:00Z,+15550101,+15550199,10,Asha Rao\n", case=OTHER_CASE, token=SECOND)
    mine = service.resolve(credential=TOKEN, case_id=CASE)
    theirs = service.resolve(credential=SECOND, case_id=OTHER_CASE)
    my_records = {r["record_id"] for r in h.engine.case_records(CASE, True)}
    for e in mine["entities"]:
        assert all(r["record_id"] in my_records for r in (e.get("mentions") or e.get("source_refs")))
    assert not set(mine["assignments"].values()) & set(theirs["assignments"].values()) or \
        all(e["case_id"] == OTHER_CASE for e in theirs["entities"])
    with pytest.raises(NotFound):
        service.get_entity(credential=TOKEN, case_id=CASE, entity_id=theirs["entities"][0]["entity_id"])


# --------------------------------------------------------------------------- 27-29 orchestration, API, cancellation
def test_27_orchestration_integration(tmp_path):
    from tests.test_trinetra_orchestration import SETTLED, wait
    h = Harness(tmp_path, retry_backoff_seconds=0.01)
    for name, raw in (("cdr.csv", CDR), ("bank.csv", BANK), ("social.csv", SOCIAL)):
        h.ingest(name, raw)
    fusion = FusionService(h.engine)
    resolution = EntityResolutionService(h.engine, registry=fusion.registry)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=resolution, settings=h.settings)
    try:
        spec = orc.catalog.describe("A03-ENTITY-RESOLUTION")
        assert spec["depends_on"] == ["DIGITAL_FOOTPRINT_FUSION"] and spec["status"]["state"] == "AVAILABLE"
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "M05 integration"})["workflow_id"], states=SETTLED)
        tasks = {t["step_id"]: t for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
        assert tasks["entity_resolution"]["state"] == "COMPLETED"
        assert tasks["entity_resolution"]["started_at"] >= tasks["footprint_fusion"]["finished_at"]
        result = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["entity_resolution"]
        interface = result["artifacts"]["entity_interface"]
        assert interface["consumer"].startswith("Link Analysis") and interface["er_run_version"] == 1
        assert any(f["kind"].startswith("ENTITY_") and f["status"] == "CONTRADICTED" for f in result["findings"])
        kinds = {e["event_type"] for e in orc.engine.list_events(credential=TOKEN, workflow_id=wf["workflow_id"],
                                                                 limit=500)}
        assert {"ENTITY_MATCH_PROPOSED", "ENTITY_CONFLICT_DETECTED", "ENTITY_REVIEW_REQUIRED",
                "ENTITY_RESOLUTION_COMPLETED"} <= kinds
        assert orc.context.snapshot(CASE)["context"]["entities"]["er_run_version"] == 1
        # rejecting an ambiguous-merge approval records a REJECT decision for the next run
        approval = next(a for a in orc.approvals.list(credential=TOKEN, case_id=CASE, status="PENDING")["items"]
                        if a["kind"] == "AMBIGUOUS_ENTITY_MERGE")
        decided = orc.engine.decide_approval(credential=TOKEN, approval_id=approval["approval_id"],
                                             decision="REJECTED", comment="different people")
        assert decided["decision"]["action_result"]["er_action_id"].startswith("ERA-")
        incremental = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "after review",
            "parameters": {"er_mode": "incremental"}})["workflow_id"], states=SETTLED)
        er2 = orc.engine.get_results(credential=TOKEN, workflow_id=incremental["workflow_id"])["results"][
            "entity_resolution"]
        assert er2["artifacts"]["er_run_version"] == 2
    finally:
        orc.close()
        h.close()


def test_28_api_integration(world):
    h, service = world
    client = TestClient(create_app(engine=h.engine, resolution=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}"
    assert client.post(f"{base}/entity-resolution/run", json={"mode": "bogus"}, headers=auth).status_code == 422
    run = client.post(f"{base}/entity-resolution/run", json={"mode": "full"}, headers=auth)
    assert run.status_code == 201 and run.json()["version"] == 1
    status = client.get(f"{base}/entity-resolution/status", headers=auth).json()
    assert status["latest_version"] == 1 and status["up_to_date"]
    page = client.get(f"{base}/entities?entity_type=PERSON&limit=2", headers=auth)
    assert page.status_code == 200 and len(page.json()) == 2 and int(page.headers["X-Total-Count"]) > 2
    found = client.get(f"{base}/entities?q=asha&entity_type=PERSON", headers=auth).json()
    assert found and all("asha" in e["canonical_name"].lower() for e in found)
    eid = found[0]["entity_id"]
    assert client.get(f"{base}/entities/{eid}", headers=auth).json()["entity_id"] == eid
    assert client.get(f"{base}/entities/{eid}/evidence?limit=1", headers=auth).json()["total"] >= 1
    assert client.get(f"{base}/entities/{eid}/history", headers=auth).json()["versions"]
    cands = client.get(f"{base}/entity-resolution/candidates?outcome=AMBIGUOUS_MATCH", headers=auth).json()
    assert cands["items"] and "comparison" in cands["items"][0]
    assert client.get(f"{base}/entity-resolution/candidates?outcome=NOPE", headers=auth).status_code == 422
    assert client.get(f"{base}/entity-resolution/conflicts", headers=auth).json()["total"] > 0
    tasks = client.get(f"{base}/entity-resolution/review-tasks?status=OPEN", headers=auth).json()
    assert tasks["items"]
    review = client.post(f"{base}/entity-resolution/review", headers=auth,
                         json={"action": "REQUEST_EVIDENCE", "review_id": tasks["items"][0]["review_id"],
                               "reason": "need more"})
    assert review.status_code == 201
    assert client.post(f"{base}/entity-resolution/review", headers=auth,
                       json={"action": "REJECT", "reason": "x", "hack": 1}).status_code == 422
    assert client.get(f"{base}/entities?limit=9999", headers=auth).status_code == 422
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/entity-resolution/status", headers=auth).status_code == 403
    assert client.get(f"{base}/entities").status_code == 401
    assert "/api/trinetra/v1/cases/{case_id}/entity-resolution/review" in client.get("/openapi.json").json()["paths"]


def test_29_cancellation_and_recovery(world):
    h, service = world
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        if calls["n"] > 1:
            raise TaskCancelled("cancelled by test")

    user = h.auth.authenticate(TOKEN)
    with pytest.raises(TaskCancelled):
        service.resolve_for(user, CASE, should_stop=stop)
    assert h.repo.connection.execute("SELECT count(*) FROM trinetra_er_runs").fetchone()[0] == 0  # nothing partial
    assert service.resolve(credential=TOKEN, case_id=CASE)["version"] == 1  # a normal run recovers


# --------------------------------------------------------------------------- security, evaluation
def test_security_log_masking_and_no_raw_evidence_in_logs(world):
    import io
    import logging

    from dfap.trinetra.log import configure_logging, get_logger, mask_identifiers
    assert "5550101" not in mask_identifiers("caller +1 555 0101") and "a***@example.test" in \
        mask_identifiers("from asha.rao@example.test")
    stream = io.StringIO()
    configure_logging(stream=stream)
    get_logger("test").warning("matched asha.rao@example.test via +15550101")
    text = stream.getvalue()
    assert "asha.rao@example.test" not in text and "+15550101" not in text
    logging.getLogger("trinetra").handlers.clear()


def test_labeled_evaluation_safety_targets():
    for seed in (7, 23):
        m = run_extended(seed=seed, people=60, measure_memory=False)
        assert m["precision"] >= 0.99 and m["pairwise_false_merge_rate"] <= 0.0005
        assert m["recall_including_review_queue"] >= 0.9 and m["candidate_generation_recall"] >= 0.99
        assert not m["false_merges_by_truth_prefix"]  # no namesake, household, joint-account or NAT merges


def test_synthetic_records_scale_path_is_consistent():
    recs = synthetic_records(3, 120, case_id=CASE)
    out = resolve(CASE, recs)
    m = evaluate_extended(out, recs)
    assert m["precision"] >= 0.99 and out["summary"]["entities"] > 0
