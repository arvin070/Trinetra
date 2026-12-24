"""Universal Evidence Ingestion Engine: formats, mapping, normalization, quarantine, security, API.

Synthetic data only (see tests/trinetra_fixtures.py).
"""
import hashlib
import io
import json
import threading
import zipfile

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.api import create_app
from dfap.trinetra.errors import AuthenticationRequired, AuthorizationDenied, CapacityExceeded, InvalidSource, \
    NotFound, ValidationFailed
from dfap.trinetra.evidence import formats, mappings
from dfap.trinetra.evidence import normalize as n
from dfap.trinetra.evidence.schema import IngestionOptions
from tests.trinetra_fixtures import (
    ACCESS_LOG, BANK_JSON, CASE, CDR_CSV, EMAIL_JSONL, OTHER_CASE, SECOND, SYSLOG, TOKEN, Harness, xlsx_bytes,
)


@pytest.fixture
def h(tmp_path):
    harness = Harness(tmp_path)
    yield harness
    harness.close()


def records(h, case=CASE, **kw):
    return h.engine.get_records(credential=TOKEN, case_id=case, limit=1000, **kw)["records"]


def job(h, result, case=CASE):
    return h.engine.get_job(credential=TOKEN, case_id=case, job_id=result["job_id"])


# ------------------------------------------------------------ normalization
@pytest.mark.parametrize("value,tz,day_first,expected,status", [
    ("2026-03-01T10:00:00Z", None, None, "2026-03-01T10:00:00Z", "OK"),
    ("2026-03-01T15:30:00+05:30", None, None, "2026-03-01T10:00:00Z", "OK"),
    ("2026-03-01 15:30:00", "Asia/Kolkata", None, "2026-03-01T10:00:00Z", "ASSUMED"),
    ("2026-03-01 10:00:00", None, None, "2026-03-01T10:00:00Z", "ASSUMED"),
    ("1772359200", None, None, "2026-03-01T10:00:00Z", "OK"),
    ("1772359200000", None, None, "2026-03-01T10:00:00Z", "OK"),
    ("25/03/2026 10:00", None, None, "2026-03-25T10:00:00Z", "ASSUMED"),
    ("03/04/2026", None, None, None, "AMBIGUOUS"),
    ("03/04/2026", None, True, "2026-04-03T00:00:00Z", "ASSUMED"),
    ("01/Mar/2026:10:00:00 +0000", None, None, "2026-03-01T10:00:00Z", "OK"),
    ("yesterday", None, None, None, "INVALID"),
    ("", None, None, None, "MISSING"),
])
def test_timestamp_normalization_is_explicit_about_assumptions(value, tz, day_first, expected, status):
    result = n.normalize_timestamp(value, tz, day_first)
    assert (result.value, result.status) == (expected, status)


@pytest.mark.parametrize("kind,value,cc,expected,status", [
    (mappings.PHONE, "+91 98765-43210", None, "+919876543210", "OK"),
    (mappings.PHONE, "0091 9876543210", None, "+919876543210", "OK"),
    (mappings.PHONE, "09876543210", "91", "+919876543210", "ASSUMED"),
    (mappings.PHONE, "9876543210", None, "9876543210", "ASSUMED"),
    (mappings.PHONE, "call me", None, None, "INVALID"),
    (mappings.EMAIL_ADDR, "Asha <ASHA@Example.TEST>", None, "asha@example.test", "OK"),
    (mappings.EMAIL_ADDR, "not-an-email", None, None, "INVALID"),
    (mappings.IP, "::ffff:198.51.100.7", None, "198.51.100.7", "OK"),
    (mappings.IP, "999.1.1.1", None, None, "INVALID"),
    (mappings.MAC, "aa-bb-cc-dd-ee-ff", None, "AA:BB:CC:DD:EE:FF", "OK"),
    (mappings.IMEI, "490154203237518", None, "490154203237518", "OK"),
    (mappings.IMEI, "490154203237519", None, "490154203237519", "AMBIGUOUS"),
    (mappings.HANDLE, "@Asha_R", None, "asha_r", "OK"),
    (mappings.ACCOUNT, "acc 7788-01", None, "ACC778801", "OK"),
    (mappings.ACCOUNT, "asha.rao@okbank", None, "ASHA.RAO@OKBANK", "OK"),
])
def test_identifier_normalization(kind, value, cc, expected, status):
    result = n.normalize_identifier(kind, value, cc)
    assert (result.value, result.status) == (expected, status)


