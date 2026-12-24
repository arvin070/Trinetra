"""Shared synthetic-only fixtures for TRINETRA engine, fusion and resolution tests.

Every identifier below is fabricated test data (reserved 555 numbers,
example.test mail domains, RFC 5737 documentation IP ranges).
"""
from __future__ import annotations

import hashlib
import io
from datetime import datetime, timedelta, timezone

from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra.config import TrinetraSettings
from dfap.trinetra.evidence.engine import UniversalIngestionEngine
from dfap.trinetra.ingestion import AdmissionGrant

CASE = "CASE-2026-001"
OTHER_CASE = "CASE-2026-002"
TOKEN, SECOND = "synthetic-token", "second-token"
KEY = b"synthetic-test-audit-key-only-0001"


class Harness:
    def __init__(self, tmp_path, **settings):
        self.auth = MockAuthAdapter(tokens={TOKEN: "inv-001", SECOND: "inv-002", "legal-token": "legal-001"})
        self.cases = MockCaseAdapter()
        self.repo = SQLiteRepository(tmp_path / "trinetra.sqlite")
        self.audit = JournalAuditAdapter(self.repo, key=KEY)
        self.grants = {}
        self.settings = TrinetraSettings(data_dir=tmp_path, database_path=tmp_path / "trinetra.sqlite",
                                         **settings)
        self.engine = UniversalIngestionEngine(auth=self.auth, cases=self.cases, repository=self.repo,
                                               audit=self.audit, grant_lookup=self.grants.get,
                                               settings=self.settings)

    def grant(self, name, raw, case=CASE, domain="AUTO", grant_id=None, **changes):
        grant_id = grant_id or f"GRANT-{name}-{case}"
        values = dict(grant_id=grant_id, case_id=case, source_name=name,
                      source_sha256=hashlib.sha256(raw).hexdigest(), source_domain=domain,
                      evidence_basis="SYNTHETIC", authority_reference="synthetic-fixture-approval",
                      approved_by="legal-001", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        values.update(changes)
        self.grants[grant_id] = AdmissionGrant(**values)
        return grant_id

    def ingest(self, name, raw, case=CASE, token=TOKEN, options=None, domain="AUTO", wait=True):
        from dfap.trinetra.evidence.schema import IngestionOptions
        options = options or IngestionOptions(declared_domain=None if domain == "AUTO" else domain)
        grant_id = self.grant(name, raw, case=case, domain=domain)
        return self.engine.submit(credential=token, case_id=case, source_name=name, raw=raw,
                                  grant_id=grant_id, options=options, wait=wait)

    def close(self):
        self.engine.shutdown()
        self.repo.connection.close()


CDR_CSV = (b"call_id,timestamp,caller_num,receiver_num,duration_sec,tower_id,caller_name,imei\n"
           b"C1,2026-03-01T10:00:00Z,+1-555-0101,+1-555-0199,120,TWR-01,Asha Rao,490154203237518\n"
           b"C2,2026-03-01T10:20:00+05:30,+1 555 0101,+1-555-0177,45,TWR-02,Asha Rao,490154203237518\n"
           b"C3,2026-03-01T11:00:00Z,+1-555-0150,+1-555-0101,30,TWR-01,Vikram Iyer,\n")

BANK_JSON = (b'[{"txn_id":"T1","timestamp":"2026-03-01T10:05:00Z","sender_acc":"ACC 7788 01",'
             b'"beneficiary_acc":"ACC-990011","amount":"\\u20b91,25,000.50","sender_name":"Asha Rao",'
             b'"ip":"198.51.100.7"},'
             b'{"txn_id":"T2","timestamp":"2026-03-01T12:00:00Z","sender_acc":"ACC-990011",'
             b'"beneficiary_acc":"ACC 7788 01","amount":"2500","currency":"usd","sender_name":"R. Mehta"}]')

EMAIL_JSONL = (b'{"sent_at":"2026-03-01T09:00:00Z","from":"Asha Rao <Asha.Rao@Example.test>",'
               b'"to":"ops@example.test; v.iyer@example.test","message_id":"<m1@example.test>",'
               b'"subject":"quarterly","sender_ip":"203.0.113.9"}\n'
               b'not-json\n'
               b'{"sent_at":"2026-03-01T09:30:00Z","from":"v.iyer@example.test","to":"asha.rao@example.test",'
               b'"message_id":"<m2@example.test>"}\n')

SYSLOG = (b"<34>1 2026-03-01T10:01:00Z host-a sshd 4242 ID47 - Accepted password for asha src=198.51.100.7\n"
          b"Mar  1 10:02:00 host-a kernel: device=DEV-88 usb attached\n"
          b"this line matches nothing\n")

ACCESS_LOG = (b'198.51.100.7 - asha [01/Mar/2026:10:03:00 +0000] "GET /login HTTP/1.1" 200 512 '
              b'"-" "Mozilla/5.0"\n'
              b'203.0.113.9 - - [01/Mar/2026:10:04:00 +0000] "POST /api HTTP/1.1" 403 0 "-" "curl/8"\n')


def xlsx_bytes(rows, sheet="Sheet1"):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
