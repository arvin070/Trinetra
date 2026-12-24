"""Case-scoped assistant conversations (program Module 14, M14.07).

* A conversation belongs to one case and one user. It is addressed under its case only; any other case id,
  another user's conversation or an unknown id is reported as "not found" (no existence oracle), and the
  mismatch is audited.
* Messages are append-only and hash-chained (``entry_hash = sha256(previous_hash | seq | role | content
  digest | created_at)``); ``verify`` recomputes the chain.
* Follow-up context ("focus") is the entity list of the previous answer in the same conversation; nothing
  is shared between conversations or cases.
* Retention: a conversation expires ``TRINETRA_ASSISTANT_RETENTION_DAYS`` (default 30) after its last
  activity. Purging removes message content and keeps the chain entries (digests, timestamps) as
  tombstones. Cases under an active legal hold are not purged.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.errors import NotFound, ValidationFailed

GENESIS = "0" * 64


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _h(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


class ConversationStore:
    def __init__(self, repository, audit, *, retention_days: int = 30, max_messages: int = 400):
        self.repository, self.audit = repository, audit
        self.retention_days, self.max_messages = retention_days, max_messages

    def _db(self):
        return self.repository.connection

    def create(self, user, case_id: str, title: str = "") -> dict:
        now = _now()
        cid = f"CNV-{uuid.uuid4().hex[:16].upper()}"
        title = (title or "Investigation questions").strip()[:120]
        with self.repository.transaction():
            self._db().execute(
                "INSERT INTO trinetra_assistant_conversations (conversation_id, case_id, owner, title, status, "
                "created_at, last_activity_at, expires_at, focus) VALUES (?,?,?,?,?,?,?,?,?)",
                (cid, case_id, user.user_id, title, "OPEN", _iso(now), _iso(now),
                 _iso(now + timedelta(days=self.retention_days)), "{}"))
        self.audit.log_event("ASSISTANT_CONVERSATION_CREATED", "TRINETRAAssistant", cid, user.user_id,
                             {"case_id": case_id})
        return self.describe(cid)

    def describe(self, conversation_id: str) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_assistant_conversations WHERE conversation_id=?",
                                     (conversation_id,)).fetchone()
            n = self._db().execute("SELECT COUNT(*) FROM trinetra_assistant_messages WHERE conversation_id=?",
                                   (conversation_id,)).fetchone()[0]
        if row is None:
            raise NotFound("Conversation not found")
        out = dict(row)
        out["focus"] = json.loads(out["focus"] or "{}")
        out["messages"] = n
        out["retention_days"] = self.retention_days
        return out

    def owned(self, user, case_id: str, conversation_id: str) -> dict:
        """The conversation, only if it belongs to ``case_id`` and ``user``; otherwise NotFound."""
        try:
            conv = self.describe(conversation_id)
        except NotFound:
            raise NotFound("Conversation not found") from None
        if conv["case_id"] != case_id or conv["owner"] != user.user_id:
            self.audit.log_security_violation("ASSISTANT_CONVERSATION_ACCESS_DENIED", user.user_id,
                                              {"case_id": case_id, "target_id": conversation_id,
                                               "reason": "CASE_MISMATCH" if conv["case_id"] != case_id else "NOT_OWNER"})
            raise NotFound("Conversation not found")
        return conv

    def list(self, user, case_id: str) -> list[dict]:
        with self.repository.lock:
            rows = self._db().execute(
                "SELECT conversation_id FROM trinetra_assistant_conversations WHERE case_id=? AND owner=? "
                "ORDER BY last_activity_at DESC LIMIT 100", (case_id, user.user_id)).fetchall()
        return [self.describe(r[0]) for r in rows]

    def append(self, conv: dict, role: str, content: dict) -> dict:
        if conv["status"] != "OPEN":
            raise ValidationFailed("Conversation is not open")
        body = json.dumps(content, sort_keys=True, default=str)
        now = _now()
        with self.repository.transaction():
            db = self._db()
            last = db.execute("SELECT seq, entry_hash FROM trinetra_assistant_messages WHERE conversation_id=? "
                              "ORDER BY seq DESC LIMIT 1", (conv["conversation_id"],)).fetchone()
            seq = (last["seq"] + 1) if last else 1
            if seq > self.max_messages:
                raise ValidationFailed("Conversation is full; start a new one")
            prev = last["entry_hash"] if last else GENESIS
            digest = hashlib.sha256(body.encode()).hexdigest()
            entry = _h(prev, seq, role, digest, _iso(now))
            mid = f"MSG-{uuid.uuid4().hex[:16].upper()}"
            db.execute("INSERT INTO trinetra_assistant_messages (conversation_id, seq, message_id, case_id, role, "
                       "content, content_sha256, previous_hash, entry_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (conv["conversation_id"], seq, mid, conv["case_id"], role, body, digest, prev, entry, _iso(now)))
            db.execute("UPDATE trinetra_assistant_conversations SET last_activity_at=?, expires_at=? WHERE "
                       "conversation_id=?", (_iso(now), _iso(now + timedelta(days=self.retention_days)),
                                             conv["conversation_id"]))
        return {"message_id": mid, "seq": seq, "role": role, "created_at": _iso(now), "entry_hash": entry}

    def set_focus(self, conv: dict, focus: dict):
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_assistant_conversations SET focus=? WHERE conversation_id=?",
                               (json.dumps(focus or {}, default=str)[:4000], conv["conversation_id"]))

    def messages(self, conv: dict, *, limit: int = 200) -> list[dict]:
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_assistant_messages WHERE conversation_id=? AND case_id=? "
                                      "ORDER BY seq LIMIT ?", (conv["conversation_id"], conv["case_id"],
                                                               limit)).fetchall()
        return [{"message_id": r["message_id"], "seq": r["seq"], "role": r["role"], "created_at": r["created_at"],
                 "content": json.loads(r["content"]) if r["content"] is not None else None,
                 "purged": r["purged_at"] is not None, "content_sha256": r["content_sha256"]} for r in rows]

    def verify(self, conv: dict) -> dict:
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_assistant_messages WHERE conversation_id=? ORDER BY seq",
                                      (conv["conversation_id"],)).fetchall()
        prev, problems = GENESIS, []
        for r in rows:
            if r["previous_hash"] != prev or r["entry_hash"] != _h(prev, r["seq"], r["role"], r["content_sha256"],
                                                                   r["created_at"]):
                problems.append({"seq": r["seq"], "problem": "CHAIN_BROKEN"})
            if r["content"] is not None and hashlib.sha256(r["content"].encode()).hexdigest() != r["content_sha256"]:
                problems.append({"seq": r["seq"], "problem": "CONTENT_DIGEST_MISMATCH"})
            prev = r["entry_hash"]
        return {"conversation_id": conv["conversation_id"], "messages": len(rows), "valid": not problems,
                "problems": problems}

    def close(self, user, conv: dict) -> dict:
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_assistant_conversations SET status='CLOSED' WHERE conversation_id=? "
                               "AND status='OPEN'", (conv["conversation_id"],))
        self.audit.log_event("ASSISTANT_CONVERSATION_CLOSED", "TRINETRAAssistant", conv["conversation_id"],
                             user.user_id, {"case_id": conv["case_id"]})
        return self.describe(conv["conversation_id"])

    def _on_hold(self, case_id) -> bool:
        with self.repository.lock:
            rows = self._db().execute("SELECT hold_id, action FROM trinetra_legal_hold_events WHERE case_id=? "
                                      "ORDER BY at, rowid", (case_id,)).fetchall()
        state = {}
        for r in rows:
            state[r["hold_id"]] = r["action"]
        return any(v == "PLACED" for v in state.values())

    def purge(self, conv: dict, actor: str, reason: str) -> dict:
        if self._on_hold(conv["case_id"]):
            return {"conversation_id": conv["conversation_id"], "purged": False, "reason": "LEGAL_HOLD"}
        now = _iso(_now())
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_assistant_messages SET content=NULL, purged_at=? WHERE "
                               "conversation_id=? AND content IS NOT NULL", (now, conv["conversation_id"]))
            self._db().execute("UPDATE trinetra_assistant_conversations SET status='PURGED', focus='{}' WHERE "
                               "conversation_id=?", (conv["conversation_id"],))
        self.audit.log_event("ASSISTANT_CONVERSATION_PURGED", "TRINETRAAssistant", conv["conversation_id"], actor,
                             {"case_id": conv["case_id"], "reason": reason})
        return {"conversation_id": conv["conversation_id"], "purged": True, "reason": reason}

    def purge_expired(self, now: datetime | None = None) -> list[dict]:
        now = _iso(now or _now())
        with self.repository.lock:
            rows = self._db().execute("SELECT conversation_id FROM trinetra_assistant_conversations WHERE expires_at<? "
                                      "AND status!='PURGED'", (now,)).fetchall()
        return [self.purge(self.describe(r[0]), "retention", "RETENTION_EXPIRED") for r in rows]


__all__ = ["ConversationStore"]