@pytest.mark.parametrize("value,amount,currency", [
    ("₹1,25,000.50", "125000.5", "INR"), ("1,234.56", "1234.56", None), ("1.234,56 €", "1234.56", "EUR"),
    ("(250)", "-250", None), ("Rs. 500", "500", "INR"), ("12,50", "12.5", None),
])
def test_amount_and_currency_normalization(value, amount, currency):
    result, symbol = n.normalize_amount(value)
    assert result.value == amount
    assert (symbol.value if symbol else None) == currency


def test_ambiguous_currency_symbol_is_not_guessed_and_no_silent_fx():
    assert n.normalize_currency("$").status == "AMBIGUOUS"
    assert n.normalize_currency("$", "SGD").value == "SGD"
    assert n.convert_amount("100", "USD", "INR", None).status == "MISSING"
    assert n.convert_amount("100", "USD", "INR", {("USD", "INR"): 83.1}).value == "8310.00"


# --------------------------------------------------------- schema detection
@pytest.mark.parametrize("headers,domain", [
    (["call_id", "timestamp", "caller_num", "receiver_num", "duration_sec", "tower_id"], "CDR"),
    (["session_id", "timestamp", "src_ip", "dst_ip", "bytes_sent", "user_id"], "IPDR"),
    (["txn_id", "timestamp", "sender_acc", "beneficiary_acc", "amount", "currency"], "FINANCIAL"),
    (["post_id", "timestamp", "user_handle", "target_handle", "platform"], "SOCIAL"),
    (["sent_at", "from", "to", "cc", "message_id", "subject"], "EMAIL"),
    (["item_id", "description", "collected_by", "location"], "CASE_EVIDENCE"),
])
def test_schema_detection_including_legacy_dfap_headers(headers, domain):
    result = mappings.detect_mapping(headers)
    assert result.status == "DETECTED" and result.domain == domain


def test_unrecognized_schema_is_not_forced_and_declared_domain_wins():
    assert mappings.detect_mapping(["foo", "bar"]).status == "UNDETECTED"
    declared = mappings.detect_mapping(["when", "who"], "CDR", {"timestamp": "when", "caller": "who"})
    assert declared.status == "DECLARED" and declared.field_map == {"timestamp": "when", "caller": "who"}
    assert mappings.canonical_domain("BANK") == "FINANCIAL"


# ------------------------------------------------------- end-to-end ingest
def test_all_supported_formats_and_domains(h):
    sheet = xlsx_bytes([["item_id", "description", "collected_by", "phone", "collected_at"],
                        ["EX-1", "Handset seized", "officer-7", "+919876543210", "2026-03-02T09:00:00Z"]])
    syslog_opts = IngestionOptions(reference_year=2026)
    results = {
        "cdr.csv": h.ingest("cdr.csv", CDR_CSV),
        "bank.json": h.ingest("bank.json", BANK_JSON),
        "mail.jsonl": h.ingest("mail.jsonl", EMAIL_JSONL),
        "access.log": h.ingest("access.log", ACCESS_LOG),
        "exhibits.xlsx": h.ingest("exhibits.xlsx", sheet),
        "sys.log": h.ingest("sys.log", SYSLOG, options=syslog_opts),
    }
    domains = {name: job(h, r)["report"]["mapping"]["domain"] for name, r in results.items()}
    assert domains == {"cdr.csv": "CDR", "bank.json": "FINANCIAL", "mail.jsonl": "EMAIL",
                       "access.log": "NETWORK_LOG", "exhibits.xlsx": "CASE_EVIDENCE", "sys.log": "DEVICE_LOG"}
    assert results["mail.jsonl"]["status"] == "COMPLETED_WITH_REJECTIONS"
    assert results["sys.log"]["status"] == "COMPLETED_WITH_REJECTIONS"
    all_records = records(h)
    assert {r["schema_version"] for r in all_records} == {"trinetra.evidence.v1"}
    for r in all_records:  # every record points back at preserved evidence
        assert r["case_id"] == CASE and r["evidence_id"].startswith("EVD-") and r["record_id"].startswith("REC-")
        assert len(r["provenance"]["row_sha256"]) == 64 and r["raw_fields"]


