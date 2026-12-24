-- TRINETRA M16 performance: indexes for query plans that scanned whole tables or sorted with a temporary B-tree
-- (found with EXPLAIN QUERY PLAN; before/after timings in docs/testing/PERFORMANCE_BENCHMARKS.md).
-- Indexes only: no data or constraint changes.

-- agent results per case (report aggregation, assistant index, lineage): was SCAN over every case's results
CREATE INDEX IF NOT EXISTS ix_trinetra_task_results_case_status ON trinetra_task_results(case_id, status, created_at);
-- ingestion jobs per evidence item (records digest, lineage, verification): was SCAN
CREATE INDEX IF NOT EXISTS ix_trinetra_ingestion_jobs_evidence ON trinetra_ingestion_jobs(evidence_id, created_at);
-- record pages ordered by time (records API, verification, timeline input): removes the temporary sort
CREATE INDEX IF NOT EXISTS ix_trinetra_records_case_time ON trinetra_records(case_id, occurred_at, record_id);
CREATE INDEX IF NOT EXISTS ix_trinetra_records_evidence_time ON trinetra_records(case_id, evidence_id, occurred_at, record_id);
-- legal requests listed per case in creation order
CREATE INDEX IF NOT EXISTS ix_trinetra_ldra_requests_case_created ON trinetra_ldra_requests(case_id, created_at);
-- timeline events read per case version in order
CREATE INDEX IF NOT EXISTS ix_trinetra_timeline_events_order ON trinetra_timeline_events(case_id, version, start_utc, event_id);
