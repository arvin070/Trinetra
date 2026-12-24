"""Synthetic-only benchmark. Run: python -m scripts.benchmark_trinetra_m01."""
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import resource
import tempfile
import time

from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
from dfap.trinetra.ingestion import AdmissionGrant, CaseIngestionService


def main():
    root = Path("scratch/trinetra")
    root.mkdir(parents=True, exist_ok=True)
    measurements = []
    for size in (1000, 10000):
        with tempfile.TemporaryDirectory(dir=root) as directory:
            path = Path(directory)
            raw = ("actor_id,timestamp,duration\n" + "".join(
                f"SYNTHETIC_{i},2026-01-01T12:00:00Z,30\n" for i in range(size))).encode()
            admission = AdmissionGrant(
                grant_id="synthetic-benchmark-grant", case_id="CASE-2026-001",
                source_name="cdr.csv", source_sha256=hashlib.sha256(raw).hexdigest(),
                source_domain="CDR", evidence_basis="SYNTHETIC",
                authority_reference="generated-synthetic-benchmark",
                approved_by="legal-001", expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
            repo = SQLiteRepository(path / "benchmark.sqlite")
            try:
                service = CaseIngestionService(
                    auth=MockAuthAdapter(tokens={"benchmark-only": "inv-001"}),
                    cases=MockCaseAdapter(), repository=repo,
                    audit=JournalAuditAdapter(repo, key=b"synthetic-benchmark-key-only"),
                    grant_lookup=lambda key, admission=admission: admission if key == admission.grant_id else None,
                    scratch_dir=path / "stage")
                start = time.perf_counter()
                result = service.ingest(credential="benchmark-only", case_id=admission.case_id,
                    source_name=admission.source_name, source_domain="CDR", raw=raw,
                    grant_id=admission.grant_id)
                elapsed = time.perf_counter() - start
                assert result["validation"]["accepted"] == size
                assert len(result["provenance"]) == size
                measurements.append({"rows": size, "source_bytes": len(raw),
                    "seconds": elapsed, "rows_per_second": size / elapsed,
                    "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss})
            finally:
                repo.connection.close()
    print(json.dumps({
        "benchmark": "TRINETRA M01 admission, parser, persistence, and audit",
        "python": platform.python_version(), "platform": platform.system(),
        "versions": {name: importlib.metadata.version(name)
                     for name in ("pandas", "numpy", "pydantic")},
        "sample_count_per_size": 1, "measurements": measurements,
        "limitations": "CPU-only execution host; not an RTX 3050 benchmark. RSS is cumulative process peak including imports. No concurrency or durability-under-power-loss measurement."
    }, indent=2))


if __name__ == "__main__":
    main()