def test_cdr_normalization_and_provenance(h):
    result = h.ingest("cdr.csv", CDR_CSV)
    rows = records(h)
    assert job(h, result)["records_accepted"] == 3
    ist = next(r for r in rows if r["raw_fields"]["call_id"] == "C2")
    assert ist["occurred_at"] == "2026-03-01T04:50:00Z" and ist["timestamp"]["status"] == "OK"
    caller = next(i for i in ist["identifiers"] if i["field"] == "caller")
    assert caller["value"] == "+15550101" and caller["original"] == "+1 555 0101" and caller["role"] == "ACTOR"
    assert ist["duration_seconds"] == 45.0 and ist["pointer"] == {"row": 3}
    assert ist["raw_fields"]["caller_num"] == "+1 555 0101"


def test_email_recipients_split_and_display_names_flagged(h):
    h.ingest("mail.jsonl", EMAIL_JSONL)
    first = next(r for r in records(h) if r["raw_fields"].get("message_id") == "<m1@example.test>")
    targets = sorted(i["value"] for i in first["identifiers"] if i["role"] == "TARGET")
    assert targets == ["ops@example.test", "v.iyer@example.test"]
    name = first["names"][0]
    assert name["value"] == "Asha Rao" and "not verified" in name["note"]


def test_financial_amounts_and_currency(h):
    h.ingest("bank.json", BANK_JSON)
    rows = {r["raw_fields"]["txn_id"]: r for r in records(h)}
    assert rows["T1"]["amount"]["value"] == "125000.5" and rows["T1"]["amount"]["currency"] == "INR"
    assert rows["T2"]["amount"]["currency"] == "USD"
    accounts = {i["value"] for r in rows.values() for i in r["identifiers"] if i["type"] == "ACCOUNT"}
    assert accounts == {"ACC778801", "ACC990011"}


def test_missing_values_malformed_rows_and_validation_report(h):
    raw = (b"call_id,timestamp,caller_num,receiver_num,duration_sec\n"
           b"A,2026-03-01T10:00:00Z,+15550101,+15550102,10\n"
           b"B,,+15550101,+15550102,10\n"                      # missing timestamp
           b"C,2026-03-01T10:00:00Z,,+15550102,10\n"           # missing caller
           b"D,not-a-date,+15550101,+15550102,10\n"            # invalid timestamp
           b"E,2026-03-01T10:00:00Z,+15550101,+15550102,-5\n"  # invalid duration
           b"F,2026-03-01T10:00:00Z,+15550101,+15550102\n"     # column mismatch
           b"G,2026-03-01T11:00:00Z,+15550103,N/A,20\n"        # optional missing token
           b"H,2026-03-01T12:00:00Z,+15550104,+15550102,11\n"
           b"I,2026-03-01T12:05:00Z,+15550105,+15550102,12\n"
           b"J,2026-03-01T12:10:00Z,+15550106,+15550102,13\n")
    result = h.ingest("messy.csv", raw)
    report = job(h, result)["report"]
    assert result["status"] == "COMPLETED_WITH_REJECTIONS"
    assert report["records_seen"] == 10 and report["records_accepted"] == 5 and report["records_rejected"] == 5
    assert report["rejection_reasons"] == {"MISSING_REQUIRED_FIELD": 2, "INVALID_TIMESTAMP": 1,
                                           "INVALID_DURATION": 1, "COLUMN_COUNT_MISMATCH": 1}
    quarantined = h.engine.get_quarantine(credential=TOKEN, case_id=CASE, evidence_id=result["evidence_id"])
    assert len(quarantined) == 5 and all(q["scope"] == "RECORD" and q["pointer"] for q in quarantined)
    g = next(r for r in records(h) if r["raw_fields"]["call_id"] == "G")
    assert "callee" in g["quality"]["missing_optional"]


