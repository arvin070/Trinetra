"""Chain of custody (program Module 11, M11.04-M11.05).

One append-only, hash-chained log per case: ``entry_hash = SHA-256(prev_hash || canonical entry)``.

Events come from two places:

* **imported**, idempotently (each has a unique ``source_key``), from the records other modules already
  keep: M02 processing history (upload, processing, quarantine, original reads), the audit journal (agent
  evidence access, timeline and LDRA document exports) and the derived-run tables of Modules 03-10
  (transformations). Imports run before every custody read, verification or export;
* **native**: acquisition from a file, verification results, manifest and bundle exports, retention,
  legal holds and dispositions.

Keyed checkpoints (HMAC-SHA256 over case, sequence and head hash) use a key derived from the configured
audit key; the key is never stored or returned, only its id. A checkpoint lets a holder of the key detect
truncation or rewriting of the chain up to that point. It is a keyed MAC, not a public-key signature.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone

from dfap.trinetra.evidence.schema import canonical_json
from dfap.trinetra.log import mask_identifiers

GENESIS = "0" * 64
CATEGORIES = {"ACQUISITION", "UPLOAD", "ACCESS", "PROCESSING", "TRANSFORMATION", "TRANSFER", "EXPORT",
              "VERIFICATION", "RETENTION", "LEGAL_HOLD", "DISPOSITION"}
HISTORY_CATEGORY = {"RECEIVED": "UPLOAD", "DUPLICATE_SUBMISSION": "UPLOAD", "NORMALIZED": "PROCESSING",
                    "QUARANTINED": "PROCESSING", "FAILED": "PROCESSING", "JOB_INTERRUPTED": "PROCESSING",
                    "ORIGINAL_READ": "ACCESS"}
# Derived runs: table -> (label, algorithm-version column, hash column, agent)
RUN_TABLES = {
    "trinetra_fusion_runs": ("FUSION_RUN", "fusion_version", "output_sha256", "A12-DIGITAL-FOOTPRINT-FUSION"),
    "trinetra_er_runs": ("ENTITY_RESOLUTION_RUN", "er_version", "output_sha256", "A03-ENTITY-RESOLUTION"),
    "trinetra_graph_versions": ("GRAPH_VERSION", "graph_version", "content_sha256", "A04-LINK-ANALYSIS"),
    "trinetra_behaviour_runs": ("BEHAVIOUR_RUN", "behaviour_version", "output_sha256", "A09-BEHAVIOUR-ANALYSIS"),
    "trinetra_anomaly_runs": ("ANOMALY_RUN", "anomaly_version", "output_sha256", "A10-ANOMALY-DETECTION"),
    "trinetra_timeline_runs": ("TIMELINE_RUN", "timeline_version", "output_sha256", "A11-TIMELINE-RECONSTRUCTION"),
    "trinetra_ldra_analyses": ("GAP_ANALYSIS", "ldra_version", "output_sha256", "A24-EVIDENCE-GAP-IDENTIFICATION"),
}
AUDIT_EXPORTS = {"TIMELINE_EXPORTED": "TIMELINE_EXPORT", "LDRA_DOCUMENT_EXPORTED": "LEGAL_REQUEST_DOCUMENT_EXPORT"}
_DROP = {"raw", "content", "raw_fields", "password", "token", "credential", "secret", "key"}


def _now():
    return datetime.now(timezone.utc).isoformat()


def mask(value, depth=0):
    """Custody details never carry evidence content; identifiers in free text are masked."""
    if depth > 4:
        return "…"
    if isinstance(value, str):
        return mask_identifiers(value)[:300]
    if isinstance(value, dict):
        return {k: mask(v, depth + 1) for k, v in value.items() if str(k).lower() not in _DROP}
    if isinstance(value, (list, tuple)):
        return [mask(v, depth + 1) for v in list(value)[:50]]
    return value


def entry_hash(prev: str, entry: dict) -> str:
    return hashlib.sha256((prev + canonical_json(entry)).encode()).hexdigest()


class CustodyLog:
    def __init__(self, repository, audit):
        self.repository, self.audit = repository, audit
        key = getattr(audit, "key", None)
        self._key = hmac.new(key, b"trinetra-custody-checkpoint-v1", hashlib.sha256).digest() if key else None
        self.key_id = hashlib.sha256(self._key).hexdigest()[:16] if self._key else None

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ keyed MAC
    def sign(self, message: str) -> str | None:
        return hmac.new(self._key, message.encode(), hashlib.sha256).hexdigest() if self._key else None

    def check_signature(self, message: str, signature: str | None) -> bool:
        return bool(self._key and signature and hmac.compare_digest(self.sign(message), signature))

    # ------------------------------------------------------------------ append
    def _append(self, case_id, *, category, action, actor, evidence_id=None, detail=None, occurred_at=None,
                source_key=None):
        """Inside a transaction. Returns the new sequence, or None when source_key was already recorded."""
        assert category in CATEGORIES, category
        source_key = source_key or f"native:{uuid.uuid4().hex}"
        if self._db().execute("SELECT 1 FROM trinetra_custody_events WHERE source_key=?", (source_key,)).fetchone():
            return None
        last = self._db().execute("SELECT case_seq, entry_hash FROM trinetra_custody_events WHERE case_id=? ORDER BY "
                                  "case_seq DESC LIMIT 1", (case_id,)).fetchone()
        seq, prev = (last["case_seq"] + 1, last["entry_hash"]) if last else (1, GENESIS)
        entry = {"case_id": case_id, "case_seq": seq, "recorded_at": _now(), "occurred_at": occurred_at or _now(),
                 "evidence_id": evidence_id, "category": category, "action": action, "actor": actor,
                 "detail": mask(detail or {}), "source_key": source_key}
        h = entry_hash(prev, entry)
        self._db().execute("INSERT INTO trinetra_custody_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (case_id, seq, entry["recorded_at"], entry["occurred_at"], evidence_id, category, action,
                            actor, canonical_json(entry["detail"]), source_key, prev, h))
        return seq

    def record(self, case_id, **kwargs):
        with self.repository.transaction():
            self.sync_locked()
            return self._append(case_id, **kwargs)

    # ------------------------------------------------------------------ import
    def _position(self, source):
        row = self._db().execute("SELECT position FROM trinetra_custody_sync WHERE source=?", (source,)).fetchone()
        return row["position"] if row else 0

    def _set_position(self, source, position):
        self._db().execute("INSERT INTO trinetra_custody_sync VALUES (?,?) ON CONFLICT(source) DO UPDATE SET "
                           "position=excluded.position", (source, position))

    def sync(self):
        with self.repository.transaction():
            self.sync_locked()

    def sync_locked(self):
        db, pending = self._db(), []
        pos = self._position("processing_history")
        rows = db.execute("SELECT h.rowid AS rid, h.*, e.grant_id, e.source_name, e.source_sha256 FROM "
                          "trinetra_processing_history h JOIN trinetra_evidence e USING(evidence_id) WHERE h.rowid>? "
                          "ORDER BY h.rowid", (pos,)).fetchall()
        for r in rows:
            category = HISTORY_CATEGORY.get(r["action"], "PROCESSING")
            if r["action"] == "RECEIVED" and str(r["grant_id"]).startswith("LDRA-GRANT-"):
                category = "TRANSFER"   # received from a provider under an approved legal request (Module 10)
            detail = {"source": "M02_PROCESSING_HISTORY", "history_sequence": r["sequence"],
                      "source_name": r["source_name"], "source_sha256": r["source_sha256"],
                      "grant_id": r["grant_id"], "detail": json.loads(r["detail"])}
            pending.append((r["at"], f"ph:{r['evidence_id']}:{r['sequence']}", r["case_id"],
                            dict(category=category, action=r["action"], actor=r["actor"],
                                 evidence_id=r["evidence_id"], detail=detail, occurred_at=r["at"])))
            pos = max(pos, r["rid"])
        self._set_position("processing_history", pos)
        pos = self._position("audit")
        for r in db.execute("SELECT sequence, payload FROM audit WHERE sequence>? ORDER BY sequence", (pos,)).fetchall():
            pos = r["sequence"]
            try:
                event = json.loads(r["payload"])
            except ValueError:
                continue
            action, meta = event.get("action"), event.get("metadata") or {}
            at = event.get("timestamp") or _now()
            if action == "AGENT_EVIDENCE_ACCESS":
                for ev in meta.get("evidence_ids", []):
                    pending.append((at, f"audit:{r['sequence']}:{ev}", event["entity_id"],
                                    dict(category="ACCESS", action="AGENT_EVIDENCE_ACCESS", actor=event["actor_id"],
                                         evidence_id=ev, occurred_at=at,
                                         detail={"source": "AUDIT_JOURNAL", "audit_sequence": r["sequence"],
                                                 "agent_id": meta.get("agent_id"), "task_id": meta.get("task_id"),
                                                 "workflow_id": meta.get("workflow_id")})))
            elif action in AUDIT_EXPORTS:
                case_id = meta.get("case_id") or event["entity_id"]
                pending.append((at, f"audit:{r['sequence']}", case_id,
                                dict(category="EXPORT", action=AUDIT_EXPORTS[action], actor=event["actor_id"],
                                     occurred_at=at, detail={"source": "AUDIT_JOURNAL", "audit_sequence": r["sequence"],
                                                             **{k: meta.get(k) for k in ("version", "format", "state",
                                                                                         "sha256", "document_sha256",
                                                                                         "file_sha256")}})))
        self._set_position("audit", pos)
        for table, (label, algo, hcol, agent) in RUN_TABLES.items():
            pos = self._position(table)
            for r in db.execute(f"SELECT rowid AS rid, case_id, version, created_at, created_by, {algo} AS algo, "
                                f"{hcol} AS h, input_digest FROM {table} WHERE rowid>? ORDER BY rowid", (pos,)):
                pending.append((r["created_at"], f"run:{table}:{r['case_id']}:{r['version']}", r["case_id"],
                                dict(category="TRANSFORMATION", action=label, actor=r["created_by"],
                                     occurred_at=r["created_at"],
                                     detail={"source": table, "version": r["version"], "algorithm_version": r["algo"],
                                             "agent_id": agent, "output_sha256": r["h"],
                                             "input_digest": r["input_digest"]})))
                pos = max(pos, r["rid"])
            self._set_position(table, pos)
        for _, key, case_id, kwargs in sorted(pending, key=lambda p: (p[0], p[1])):
            self._append(case_id, source_key=key, **kwargs)

    # ------------------------------------------------------------------ reads and verification
    def events(self, case_id, evidence_id=None, category=None) -> list[dict]:
        self.sync()
        q, args = "SELECT * FROM trinetra_custody_events WHERE case_id=?", [case_id]
        if evidence_id:
            q, args = q + " AND (evidence_id=? OR evidence_id IS NULL)", args + [evidence_id]
        if category:
            q, args = q + " AND category=?", args + [category]
        with self.repository.lock:
            rows = self._db().execute(q + " ORDER BY case_seq", args).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def head(self, case_id):
        with self.repository.lock:
            row = self._db().execute("SELECT case_seq, entry_hash FROM trinetra_custody_events WHERE case_id=? ORDER BY "
                                     "case_seq DESC LIMIT 1", (case_id,)).fetchone()
        return {"case_seq": row["case_seq"], "head_hash": row["entry_hash"]} if row else {"case_seq": 0,
                                                                                         "head_hash": GENESIS}

    def checkpoint(self, case_id, actor) -> dict:
        with self.repository.transaction():
            self.sync_locked()
            head = self.head(case_id)
            at = _now()
            cid = f"CKP-{uuid.uuid4().hex[:20].upper()}"
            sig = self.sign(f"{case_id}:{head['case_seq']}:{head['head_hash']}:{at}")
            self._db().execute("INSERT INTO trinetra_custody_checkpoints VALUES (?,?,?,?,?,?,?,?,?)",
                               (cid, case_id, head["case_seq"], head["head_hash"], at, actor, self.key_id,
                                "HMAC-SHA256" if sig else "NONE", sig))
        return {"checkpoint_id": cid, "case_id": case_id, **head, "created_at": at, "key_id": self.key_id,
                "algorithm": "HMAC-SHA256" if sig else "NONE", "signature": sig}

    def verify(self, case_id) -> dict:
        self.sync()
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_custody_events WHERE case_id=? ORDER BY case_seq",
                                      (case_id,)).fetchall()
            checkpoints = self._db().execute("SELECT * FROM trinetra_custody_checkpoints WHERE case_id=? ORDER BY "
                                             "created_at", (case_id,)).fetchall()
        problems, prev, hashes = [], GENESIS, {}
        for n, r in enumerate(rows, 1):
            entry = {"case_id": r["case_id"], "case_seq": r["case_seq"], "recorded_at": r["recorded_at"],
                     "occurred_at": r["occurred_at"], "evidence_id": r["evidence_id"], "category": r["category"],
                     "action": r["action"], "actor": r["actor"], "detail": json.loads(r["detail"]),
                     "source_key": r["source_key"]}
            if r["case_seq"] != n:
                problems.append({"code": "SEQUENCE_GAP", "case_seq": r["case_seq"]})
            if r["prev_hash"] != prev or entry_hash(prev, entry) != r["entry_hash"]:
                problems.append({"code": "CHAIN_BROKEN", "case_seq": r["case_seq"]})
                break
            prev = r["entry_hash"]
            hashes[r["case_seq"]] = r["entry_hash"]
        verified_checkpoints = 0
        for c in checkpoints:
            message = f"{case_id}:{c['case_seq']}:{c['head_hash']}:{c['created_at']}"
            if c["signature"] and not self.check_signature(message, c["signature"]):
                problems.append({"code": "CHECKPOINT_SIGNATURE_INVALID", "checkpoint_id": c["checkpoint_id"]})
            elif c["case_seq"] and hashes.get(c["case_seq"]) != c["head_hash"]:
                problems.append({"code": "CHECKPOINT_MISMATCH", "checkpoint_id": c["checkpoint_id"],
                                 "detail": "the chain no longer contains the checkpointed head (truncated or rewritten)"})
            elif c["signature"]:
                verified_checkpoints += 1
        audit_ok = self.audit.verify_integrity() if hasattr(self.audit, "verify_integrity") else None
        if audit_ok is False:
            problems.append({"code": "AUDIT_JOURNAL_INTEGRITY_FAILURE"})
        return {"case_id": case_id, "valid": not problems, "entries": len(rows), "head": prev,
                "checkpoints": len(checkpoints), "checkpoints_verified": verified_checkpoints,
                "audit_journal_valid": audit_ok, "key_id": self.key_id, "problems": problems,
                "guarantee": "Detects modification, reordering or removal of custody entries up to the latest keyed "
                             "checkpoint, by anyone without the key. Entries appended after the last checkpoint are "
                             "protected by the hash chain and database triggers only."}
