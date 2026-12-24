"""Module 09 Timeline Reconstruction Agent: time-zone and precision model, unified multi-source timeline,
duplicates, conflicting timestamps, source clock offsets, alternative timelines, partial ordering,
untimed rows, evidence gaps (LDRA-shaped), entity association and relationships, incremental versions,
authorization and case isolation, orchestration, API and exports.

All data is synthetic (dfap.trinetra.timeline.synthetic).
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.evidence.normalize import normalize_timestamp
from dfap.trinetra.evidence.schema import IngestionOptions
from dfap.trinetra.fusion.service import FusionService
from dfap.trinetra.orchestration.adapters import EvidenceGap
from dfap.trinetra.resolution.service import EntityResolutionService
from dfap.trinetra.timeline.model import time_model
from dfap.trinetra.timeline.service import TimelineService
from dfap.trinetra.timeline.synthetic import generate, ingest
from tests.trinetra_fixtures import CASE, OTHER_CASE, SECOND, TOKEN, Harness


def _resolve(h, case=CASE, token=TOKEN):
    fusion = FusionService(h.engine)
    fusion.run(credential=token, case_id=case)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    er.resolve(credential=token, case_id=case)
    return fusion, er


@pytest.fixture(scope="module")
def case(tmp_path_factory):
    h = Harness(tmp_path_factory.mktemp("timeline"))
    files, meta = generate()
    ingest(h, files)
    before = {r["record_id"]: json.dumps(r, sort_keys=True) for r in h.engine.case_records(CASE, True)}
    fusion, er = _resolve(h)
    service = TimelineService(h.engine)
    service.run(credential=TOKEN, case_id=CASE)
    yield h, service, meta, before, er
    h.close()


def _tm(original, zone=None, **record):
    n = normalize_timestamp(original, zone)
    return time_model({"occurred_at": n.value, "timestamp": {"original": original, "status": n.status, "note": n.note,
                                                            "source_field": "timestamp"}, "attributes": {}, **record}, zone)


# --------------------------------------------------------------------------- time model
def test_time_zone_conversion_precision_and_ambiguity():
    t = _tm("2026-10-20T10:00:00+05:30")
    assert (t["start_utc"], t["certainty"], t["original_offset"], t["zone_basis"]) == \
        ("2026-10-20T04:30:00Z", "EXACT", "+05:30", "EXPLICIT_OFFSET")
    t = _tm("2026-10-20 10:15:07", "Asia/Kolkata")
    assert t["start_utc"] == "2026-10-20T04:45:07Z" and t["certainty"] == "EXACT"
    assert t["declared_source_timezone"] == "Asia/Kolkata" and t["original"] == "2026-10-20 10:15:07"
    t = _tm("2026-10-20 10:15:07")
    assert "TIMEZONE_UNDECLARED" in t["flags"] and t["certainty"] == "APPROXIMATE"
    assert (t["earliest_utc"], t["latest_utc"]) == ("2026-10-19T20:15:07Z", "2026-10-20T22:15:08Z")
    t = _tm("2026-10-25 01:30:00", "Europe/London")  # clocks go back: this local time occurs twice
    assert "AMBIGUOUS_LOCAL_TIME" in t["flags"] and t["latest_utc"] > "2026-10-25T01:30:00Z"
    t = _tm("2026-03-29 01:30:00", "Europe/London")  # clocks go forward: this local time does not exist
    assert t["flags"] == ["NONEXISTENT_LOCAL_TIME"]
    t = _tm("2026-10-20", "Asia/Kolkata")
    assert t["precision"] == "DAY" and t["certainty"] == "APPROXIMATE"
    assert (t["earliest_utc"], t["latest_utc"]) == ("2026-10-19T18:30:00Z", "2026-10-20T18:30:00Z")
    assert _tm("1792483200")["original_offset"] == "EPOCH_UTC"
    assert _tm("2026-10-20 10:15", "Asia/Kolkata")["precision"] == "MINUTE"
    bad = _tm("2026-10-20T10:00:00Z", attributes={"end_timestamp": "2026-10-20T09:00:00Z"})
    assert "END_BEFORE_START" in bad["flags"]


# --------------------------------------------------------------------------- construction
def test_unified_timeline_preserves_original_evidence(case):
    h, service, _, before, _ = case
    out = service.output_internal(CASE)
    after = {r["record_id"]: json.dumps(r, sort_keys=True) for r in h.engine.case_records(CASE, True)}
    assert before == after  # records are read, never modified
    items = service.timeline(credential=TOKEN, case_id=CASE, limit=1000)["items"]
    assert len(items) == len(after) == out["summary"]["events"]  # one event per accepted record; none invented
    assert [e["time"]["start_utc"] for e in items] == sorted(e["time"]["start_utc"] for e in items)
    assert {e["domain"] for e in items} == {"CDR", "FINANCIAL", "IPDR"}
    stored = {r["record_id"]: r for r in h.engine.case_records(CASE, True)}
    for e in items:
        rec = stored[e["evidence_ref"]["record_id"]]
        assert e["evidence_ref"]["row_sha256"] == rec["provenance"]["row_sha256"]
        assert e["time"]["original"] == rec["timestamp"]["original"]


def test_duplicates_conflicts_clock_offset_and_alternatives(case):
    _, service, meta, _, _ = case
    out = service.output_internal(CASE)
    dups = [d for d in out["duplicates"] if d["kind"] == "SAME_EVENT_TWO_SOURCES"]
    assert len(dups) == meta["duplicates"] and all(abs(d["difference_seconds"]) <= 120 for d in dups)
    unexplained = [c for c in out["conflicts"] if c["explained_by"] is None]
    explained = [c for c in out["conflicts"] if c["explained_by"]]
    assert len(unexplained) == meta["conflicts"] and len(explained) == meta["handset_calls"]
    assert {abs(c["difference_seconds"]) for c in unexplained} == {meta["conflict_offset_seconds"]}
    assert all(len(c["alternatives"]) == 2 and c["alternatives"][0]["original"] for c in unexplained)
    [clock] = out["clock_findings"]
    assert clock["median_offset_seconds"] == meta["handset_offset_seconds"] and clock["consistent_with_timezone_offset"]
    assert clock["later_source_zone_basis"] == "UNDECLARED_ASSUMED_UTC"
    alts = {a["basis"]: a for a in out["alternative_timelines"]}
    shifted = alts["SOURCE_CLOCK_OFFSET_HYPOTHESIS"]
    assert shifted["events_affected"] == meta["handset_calls"] and "hypothesis" in shifted["hypothesis"]
    sum_alt = sum(1 for a in out["alternative_timelines"] if a["basis"] == "CONFLICTING_SOURCE_TIMES")
    assert sum_alt == meta["conflicts"]
    event = service.event(credential=TOKEN, case_id=CASE, event_id=unexplained[0]["events"][0])
    assert event["related"]["conflicts"][0]["conflict_id"] == unexplained[0]["conflict_id"]


def test_exact_duplicates_from_ingestion_are_linked(tmp_path):
    h = Harness(tmp_path)
    raw = b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n2026-10-20T10:00:00Z,+15550001,+15550002,60,A B\n"
    h.ingest("a.csv", raw)
    h.ingest("copy.csv", raw + b"2026-10-20T11:00:00Z,+15550001,+15550002,61,A B\n")
    out = TimelineService(h.engine)
    out.run(credential=TOKEN, case_id=CASE)
    dups = out.output_internal(CASE)["duplicates"]
    assert [d["kind"] for d in dups] == ["M02_CROSS_SOURCE"] and dups[0]["difference_seconds"] == 0
    h.close()


def test_partial_ordering_and_untimed_rows(case):
    _, service, meta, _, _ = case
    out = service.output_internal(CASE)
    bank = service.timeline(credential=TOKEN, case_id=CASE, domain="FINANCIAL")["items"]
    day = [e for e in bank if e["time"]["precision"] == "DAY"]
    assert len(day) == 2 and all(e["time"]["certainty"] == "APPROXIMATE" for e in day)
    assert all(e["ordering"]["ordering_basis"] == "UNRESOLVED" and e["ordering"]["group_size"] > 1 for e in day)
    assert out["unordered_groups"] and all(g["approximate_events"] >= 1 for g in out["unordered_groups"])
    untimed = service.section(credential=TOKEN, case_id=CASE, name="untimed")["items"]
    assert len(untimed) == meta["untimed_bank_rows"]
    assert all(u["time"]["certainty"] == "UNKNOWN" and u["evidence_ref"]["record_id"] is None for u in untimed)
    ambiguous = service.timeline(credential=TOKEN, case_id=CASE, flag="AMBIGUOUS_LOCAL_TIME")["items"]
    assert len(ambiguous) == 1 and ambiguous[0]["time"]["original"] == meta["ambiguous_local"]


def test_evidence_gaps_are_structured_and_ldra_shaped(case):
    _, service, meta, _, _ = case
    gaps = service.section(credential=TOKEN, case_id=CASE, name="gaps")["items"]
    kinds = {g["kind"] for g in gaps}
    assert {"MISSING_TIMESTAMP", "TIMEZONE_UNDECLARED", "SOURCE_COVERAGE_GAP"} <= kinds
    [cov] = [g for g in gaps if g["kind"] == "SOURCE_COVERAGE_GAP"]
    assert cov["start_utc"][:10] == meta["gap_days"][0] and cov["missing_days"] == len(meta["gap_days"])
    assert cov["covered_by_other_sources"] == []
    assert cov["ldra_candidates"]
    for c in cov["ldra_candidates"]:
        assert c["provider_id"] is None and c["status"] == "NEEDS_PROVIDER_AND_HUMAN_REVIEW"
        # once an investigator supplies the provider, the candidate satisfies M10's LDRA input contract
        EvidenceGap(**{**{k: v for k, v in c.items() if k != "status"}, "provider_id": "provider-to-be-chosen"})
    [untimed] = [g for g in gaps if g["kind"] == "MISSING_TIMESTAMP"]
    assert untimed["rows"] == meta["untimed_bank_rows"] and untimed["source_name"] == "tl_bank.csv"
    assert [g["source_name"] for g in gaps if g["kind"] == "TIMEZONE_UNDECLARED"] == ["tl_handset.csv"]
    assert service.ldra_gaps(CASE) == [g for g in gaps if g["ldra_candidates"]]


def test_entity_association_groups_and_relationships(case):
    h, service, _, _, er = case
    out = service.output_internal(CASE)
    rels = out["relations"]
    assert rels and all("not shown to cause" in r["statement"] for r in rels)
    events = {e["event_id"]: e for e in service.timeline(credential=TOKEN, case_id=CASE, limit=1000)["items"]}
    for r in rels:
        a, b = events[r["first"]], events[r["then"]]
        assert a["time"]["latest_utc"] < b["time"]["earliest_utc"] and r["gap_seconds"] > 0
        assert set(r["entities"]) <= {a["entities"]["actor"], *a["entities"]["counterparts"]}
    actor = next(e["entities"]["actor"] for e in events.values() if e["entities"]["actor"])
    mine = service.timeline(credential=TOKEN, case_id=CASE, entity_id=actor, limit=1000)["items"]
    assert mine and all(actor in (e["entities"]["actor"], *e["entities"]["counterparts"]) for e in mine)
    assert {g["mode"] for g in out["groups"]} == {"entity_session"}
    v2 = service.run(credential=TOKEN, case_id=CASE, parameters={"group_by": "entity_day"})
    assert {g["mode"] for g in service.output_internal(CASE, v2["version"])["groups"]} == {"entity_day"}
    with pytest.raises(ValidationFailed):
        service.run(credential=TOKEN, case_id=CASE, parameters={"group_by": "by_mood"})


# --------------------------------------------------------------------------- incremental, integrity, isolation
def test_incremental_versions_and_revision_history(tmp_path):
    h = Harness(tmp_path)
    files, _ = generate(seed=3)
    ingest(h, files)
    fusion, er = _resolve(h)
    service = TimelineService(h.engine)
    v1 = service.run(credential=TOKEN, case_id=CASE)
    assert v1["version"] == 1 and service.run(credential=TOKEN, case_id=CASE)["unchanged"]
    h.ingest("late.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                         b"2026-11-05T10:00:00Z,+15550077777,+15550088888,30,Late Caller\n")
    er.resolve(credential=TOKEN, case_id=CASE)
    v2 = service.run(credential=TOKEN, case_id=CASE)
    assert v2["version"] == 2 and v2["parent_version"] == 1
    assert v2["delta"]["events_added"] == 1 and v2["delta"]["events_removed"] == 0
    assert v2["delta"]["groups_reused"] > 0 and v2["delta"]["groups_recalculated"] >= 1
    assert service.summary(credential=TOKEN, case_id=CASE, version=1)["summary"]["events"] == \
        v2["summary"]["events"] - 1
    assert [v["version"] for v in service.versions(credential=TOKEN, case_id=CASE)] == [1, 2]
    for sql in ("UPDATE trinetra_timeline_runs SET output='{}'", "DELETE FROM trinetra_timeline_events",
                "UPDATE trinetra_timeline_event_entities SET role='X'"):
        with pytest.raises(sqlite3.DatabaseError):
            h.repo.connection.execute(sql)
    audit = " ".join(str(tuple(r)) for r in h.repo.connection.execute("SELECT * FROM audit"))
    assert audit.count("TIMELINE_VERSION_CREATED") == 2
    with pytest.raises(ValidationFailed, match="no longer the latest"):
        service.run_for(h.auth.authenticate(TOKEN), CASE, expected_er_version=1)
    h.close()


def test_authorization_and_case_isolation(tmp_path):
    h = Harness(tmp_path)
    service = TimelineService(h.engine)
    raw = b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n2026-10-20T10:00:00Z,+15550001,+15550002,60,A B\n"
    h.ingest("one.csv", raw)
    h.ingest("two.csv", raw.replace(b"+15550002", b"+15550003"), case=OTHER_CASE, token=SECOND)
    service.run(credential=TOKEN, case_id=CASE)
    service.run(credential=SECOND, case_id=OTHER_CASE)
    with pytest.raises(AuthorizationDenied):
        service.timeline(credential=TOKEN, case_id=OTHER_CASE)
    with pytest.raises(AuthenticationRequired):
        service.summary(credential="forged", case_id=CASE)
    other = service.timeline(credential=SECOND, case_id=OTHER_CASE)["items"]
    mine = service.timeline(credential=TOKEN, case_id=CASE)["items"]
    assert {e["evidence_ref"]["case_id"] for e in other} == {OTHER_CASE}
    assert not {e["event_id"] for e in other} & {e["event_id"] for e in mine}
    with pytest.raises(NotFound):
        service.event(credential=TOKEN, case_id=CASE, event_id=other[0]["event_id"])
    with pytest.raises(NotFound):
        TimelineService(h.engine).summary(credential=TOKEN, case_id="CASE-2026-001", version=99)
    h.close()


# --------------------------------------------------------------------------- orchestration, API, export
def test_orchestration_integration(tmp_path):
    from dfap.trinetra.orchestration import build_orchestration
    from tests.test_trinetra_orchestration import SETTLED, wait

    h = Harness(tmp_path)
    ingest(h, generate()[0])
    fusion = FusionService(h.engine)
    er = EntityResolutionService(h.engine, registry=fusion.registry, fusion=fusion)
    orc = build_orchestration(ingestion=h.engine, fusion=fusion, resolution=er, settings=h.settings)
    try:
        assert orc.catalog.describe("A11-TIMELINE-RECONSTRUCTION")["status"]["state"] == "AVAILABLE"
        wf = wait(orc.engine, orc.engine.create_workflow(credential=TOKEN, request={
            "case_id": CASE, "workflow": "STANDARD_INVESTIGATION", "objective": "M09 integration"})["workflow_id"], states=SETTLED,
            timeout=120)
        tasks = {t["step_id"]: t for t in orc.engine.list_tasks(credential=TOKEN, workflow_id=wf["workflow_id"])}
        assert tasks["timeline_reconstruction"]["state"] == "COMPLETED"
        assert tasks["timeline_reconstruction"]["started_at"] >= tasks["entity_resolution"]["finished_at"]
        out = orc.engine.get_results(credential=TOKEN, workflow_id=wf["workflow_id"])["results"]["timeline_reconstruction"]
        assert out["artifacts"]["timeline_version"] == 1 and out["artifacts"]["ldra_gap_candidates"] >= 1
        kinds = {f["kind"] for f in out["findings"]}
        assert {"TIMELINE_CLOCK_OFFSET", "TIMELINE_CONFLICTING_TIMESTAMP", "TIMELINE_GAP_SOURCE_COVERAGE_GAP"} <= kinds
        assert all(f["evidence_refs"] for f in out["findings"])
        events = [e["event_type"] for e in orc.engine.list_events(credential=TOKEN, workflow_id=wf["workflow_id"],
                                                                   limit=500)]
        assert "TIMELINE_UPDATED" in events
        assert orc.context.snapshot(CASE)["context"]["timeline"]
    finally:
        orc.close()
        h.close()


def test_api_filters_details_and_exports(case):
    h, service, _, _, _ = case
    client = TestClient(create_app(engine=h.engine, timeline=service))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    base = f"/api/trinetra/v1/cases/{CASE}/timeline"
    assert client.get(base).status_code == 401
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/timeline", headers=auth).status_code == 403
    window = client.get(f"{base}?start=2026-10-14T00:00:00Z&end=2026-10-14T23:59:59Z&event_type=CALL",
                        headers=auth).json()
    assert window["total"] > 0 and all(e["event_type"] == "CALL" for e in window["items"])
    assert all(e["time"]["latest_utc"] >= "2026-10-14" and e["time"]["earliest_utc"] <= "2026-10-14T23:59:59Z"
               for e in window["items"])
    assert client.get(f"{base}?certainty=APPROXIMATE", headers=auth).json()["total"] >= 3
    eid = window["items"][0]["event_id"]
    detail = client.get(f"{base}/events/{eid}", headers=auth).json()
    assert detail["evidence"]["provenance"]["row_sha256"] == detail["evidence_ref"]["row_sha256"]
    assert detail["evidence"]["timestamp"]["original"] == detail["time"]["original"]
    for name in ("conflicts", "duplicates", "clock-findings", "alternatives", "unordered", "groups", "relations",
                 "gaps", "untimed"):
        assert client.get(f"{base}/{name}?limit=5", headers=auth).status_code == 200, name
    assert client.get(f"{base}/nope", headers=auth).status_code == 404
    assert client.get(f"{base}/summary", headers=auth).json()["summary"]["conflicts"] >= 2
    exported = client.get(f"{base}/export?format=json", headers=auth)
    assert exported.status_code == 200 and exported.headers["content-type"].startswith("application/json")
    import hashlib
    assert hashlib.sha256(exported.content).hexdigest() == exported.headers["x-content-sha256"]
    body = exported.json()
    assert body["events"] and body["conflicts"] and body["gaps"] and body["alternative_timelines"]
    rows = list(csv.DictReader(io.StringIO(client.get(f"{base}/export?format=csv", headers=auth).text)))
    assert len(rows) == len(body["events"]) and rows[0]["original_timestamp"] and rows[0]["row_sha256"]
    assert client.get(f"{base}/export?format=xml", headers=auth).status_code == 422
    assert client.get(f"{base}?start=yesterday", headers=auth).status_code == 422
    audit = " ".join(str(tuple(r)) for r in h.repo.connection.execute("SELECT * FROM audit"))
    assert audit.count("TIMELINE_EXPORTED") >= 2


def test_declared_zone_option_is_preserved(tmp_path):
    h = Harness(tmp_path)
    h.ingest("ist.csv", b"timestamp,caller_num,receiver_num,duration_sec,caller_name\n"
                        b"2026-10-20 10:15:07,+15550001,+15550002,60,A B\n",
             options=IngestionOptions(source_timezone="Asia/Kolkata"))
    service = TimelineService(h.engine)
    service.run(credential=TOKEN, case_id=CASE)
    [e] = service.timeline(credential=TOKEN, case_id=CASE)["items"]
    assert e["time"]["start_utc"] == "2026-10-20T04:45:07Z" and e["time"]["declared_source_timezone"] == "Asia/Kolkata"
    assert e["time"]["normalization_status"] == "ASSUMED" and e["time"]["certainty"] == "EXACT"
    h.close()