def test_duplicates_within_and_across_sources(h):
    dup = CDR_CSV + b"C1,2026-03-01T10:00:00Z,+1-555-0101,+1-555-0199,120,TWR-01,Asha Rao,490154203237518\n"
    first = h.ingest("cdr.csv", dup)
    assert job(h, first)["records_duplicate"] == 1
    reexport = (b"timestamp,calling_number,called_number,call_duration,cell,subscriber_name,handset_imei,call_id\n"
                b"2026-03-01T10:00:00Z,+15550101,+15550199,120,TWR-01,Asha Rao,490154203237518,C1\n")
    second = h.ingest("cdr_reexport.csv", reexport)
    rec = records(h, evidence_id=second["evidence_id"])[0]
    assert rec["quality"]["duplicate_kind"] == "CROSS_SOURCE" and rec["quality"]["duplicate_of"]
    unique = h.engine.get_records(credential=TOKEN, case_id=CASE, include_duplicates=False)["total"]
    assert unique == 3


def test_identical_bytes_are_one_evidence_item(h):
    first = h.ingest("cdr.csv", CDR_CSV)
    again = h.ingest("cdr_copy.csv", CDR_CSV)
    assert again["evidence_id"] == first["evidence_id"] and again["duplicate_submission"]
    assert len(h.engine.list_evidence(credential=TOKEN, case_id=CASE)) == 1


@pytest.mark.parametrize("name,raw,reason", [
    ("data.csv", b"PK\x03\x04binary", None),                      # extension/content mismatch
    ("data.pdf", b"%PDF-1.4", None),                              # unsupported extension
    ("unknown.csv", b"alpha,beta\n1,2\n", "SCHEMA_NOT_DETECTED"),
    ("broken.json", b'{"a": 1, "a": 2}', "MALFORMED_SOURCE"),     # duplicate JSON keys
    ("nul.csv", b"timestamp,caller\x00\n", "MALFORMED_SOURCE"),
    ("latin.csv", "timestamp,caller\n2026-01-01,\xe9".encode("latin-1"), "MALFORMED_SOURCE"),
    ("bad.jsonl", b"nope\nnope\n", "SCHEMA_NOT_DETECTED"),
    ("mostly_bad.csv", b"timestamp,caller_num\n2026-01-01T00:00:00Z,+15550101\nx,y\nx,\n,\n",
     "MALFORMED_RECORD_RATIO_EXCEEDED"),
])
def test_unsupported_or_malformed_evidence_is_quarantined_but_preserved(h, name, raw, reason):
    try:
        result = h.ingest(name, raw)
    except InvalidSource:
        assert reason is None  # refused before storage: not even a supported filename
        return
    assert result["status"] == "QUARANTINED"
    entries = h.engine.get_quarantine(credential=TOKEN, case_id=CASE, evidence_id=result["evidence_id"])
    source = [q for q in entries if q["scope"] == "SOURCE"]
    assert source and (reason is None or source[0]["reason_code"] == reason)
    original = h.engine.get_original(credential=TOKEN, case_id=CASE, evidence_id=result["evidence_id"])
    assert original == raw and records(h) == []


def test_original_evidence_is_immutable_and_integrity_checked(h):
    result = h.ingest("cdr.csv", CDR_CSV)
    db = h.repo.connection
    with pytest.raises(Exception, match="immutable"):
        db.execute("UPDATE trinetra_evidence SET raw=? WHERE evidence_id=?", (b"x", result["evidence_id"]))
    with pytest.raises(Exception, match="cannot be deleted"):
        db.execute("DELETE FROM trinetra_evidence WHERE evidence_id=?", (result["evidence_id"],))
    meta = h.engine.get_evidence(credential=TOKEN, case_id=CASE, evidence_id=result["evidence_id"])
    assert meta["source_sha256"] == hashlib.sha256(CDR_CSV).hexdigest() and meta["integrity"] == "VERIFIED_SHA256"
    actions = [x["action"] for x in meta["history"]]
    assert actions[:2] == ["RECEIVED", "NORMALIZED"]
    events = [e.action for e in h.audit.get_events_for_entity(CASE)]
    assert "EVIDENCE_RECEIVED" in events and "EVIDENCE_INGESTED" in events and h.audit.verify_integrity()


