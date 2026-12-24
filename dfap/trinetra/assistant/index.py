"""Case-scoped retrieval index of the AI Investigation Assistant (program Module 14, M14.02).

What is indexed (every chunk keeps the case id and the evidence references it was built from):

* ``FINDING``   - each stored, hash-checked agent finding (after the M12 aggregation folds verification
                  annotations and drops duplicates), classified FACT (OBSERVED/VERIFIED), HYPOTHESIS
                  (INFERRED/UNCERTAIN) or CONFLICT (CONTRADICTED);
* ``CONFLICT``  - conflicts the M12 aggregation found between findings;
* ``RECORD``    - each preserved evidence record (who, what, when, identifiers, amount, source row);
* ``EVIDENCE``  - each evidence item (source file, digest, latest integrity check);
* ``GAP`` / ``RECOMMENDATION`` / ``LEGAL_REQUEST`` - the latest LDRA gap analysis and the legal requests
                  (readable only with VIEW_REQUEST, enforced at retrieval);
* ``REPORT``    - forensic report status and validation figures.

Retrieval is hybrid and deterministic by default:

* **structured**: filters on kind, classification, capability and identifiers (phone numbers, accounts,
  IP and e-mail addresses, names known to the case) parsed with the M12 citation tokenizer;
* **lexical**: Okapi BM25 over word and identifier tokens;
* **semantic**: investigative concept expansion (e.g. "money" ~ transfer/payment/transaction) and
  character-trigram similarity for misspelt names; plus cosine similarity of embeddings when an embedding
  model is configured (``TRINETRA_EMBEDDING_MODEL``, local Ollama only). Without one, the semantic part is a
  documented approximation, not a learned model.

Case isolation is enforced twice: the query selects only the case's chunks, and every hit is re-checked
after retrieval (chunk case id, every evidence reference's case id and evidence id, and the chunk text
digest) - a hit failing any check is dropped and recorded as a security event.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections import Counter, OrderedDict
from datetime import datetime, timezone

from dfap.trinetra.errors import EvidenceIntegrityError
from dfap.trinetra.orchestration.models import scan_for_injection
from dfap.trinetra.reporting.citations import identifier_tokens, record_tokens

INDEX_VERSION = "trinetra.assistant.index.v1"
LDRA_KINDS = {"GAP", "RECOMMENDATION", "LEGAL_REQUEST"}
STATUS_CLASS = {"OBSERVED": "FACT", "VERIFIED": "FACT", "INFERRED": "HYPOTHESIS", "UNCERTAIN": "HYPOTHESIS",
                "CONTRADICTED": "CONFLICT"}
_WORD = re.compile(r"[a-z0-9][a-z0-9_.@+-]*[a-z0-9]|[a-z0-9]")
STOP = set("a an and are as at be by did do does for from had has have he her his how i in is it its me of on "
           "or our she show tell than that the their them there these they this those to us was we were what when "
           "where which who whom why will with you your please can could would about any all".split())

# Investigative concept groups: a query word expands to the other members (weight 0.5).
CONCEPTS = [
    {"call", "called", "calls", "calling", "phone", "dialled", "dialed", "cdr", "voice", "contact", "contacted",
     "communication", "communicated", "telephone"},
    {"transfer", "transferred", "transfers", "transaction", "transactions", "payment", "payments", "paid", "pay",
     "money", "amount", "remittance", "funds", "financial", "bank", "upi", "beneficiary", "sent"},
    {"ip", "session", "sessions", "login", "logged", "network", "ipdr", "router", "internet", "address"},
    {"email", "e-mail", "mail", "message", "messages", "wrote", "sender"},
    {"device", "handset", "imei", "phone-handset", "mobile"},
    {"anomaly", "anomalies", "anomalous", "unusual", "outlier", "outliers", "spike", "deviation", "irregular"},
    {"gap", "gaps", "missing", "coverage", "absent", "lacking", "unobserved", "incomplete"},
    {"conflict", "conflicts", "conflicting", "contradiction", "contradicted", "contradictory", "inconsistent",
     "disagree", "disputed"},
    {"timeline", "chronology", "sequence", "when", "time", "timestamp", "date", "before", "after", "order"},
    {"integrity", "hash", "sha256", "tamper", "tampered", "verified", "verification", "custody"},
    {"behaviour", "behavior", "pattern", "periodic", "routine", "habit", "regular"},
    {"legal", "request", "requests", "warrant", "notice", "production", "ldra", "provider"},
    {"report", "reports", "reporting", "draft", "finalized", "approval"},
    {"entity", "entities", "person", "people", "subject", "identity", "resolved", "alias"},
    {"relationship", "relationships", "link", "linked", "links", "connected", "connection", "associated",
     "association", "related", "between"},
]
_CONCEPT_OF = {}
for _g in CONCEPTS:
    for _w in _g:
        _CONCEPT_OF.setdefault(_w, set()).update(_g - {_w})


def _now():
    return datetime.now(timezone.utc).isoformat()


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall((text or "").lower()) if w not in STOP]


def id_terms(tokens) -> list[str]:
    return [f"id:{k.lower()}:{v}" for k, v in sorted(tokens)]


def trigrams(text: str) -> set[str]:
    t = f"  {re.sub(r'[^a-z0-9 ]', '', (text or '').lower())} "
    return {t[i:i + 3] for i in range(len(t) - 2)}


def trigram_similarity(a: str, b: str) -> float:
    x, y = trigrams(a), trigrams(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def _ref(r: dict, case_id: str) -> dict:
    return {"case_id": r.get("case_id") or case_id, "evidence_id": r.get("evidence_id"),
            "record_id": r.get("record_id"), "row_sha256": r.get("row_sha256"), "artifact": r.get("artifact")}


def render_record(row, source_name: str | None) -> tuple[str, dict]:
    """Plain-text rendering of an evidence record (the record stays the authority; this is for search)."""
    rec = row["record"]
    names = [f"{n.get('role', '').lower()} {n.get('value')}" for n in rec.get("names", []) if n.get("value")]
    idents = [f"{i.get('role', '').lower()} {i.get('type', '').lower()} {i.get('value')}"
              for i in rec.get("identifiers", []) if i.get("value")]
    amount = rec.get("amount") or {}
    parts = [f"{row['domain']} {rec.get('event_type') or 'RECORD'} record", f"at {row['occurred_at']}"
             if row["occurred_at"] else "with no usable timestamp"]
    if names:
        parts.append("names: " + "; ".join(names))
    if idents:
        parts.append("identifiers: " + "; ".join(idents))
    if amount.get("value"):
        parts.append(f"amount {amount.get('value')} {amount.get('currency') or ''}".strip())
    if rec.get("duration_seconds") is not None:
        parts.append(f"duration {rec['duration_seconds']} seconds")
    free = [f"{k}={v}" for k, v in (rec.get("raw_fields") or {}).items()
            if isinstance(v, str) and v and k.lower() in {"subject", "body", "message", "text", "note", "notes",
                                                          "description", "remarks", "narration", "content"}]
    if free:
        parts.append("text: " + " | ".join(free)[:1500])
    parts.append(f"source {source_name or row['evidence_id']} row {row['record_index']}")
    meta = {"domain": row["domain"], "event_type": rec.get("event_type"), "source_name": source_name,
            "record_index": row["record_index"], "amount": amount.get("value"),
            "currency": amount.get("currency"), "duration_seconds": rec.get("duration_seconds"),
            "names": [n.get("value") for n in rec.get("names", []) if n.get("value")],
            "identifiers": [{"type": i.get("type"), "role": i.get("role"), "value": i.get("value")}
                            for i in rec.get("identifiers", []) if i.get("value")],
            "parties": {"actor": [n.get("value") for n in rec.get("names", []) if n.get("role") == "ACTOR"],
                        "target": [n.get("value") for n in rec.get("names", []) if n.get("role") == "TARGET"]}}
    return ". ".join(parts), meta


class EmbeddingProvider:
    """Optional local embedding model (Ollama ``/api/embed``). Never used for external endpoints."""

    def __init__(self, base_url: str, model: str, timeout: float = 30.0):
        from urllib.parse import urlparse
        host = (urlparse(base_url).hostname or "").lower()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Embedding provider must be local: evidence text is embedded")
        self.base_url, self.model, self.timeout = base_url.rstrip("/"), model, timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        import urllib.request
        body = json.dumps({"model": self.model, "input": [t[:4000] for t in texts]}).encode()
        req = urllib.request.Request(f"{self.base_url}/api/embed", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:   # noqa: S310 - local URL checked above
            out = json.loads(resp.read().decode())
        vectors = out.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise ValueError("embedding response malformed")
        return vectors


def _cosine(a, b) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class CaseIndex:
    """Builds, stores and searches the per-case chunk index."""

    def __init__(self, repository, audit=None, *, embedder: EmbeddingProvider | None = None,
                 max_records: int = 50_000, cache_cases: int = 4):
        self.repository, self.audit, self.embedder = repository, audit, embedder
        self.max_records = max_records
        self._lock = threading.RLock()
        self._cache: OrderedDict = OrderedDict()   # (case_id, version) -> prepared corpus
        self._cache_cases = cache_cases

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ freshness
    def fingerprint(self, case_id: str) -> str:
        q = [
            ("SELECT COUNT(*), MAX(created_at) FROM trinetra_task_results WHERE case_id=? AND status='COMPLETED'",),
            ("SELECT COUNT(*), MAX(received_at), group_concat(status) FROM trinetra_evidence WHERE case_id=?",),
            ("SELECT COUNT(*) FROM trinetra_records WHERE case_id=?",),
            ("SELECT COUNT(*), MAX(checked_at) FROM trinetra_integrity_checks WHERE case_id=?",),
            ("SELECT MAX(version) FROM trinetra_ldra_analyses WHERE case_id=?",),
            ("SELECT COUNT(*), MAX(updated_at) FROM trinetra_ldra_requests WHERE case_id=?",),
            ("SELECT COUNT(*), MAX(updated_at) FROM trinetra_reports WHERE case_id=?",),
        ]
        parts = [INDEX_VERSION, (self.embedder.model if self.embedder else "")]
        with self.repository.lock:
            for (sql,) in q:
                parts.append(json.dumps(list(self._db().execute(sql, (case_id,)).fetchone()), default=str))
        return sha256("|".join(parts))

    def status(self, case_id: str) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_assistant_index WHERE case_id=?", (case_id,)).fetchone()
        if row is None:
            return {"case_id": case_id, "built": False}
        fresh = row["fingerprint"] == self.fingerprint(case_id)
        return {"case_id": case_id, "built": True, "version": row["version"], "built_at": row["built_at"],
                "chunks": row["chunks"], "fresh": fresh, "embedding_model": row["embedding_model"],
                "index_version": INDEX_VERSION}

    def current_version(self, case_id: str):
        with self.repository.lock:
            row = self._db().execute("SELECT version FROM trinetra_assistant_index WHERE case_id=?", (case_id,)).fetchone()
        return row[0] if row else None

    def ensure(self, case_id: str) -> dict:
        """Rebuild when the case stores changed since the last build; returns the index status."""
        with self._lock:
            fp = self.fingerprint(case_id)
            with self.repository.lock:
                row = self._db().execute("SELECT version, fingerprint FROM trinetra_assistant_index WHERE case_id=?",
                                         (case_id,)).fetchone()
            if row is None or row["fingerprint"] != fp:
                self.build(case_id, fingerprint=fp)
            return self.status(case_id)

    # ------------------------------------------------------------------ build
    def build(self, case_id: str, *, fingerprint: str | None = None) -> dict:
        chunks, notes = self._collect(case_id)
        embedding_model = None
        if self.embedder is not None and chunks:
            try:
                for i in range(0, len(chunks), 64):
                    batch = chunks[i:i + 64]
                    for c, v in zip(batch, self.embedder.embed([c["text"] for c in batch])):
                        c["embedding"] = v
                embedding_model = self.embedder.model
            except Exception as exc:   # noqa: BLE001 - embeddings are optional; lexical retrieval still works
                notes.append(f"EMBEDDING_UNAVAILABLE: {type(exc).__name__}")
                for c in chunks:
                    c.pop("embedding", None)
        fp = fingerprint or self.fingerprint(case_id)
        with self.repository.transaction():
            db = self._db()
            prev = db.execute("SELECT version FROM trinetra_assistant_index WHERE case_id=?", (case_id,)).fetchone()
            version = (prev["version"] + 1) if prev else 1
            db.execute("DELETE FROM trinetra_assistant_chunks WHERE case_id=?", (case_id,))
            db.executemany(
                "INSERT INTO trinetra_assistant_chunks (case_id, chunk_id, index_version, kind, source_id, capability, "
                "agent_id, status, classification, occurred_at, text, text_sha256, evidence_refs, tokens, meta, "
                "injection_flags, embedding) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(case_id, c["chunk_id"], version, c["kind"], c["source_id"], c.get("capability"), c.get("agent_id"),
                  c.get("status"), c["classification"], c.get("occurred_at"), c["text"], sha256(c["text"]),
                  json.dumps(c["evidence_refs"]), json.dumps(c["tokens"]), json.dumps(c["meta"], default=str),
                  json.dumps(c["injection_flags"]), json.dumps(c["embedding"]) if c.get("embedding") else None)
                 for c in chunks])
            db.execute("INSERT INTO trinetra_assistant_index (case_id, version, fingerprint, built_at, chunks, "
                       "embedding_model) VALUES (?,?,?,?,?,?) ON CONFLICT(case_id) DO UPDATE SET "
                       "version=excluded.version, fingerprint=excluded.fingerprint, built_at=excluded.built_at, "
                       "chunks=excluded.chunks, embedding_model=excluded.embedding_model",
                       (case_id, version, fp, _now(), len(chunks), embedding_model))
        with self._lock:
            for key in [k for k in self._cache if k[0] == case_id]:
                self._cache.pop(key, None)
        return {"case_id": case_id, "version": version, "chunks": len(chunks), "notes": notes,
                "by_kind": dict(Counter(c["kind"] for c in chunks))}

    def _chunk(self, case_id, kind, source_id, text, classification, refs, *, meta=None, capability=None,
               agent_id=None, status=None, occurred_at=None, names=()):
        text = text.strip()[:4000]
        toks = identifier_tokens(text, names)
        return {"chunk_id": "K-" + sha256(f"{case_id}|{kind}|{source_id}")[:20].upper(), "kind": kind,
                "source_id": source_id, "capability": capability, "agent_id": agent_id, "status": status,
                "classification": classification, "occurred_at": occurred_at, "text": text,
                "evidence_refs": [_ref(r, case_id) for r in refs][:40],
                "tokens": words(text) + id_terms(toks), "meta": meta or {},
                "injection_flags": scan_for_injection(text)}

    def _collect(self, case_id: str) -> tuple[list[dict], list[str]]:
        from dfap.trinetra.reporting.aggregation import agent_outputs, aggregate
        db, notes, chunks = self._db(), [], []
        with self.repository.lock:
            evidence = {r["evidence_id"]: dict(r) for r in db.execute(
                "SELECT evidence_id, source_name, source_sha256, size_bytes, detected_domain, status, received_at "
                "FROM trinetra_evidence WHERE case_id=?", (case_id,))}
            checks = {r["evidence_id"]: dict(r) for r in db.execute(
                "SELECT c.evidence_id, c.result, c.checked_at FROM trinetra_integrity_checks c WHERE c.case_id=? AND "
                "c.checked_at=(SELECT MAX(checked_at) FROM trinetra_integrity_checks d WHERE d.evidence_id=c.evidence_id)",
                (case_id,))}
            counts = dict(db.execute("SELECT evidence_id, COUNT(*) FROM trinetra_records WHERE case_id=? GROUP BY 1",
                                     (case_id,)).fetchall())
            rows = db.execute("SELECT record_id, evidence_id, record_index, row_sha256, domain, occurred_at, record "
                              "FROM trinetra_records WHERE case_id=? ORDER BY occurred_at, record_id LIMIT ?",
                              (case_id, self.max_records + 1)).fetchall()
        if len(rows) > self.max_records:
            notes.append(f"RECORD_LIMIT: only the first {self.max_records} records are indexed")
            rows = rows[:self.max_records]
        names = set()
        for ev_id, ev in evidence.items():
            chk = checks.get(ev_id) or {}
            text = (f"Evidence item {ev['source_name']} ({ev['detected_domain'] or 'unknown domain'}), status "
                    f"{ev['status']}, {counts.get(ev_id, 0)} record(s), {ev['size_bytes']} bytes, SHA-256 "
                    f"{ev['source_sha256']}, received {ev['received_at']}; latest integrity check: "
                    f"{chk.get('result') or 'NOT_YET_VERIFIED'}" + (f" at {chk['checked_at']}" if chk else ""))
            chunks.append(self._chunk(case_id, "EVIDENCE", ev_id, text, "FACT", [{"evidence_id": ev_id}],
                                      meta={"source_name": ev["source_name"], "integrity": chk.get("result"),
                                            "records": counts.get(ev_id, 0), "domain": ev["detected_domain"]}))
        for r in rows:
            row = {**dict(r), "record": json.loads(r["record"])}
            for n in row["record"].get("names", []):
                if isinstance(n.get("value"), str) and len(n["value"]) >= 4:
                    names.add(n["value"])
            text, meta = render_record(row, (evidence.get(r["evidence_id"]) or {}).get("source_name"))
            c = self._chunk(case_id, "RECORD", r["record_id"], text, "FACT",
                            [{"evidence_id": r["evidence_id"], "record_id": r["record_id"],
                              "row_sha256": r["row_sha256"]}], meta=meta, occurred_at=r["occurred_at"])
            c["tokens"] = words(text) + id_terms(record_tokens(row["record"]))
            chunks.append(c)
        known = sorted(names, key=lambda s: (-len(s), s))
        try:
            agg = aggregate(agent_outputs(self.repository, case_id))
        except EvidenceIntegrityError:
            notes.append("AGENT_OUTPUT_INTEGRITY_FAILED: stored agent results failed their hash check and were "
                         "not indexed")
            agg = {"findings": [], "conflicts": []}
        by_id = {}
        for f in agg["findings"]:
            cls = STATUS_CLASS.get(f["status"])
            if cls is None:
                continue
            by_id[f["finding_id"]] = f
            text = f"{f['statement']}" + (f" ({f['explanation'][:400]})" if f.get("explanation") else "")
            chunks.append(self._chunk(
                case_id, "FINDING", f["finding_id"], text, cls, f.get("evidence_refs") or [],
                capability=f["capability"], agent_id=f["agent_id"], status=f["status"], names=known,
                meta={"finding_id": f["finding_id"], "kind": f["kind"], "agent_version": f.get("agent_version"),
                      "confidence": f.get("confidence"), "review_required": f.get("review_required"),
                      "verification": f.get("verification_annotations") or [], "task_id": f.get("task_id"),
                      "result_sha256": f.get("result_sha256")}))
        for x in agg["conflicts"]:
            refs = [r for fid in x["finding_ids"] for r in (by_id.get(fid) or {}).get("evidence_refs", [])]
            chunks.append(self._chunk(case_id, "CONFLICT", x["conflict_id"], x["statement"], "CONFLICT", refs,
                                      names=known, meta={"basis": x["basis"], "finding_ids": x["finding_ids"],
                                                         "record_id": x.get("record_id")}))
        chunks += self._ldra_chunks(case_id, known)
        chunks += self._report_chunks(case_id)
        seen, out = set(), []
        for c in chunks:
            if c["chunk_id"] not in seen:
                seen.add(c["chunk_id"])
                out.append(c)
        return out, notes

    def _ldra_chunks(self, case_id, known) -> list[dict]:
        db, out = self._db(), []
        with self.repository.lock:
            row = db.execute("SELECT version, output FROM trinetra_ldra_analyses WHERE case_id=? ORDER BY version DESC "
                             "LIMIT 1", (case_id,)).fetchone()
            reqs = [dict(r) for r in db.execute("SELECT * FROM trinetra_ldra_requests WHERE case_id=? ORDER BY "
                                                "created_at", (case_id,))]
        if row is not None:
            a = json.loads(row["output"])
            for g in a.get("gaps", []):
                out.append(self._chunk(case_id, "GAP", g["gap_id"], f"Evidence gap ({g['kind']}): {g['statement']}",
                                       "GAP", [{"evidence_id": g["evidence_id"]}] if g.get("evidence_id") else [],
                                       names=known, meta={"gap_id": g["gap_id"], "kind": g["kind"],
                                                          "analysis_version": row["version"],
                                                          "source": g.get("source"), "permission": "VIEW_REQUEST"}))
            for r in a.get("recommendations", []):
                text = (f"Recommended data request {r['recommendation_id']} ({r.get('dataset_type')}, "
                        f"{r.get('objective')}): {r.get('justification', '')} Question: {r.get('question', '')}")
                refs = [{"evidence_id": r["source_evidence_id"]}] if r.get("source_evidence_id") else []
                out.append(self._chunk(case_id, "RECOMMENDATION", r["recommendation_id"], text, "GAP", refs,
                                       names=known, meta={"recommendation_id": r["recommendation_id"],
                                                          "status": r.get("status"), "gap_ids": r.get("gap_ids"),
                                                          "analysis_version": row["version"],
                                                          "permission": "VIEW_REQUEST"}))
        for q in reqs:
            text = (f"Legal data request {q['request_number']} ({q['request_id']}) is {q['status']}, version "
                    f"{q['current_version']}, created by {q['created_by']} at {q['created_at']}, updated "
                    f"{q['updated_at']}")
            out.append(self._chunk(case_id, "LEGAL_REQUEST", q["request_id"], text, "STATUS", [],
                                   meta={"request_id": q["request_id"], "status": q["status"],
                                         "request_number": q["request_number"], "permission": "VIEW_REQUEST"}))
        return out

    def _report_chunks(self, case_id) -> list[dict]:
        with self.repository.lock:
            rows = [dict(r) for r in self._db().execute(
                "SELECT report_id, report_number, status, current_version, updated_at, created_by FROM trinetra_reports "
                "WHERE case_id=? ORDER BY created_at", (case_id,))]
        return [self._chunk(case_id, "REPORT", r["report_id"],
                            f"Forensic report {r['report_number']} ({r['report_id']}) is {r['status']} at version "
                            f"{r['current_version']}, last updated {r['updated_at']}", "STATUS", [],
                            meta={"report_id": r["report_id"], "status": r["status"]}) for r in rows]

    # ------------------------------------------------------------------ search
    def _corpus(self, case_id: str) -> dict:
        with self.repository.lock:
            meta = self._db().execute("SELECT version FROM trinetra_assistant_index WHERE case_id=?",
                                      (case_id,)).fetchone()
        if meta is None:
            return {"version": None, "docs": [], "df": Counter(), "avgdl": 1.0, "dropped": []}
        key = (case_id, meta["version"])
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        with self.repository.lock:
            rows = [dict(r) for r in self._db().execute(
                "SELECT * FROM trinetra_assistant_chunks WHERE case_id=? AND index_version=? ORDER BY chunk_id",
                (case_id, meta["version"]))]
        # M16: each chunk is decoded and isolation-checked once per index version (case id, text digest, every
        # reference's case and evidence), instead of on every search/listing; failing chunks never enter the corpus.
        allowed = self._case_evidence(case_id)
        docs, df, dropped = [], Counter(), []
        for r in rows:
            problem = self._isolation_problem(case_id, r, allowed)
            if problem:
                dropped.append({"chunk_id": r["chunk_id"], "problem": problem})
                continue
            toks = json.loads(r["tokens"])
            tf = Counter(toks)
            df.update(tf.keys())
            hit = self.hit(r)
            docs.append({"row": r, "hit": hit, "tf": tf, "len": len(toks) or 1, "low": r["text"].lower(),
                         "permission": hit["meta"].get("permission") or "VERIFY_EVIDENCE",
                         "embedding": json.loads(r["embedding"]) if r.get("embedding") else None})
        corpus = {"version": meta["version"], "docs": docs, "df": df, "dropped": dropped,
                  "avgdl": (sum(d["len"] for d in docs) / len(docs)) if docs else 1.0}
        with self._lock:
            self._cache[key] = corpus
            while len(self._cache) > self._cache_cases:
                self._cache.popitem(last=False)
        return corpus

    def search(self, case_id: str, query: str, *, kinds=None, classifications=None, capabilities=None,
               identifiers=None, names=(), permissions=frozenset(), limit: int = 10, min_score: float = 0.05) -> dict:
        """Hybrid search over ``case_id``'s chunks only. ``permissions`` are the caller's case permissions."""
        corpus = self._corpus(case_id)
        q_words = words(query)
        q_ids = set(id_terms(identifier_tokens(query, names)))
        if identifiers:
            q_ids |= set(id_terms(identifiers))
        expanded = Counter()
        for w in q_words:
            for x in _CONCEPT_OF.get(w, ()):
                if x not in q_words:
                    expanded[x] = max(expanded[x], 0.5)
        n = max(1, len(corpus["docs"]))
        q_vec = None
        if self.embedder is not None and any(d["embedding"] for d in corpus["docs"]) and query.strip():
            try:
                q_vec = self.embedder.embed([query])[0]
            except Exception:   # noqa: BLE001 - fall back to lexical scoring
                q_vec = None
        scored = []
        lowered_names = [nm.lower() for nm in names]
        for d in corpus["docs"]:
            r = d["row"]
            if kinds and r["kind"] not in kinds:
                continue
            if classifications and r["classification"] not in classifications:
                continue
            if capabilities and r["capability"] not in capabilities:
                continue
            if d["permission"] not in permissions:
                continue
            s, matched = 0.0, []
            for term, weight in [(w, 1.0) for w in q_words] + list(expanded.items()):
                tf = d["tf"].get(term)
                if not tf:
                    continue
                idf = math.log(1 + (n - corpus["df"][term] + 0.5) / (corpus["df"][term] + 0.5))
                s += weight * idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * d["len"] / corpus["avgdl"]))
                matched.append(term)
            id_hits = [t for t in q_ids if d["tf"].get(t)]
            s += 6.0 * len(id_hits)
            if q_ids and not id_hits and identifiers:
                continue   # structured identifier filter
            if lowered_names:
                s += 3.0 * sum(1 for nm in lowered_names if nm in d["low"])
            if q_vec is not None and d["embedding"]:
                s += 4.0 * max(0.0, _cosine(q_vec, d["embedding"]))
            if s >= min_score:
                scored.append((s, d, matched + id_hits))
        scored.sort(key=lambda x: (-x[0], x[1]["row"]["classification"] != "FACT", x[1]["row"]["chunk_id"]))
        hits = [{**d["hit"], "score": round(s, 4), "matched": list(matched)[:12]} for s, d, matched in scored[:limit]]
        dropped = corpus["dropped"]
        if dropped and self.audit is not None:
            self.audit.log_security_violation("ASSISTANT_RETRIEVAL_ISOLATION", "assistant",
                                              {"case_id": case_id, "target_id": case_id, "dropped": len(dropped),
                                               "problems": sorted({d["problem"] for d in dropped})})
        return {"hits": hits, "considered": len(scored), "dropped": dropped, "index_version": corpus["version"],
                "expanded_terms": sorted(expanded)[:20], "semantic": "EMBEDDING" if q_vec is not None
                else "CONCEPT_EXPANSION"}

    def _case_evidence(self, case_id) -> set[str]:
        with self.repository.lock:
            return {r[0] for r in self._db().execute("SELECT evidence_id FROM trinetra_evidence WHERE case_id=?",
                                                     (case_id,))}

    @staticmethod
    def _isolation_problem(case_id, r, allowed_evidence) -> str | None:
        if r["case_id"] != case_id:
            return "CHUNK_CASE_MISMATCH"
        if sha256(r["text"]) != r["text_sha256"]:
            return "CHUNK_DIGEST_MISMATCH"
        for ref in json.loads(r["evidence_refs"]):
            if ref.get("case_id") != case_id:
                return "REFERENCE_CASE_MISMATCH"
            if ref.get("evidence_id") and ref["evidence_id"] not in allowed_evidence:
                return "REFERENCE_EVIDENCE_NOT_IN_CASE"
        return None

    @staticmethod
    def hit(r, *, score=None, matched=()) -> dict:
        return {"chunk_id": r["chunk_id"], "kind": r["kind"], "source_id": r["source_id"],
                "classification": r["classification"], "status": r["status"], "capability": r["capability"],
                "agent_id": r["agent_id"], "occurred_at": r["occurred_at"], "text": r["text"],
                "evidence_refs": json.loads(r["evidence_refs"]), "meta": json.loads(r["meta"]),
                "injection_flags": json.loads(r["injection_flags"]), "score": score, "matched": list(matched)[:12]}

    def get(self, case_id: str, chunk_id: str) -> dict | None:
        with self.repository.lock:
            r = self._db().execute("SELECT * FROM trinetra_assistant_chunks WHERE case_id=? AND chunk_id=?",
                                   (case_id, chunk_id)).fetchone()
        if r is None:
            return None
        r = dict(r)
        if self._isolation_problem(case_id, r, self._case_evidence(case_id)):
            return None
        return self.hit(r)

    def chunks(self, case_id: str, *, kinds=None, permissions=frozenset(), limit: int = 5000) -> list[dict]:
        """Structured listing (no scoring) of the case's chunks of the given kinds."""
        corpus = self._corpus(case_id)
        out = []
        for d in corpus["docs"]:
            if kinds and d["row"]["kind"] not in kinds:
                continue
            if d["permission"] not in permissions:
                continue
            out.append(dict(d["hit"]))
            if len(out) >= limit:
                break
        return out


__all__ = ["CaseIndex", "EmbeddingProvider", "INDEX_VERSION", "CONCEPTS", "trigram_similarity", "words",
           "render_record", "sha256"]
