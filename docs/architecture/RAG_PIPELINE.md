# Retrieval-augmented generation pipeline (Module 14, M14.02)

Code: `dfap/trinetra/assistant/index.py` (`CaseIndex`). Tables: `trinetra_assistant_index` and
`trinetra_assistant_chunks` (migration `015_assistant.sql`).

## 1. What is indexed

Every chunk belongs to one case. It carries the evidence references it was built from (`case_id`,
`evidence_id`, `record_id`, `row_sha256`) and a SHA-256 digest of its text.

| Kind | Source | Class | Readable with |
|---|---|---|---|
| `EVIDENCE` | `trinetra_evidence` + latest `trinetra_integrity_checks` | FACT | VERIFY_EVIDENCE |
| `RECORD` | `trinetra_records` (rendered: domain, event type, time, named parties with roles, identifiers, amount, duration, free-text fields such as subject or notes, source file and row) | FACT | VERIFY_EVIDENCE |
| `FINDING` | M12 `agent_outputs` → `aggregate`: hash-checked, duplicates removed, verification folded in | FACT (OBSERVED/VERIFIED), HYPOTHESIS (INFERRED/UNCERTAIN), CONFLICT (CONTRADICTED) | VERIFY_EVIDENCE |
| `CONFLICT` | M12 aggregation conflicts (with the references of the conflicting findings) | CONFLICT | VERIFY_EVIDENCE |
| `GAP`, `RECOMMENDATION` | latest LDRA gap analysis | GAP | VIEW_REQUEST |
| `LEGAL_REQUEST` | `trinetra_ldra_requests` | STATUS | VIEW_REQUEST |
| `REPORT` | `trinetra_reports` | STATUS | VERIFY_EVIDENCE |

**Only verified findings and documents are indexed.** Two rules enforce this:

* Agent results whose stored hash does not match are not indexed. The index notes
  `AGENT_OUTPUT_INTEGRITY_FAILED`.
* ABSTAINED findings are skipped.

Records are indexed as preserved, but every citation re-verifies its evidence at answer time (step 5).

Limits: at most 50,000 records per case are indexed (a note is recorded beyond that) and 4,000
characters per chunk.

## 2. Freshness

`fingerprint(case)` hashes several counts and timestamps:

* completed task results;
* evidence items and their statuses;
* records;
* integrity checks;
* the latest LDRA analysis version;
* legal requests;
* reports.

`ensure(case)` rebuilds the index only when the fingerprint changed. Each question calls it, so answers
reflect the stores as they are, without rebuilding on every question. Each rebuild increments the index
version and replaces the case's chunks in one transaction. An in-memory corpus cache (up to 4 cases) is
keyed by case and version.

## 3. Retrieval

`search(case_id, query, kinds, classifications, capabilities, identifiers, names, permissions, limit)`:

1. **Case and permission filter before scoring.** Only `WHERE case_id=?` rows are loaded. Chunks whose
   `meta.permission` the caller lacks are skipped.
2. **Structured.** Identifiers in the query are parsed with the M12 tokenizer: phone numbers, accounts,
   IP and e-mail addresses, and names known to the case. Each one found in a chunk adds a large boost.
   With `identifiers=…` they act as a filter. `kinds` and `classifications` filter chunks.
3. **Lexical.** Okapi BM25 (k1 = 1.2, b = 0.75) over word tokens and `id:` tokens.
4. **Semantic.**
   * Concept expansion over 15 investigative groups (calls, money transfers, sessions, e-mail, devices,
     anomalies, gaps, conflicts, time, integrity, behaviour, legal, reports, entities, relationships),
     weighted 0.5.
   * Names known to the case found in the chunk text add a boost; misspelt names are matched by
     trigram similarity during entity matching.
   * When `TRINETRA_EMBEDDING_MODEL` is set, cosine similarity of local embeddings is added (× 4).
   * Without embeddings, the "semantic" part is a documented concept-expansion approximation, not a
     learned model.
5. **Case isolation after scoring.** Each hit is checked again:
   * the chunk's case id;
   * its text digest (`CHUNK_DIGEST_MISMATCH`);
   * each reference's case id (`REFERENCE_CASE_MISMATCH`);
   * each reference's evidence id belonging to the case (`REFERENCE_EVIDENCE_NOT_IN_CASE`).

   Failing hits are dropped and a security event `ASSISTANT_RETRIEVAL_ISOLATION` is audited.
6. Results are ordered by score, then FACT before other classes, then chunk id (deterministic).

## 4. Augmentation

The query engine does not paste raw search results into a prompt. Tools turn retrieval results and
service outputs into **claim candidates** whose text is built from stored values, together with their
references.

## 5. Grounding

For every candidate claim with references, the M12 `CitationEngine.assess`:

* re-verifies that the reference exists in this case;
* recomputes the evidence's integrity (M11);
* checks the row digest;
* for record-level citations, checks that every identifier the claim mentions occurs in the cited
  records.

Claims that fail are excluded and reported in `excluded_claims` with their flags.

## 6. Generation (optional)

With a configured provider, the supported claims (at most 25) go to the M04 `ModelGateway` as untrusted
data items `CL-1…CL-n`, together with the question. The response must be `{"sentences": [{"text",
"evidence_ids": ["CL-…"]}]}`. The gateway rejects ids that were not supplied.

Each sentence is then validated. It may contain:

* no identifier or number that is not in the claims it cites;
* no conclusive or accusatory wording;
* no links or secrets;
* only hedged wording when it rests on a hypothesis.

Invalid sentences are dropped and listed in `generation.rejected`. If none remain, or the provider
fails, or the provider is external and not approved, the deterministic summary is used.

## 7. Reproducing the evaluation

```bash
venv/bin/python -m pytest tests/test_trinetra_assistant.py::test_evaluation_meets_targets -q
```

`dfap.trinetra.assistant.evaluation.evaluate(service, credential=…, case_id=…)` returns the full metrics
dictionary used in [../testing/M14_EVALUATION_REPORT.md](../testing/M14_EVALUATION_REPORT.md).