def test_xlsx_security_checks(h):
    good = xlsx_bytes([["item_id", "description"], ["EX-9", "=HYPERLINK(\"http://x.test\")"]])
    result = h.ingest("formula.xlsx", good)
    rec = records(h, evidence_id=result["evidence_id"])[0]
    assert rec["raw_fields"]["description"].startswith("=HYPERLINK")  # literal, never evaluated
    assert any("never evaluated" in note for note in job(h, result)["report"]["notes"])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("xl/vbaProject.bin", b"macro")
    macro = h.ingest("macro.xlsx", buffer.getvalue())
    assert macro["status"] == "QUARANTINED"
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("xl/worksheets/sheet1.xml", "A" * 5_000_000)
    assert h.ingest("bomb.xlsx", bomb.getvalue())["status"] == "QUARANTINED"


def test_upload_limits_and_filename_validation(tmp_path):
    h = Harness(tmp_path, max_upload_bytes=64, max_records_per_source=2)
    try:
        with pytest.raises(InvalidSource):
            h.ingest("big.csv", b"timestamp,caller\n" + b"2026-01-01T00:00:00Z,+15550101\n" * 5)
        for bad in ("../etc.csv", "a/b.csv", "noext", ".hidden.csv"):
            with pytest.raises(InvalidSource):
                h.engine.submit(credential=TOKEN, case_id=CASE, source_name=bad, raw=b"x", grant_id="g")
        rows = b"timestamp,caller\n" + b"2026-01-01T00:00:00Z,+15550101\n" * 3
        h.settings = h.engine.settings = type(h.settings)(max_records_per_source=2)
        assert h.ingest("rows.csv", rows)["status"] == "QUARANTINED"
    finally:
        h.close()


def test_case_isolation_and_authorization(h):
    with pytest.raises(AuthenticationRequired):
        h.ingest("cdr.csv", CDR_CSV, token="bogus")
    with pytest.raises(AuthorizationDenied):  # inv-001 is not a member of CASE-2026-002
        h.ingest("cdr.csv", CDR_CSV, case=OTHER_CASE)
    with pytest.raises(AuthorizationDenied):
        h.ingest("cdr.csv", CDR_CSV, case="CASE-CLOSED-999")
    result = h.ingest("cdr.csv", CDR_CSV)
    other = h.ingest("cdr.csv", CDR_CSV, case=OTHER_CASE, token=SECOND)
    assert other["evidence_id"] != result["evidence_id"]
    with pytest.raises(NotFound):
        h.engine.get_evidence(credential=SECOND, case_id=OTHER_CASE, evidence_id=result["evidence_id"])
    with pytest.raises(AuthorizationDenied):
        h.engine.get_records(credential=TOKEN, case_id=OTHER_CASE)
    assert all(r["case_id"] == OTHER_CASE for r in
               h.engine.get_records(credential=SECOND, case_id=OTHER_CASE)["records"])


def test_admission_grant_must_bind_exact_bytes_domain_and_human_approver(h):
    grant_id = h.grant("cdr.csv", CDR_CSV)
    with pytest.raises(AuthorizationDenied):  # other bytes than approved
        h.engine.submit(credential=TOKEN, case_id=CASE, source_name="cdr.csv", raw=CDR_CSV + b"\n",
                        grant_id=grant_id)
    with pytest.raises(AuthorizationDenied):  # approved for auto-detect, requested declared domain
        h.engine.submit(credential=TOKEN, case_id=CASE, source_name="cdr.csv", raw=CDR_CSV, grant_id=grant_id,
                        options=IngestionOptions(declared_domain="CDR"))
    h.grant("cdr.csv", CDR_CSV, grant_id="SELF", approved_by="inv-001")
    with pytest.raises(AuthorizationDenied):  # investigators cannot approve their own admission
        h.engine.submit(credential=TOKEN, case_id=CASE, source_name="cdr.csv", raw=CDR_CSV, grant_id="SELF")
    assert h.repo.connection.execute("SELECT count(*) FROM trinetra_evidence").fetchone()[0] == 0


def test_async_processing_reports_status_and_bounded_queue(tmp_path):
    h = Harness(tmp_path, ingest_workers=1, ingest_queue_size=1)
    gate = threading.Event()
    original = formats.parse_source

    def slow(*args, **kwargs):
        gate.wait(5)
        return original(*args, **kwargs)

    try:
        formats.parse_source = slow
        first = h.ingest("a.csv", CDR_CSV, wait=False)
        second = h.ingest("b.csv", CDR_CSV + b"\n", wait=False)
        status = h.engine.get_job(credential=TOKEN, case_id=CASE, job_id=first["job_id"])
        assert status["status"] in {"QUEUED", "RUNNING"} and "progress" in status
        with pytest.raises(CapacityExceeded):
            h.ingest("c.csv", CDR_CSV + b"\n\n", wait=False)
        gate.set()
        h.engine.wait(first["job_id"], 10)
        h.engine.wait(second["job_id"], 10)
        assert job(h, first)["status"] == "COMPLETED" and job(h, second)["status"] == "COMPLETED"
    finally:
        formats.parse_source = original
        gate.set()
        h.close()


def test_restart_marks_interrupted_jobs(tmp_path):
    h = Harness(tmp_path)
    result = h.ingest("cdr.csv", CDR_CSV)
    h.repo.connection.execute("UPDATE trinetra_ingestion_jobs SET status='RUNNING'")
    h.engine.shutdown()
    from dfap.trinetra.evidence.engine import UniversalIngestionEngine
    restarted = UniversalIngestionEngine(auth=h.auth, cases=h.cases, repository=h.repo, audit=h.audit,
                                         grant_lookup=h.grants.get, settings=h.settings)
    status = restarted.get_job(credential=TOKEN, case_id=CASE, job_id=result["job_id"])
    assert status["status"] == "FAILED" and status["error_summary"]["reason"] == "INTERRUPTED_BY_RESTART"
    restarted.shutdown()
    h.repo.connection.close()


def test_invalid_options_are_rejected(h):
    for options in (IngestionOptions(declared_domain="TELEPATHY"), IngestionOptions(source_timezone="Nowhere/X"),
                    IngestionOptions(default_country_code="+91"), IngestionOptions(default_currency="DOGE")):
        with pytest.raises(ValidationFailed):
            h.engine.submit(credential=TOKEN, case_id=CASE, source_name="cdr.csv", raw=CDR_CSV,
                            grant_id="none", options=options)


def test_http_api_upload_status_records_and_errors(h):
    client = TestClient(create_app(engine=h.engine))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    grant_id = h.grant("cdr.csv", CDR_CSV)
    base = f"/api/trinetra/v1/cases/{CASE}"
    assert client.post(f"{base}/evidence", params={"source_name": "cdr.csv", "grant_id": grant_id},
                       content=CDR_CSV).status_code == 401
    response = client.post(f"{base}/evidence", params={"source_name": "cdr.csv", "grant_id": grant_id},
                           content=CDR_CSV, headers=auth)
    assert response.status_code == 202, response.text
    body = response.json()
    h.engine.wait(body["job_id"], 10)
    status = client.get(f"{base}/jobs/{body['job_id']}", headers=auth).json()
    assert status["status"] == "COMPLETED" and status["report"]["mapping"]["domain"] == "CDR"
    listing = client.get(f"{base}/records", params={"limit": 2}, headers=auth).json()
    assert listing["total"] == 3 and len(listing["records"]) == 2
    assert client.get(f"{base}/evidence/{body['evidence_id']}/original", headers=auth).content == CDR_CSV
    assert client.get(f"{base}/evidence/EVD-NOPE", headers=auth).status_code == 404
    assert client.get(f"{base}/records", params={"limit": 5000}, headers=auth).status_code == 422
    assert client.get(f"/api/trinetra/v1/cases/{OTHER_CASE}/evidence", headers=auth).status_code == 403
    bad = client.post(f"{base}/evidence", params={"source_name": "x.csv", "grant_id": "g",
                                                   "field_overrides": "[1]"}, content=b"a", headers=auth)
    assert bad.status_code == 422
