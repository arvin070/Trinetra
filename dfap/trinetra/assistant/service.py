"""AI Investigation Assistant service (program Module 14).

"Investigation Assistant (A25)" is a decision-support component, not a workflow agent: it is deliberately
*not* registered as an executable agent in the M04 catalog, so conversational output can never become a
stored case finding or enter a forensic report. It reads only through the approved tools, which go to the
M04 registry for the agents that produced the data.

Every question: authenticate -> require case access (VERIFY_EVIDENCE or VIEW_REQUEST) -> clean and screen
the question -> refresh the case index -> run the query engine -> validate output -> store the turn in the
case-scoped conversation -> audit (metadata only, never content).
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta, timezone

from dfap.trinetra.assistant import security as S
from dfap.trinetra.assistant.conversations import ConversationStore
from dfap.trinetra.assistant.engine import DISCLAIMER, QueryEngine
from dfap.trinetra.assistant.index import CaseIndex, EmbeddingProvider
from dfap.trinetra.assistant.tools import ToolContext, ToolRunner
from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed

ASSISTANT_ID, ASSISTANT_NAME, ASSISTANT_VERSION = "A25-INVESTIGATION-ASSISTANT", "Investigation Assistant", \
    "trinetra.assistant.v1"
READ, VIEW = "VERIFY_EVIDENCE", "VIEW_REQUEST"
CASE_PERMISSIONS = ("VERIFY_EVIDENCE", "VIEW_REQUEST", "CREATE_REQUEST", "AUTHORIZE_REQUEST", "INGEST_DATASET")
MODES = {"auto", "deterministic", "model"}
ACTION_TTL_HOURS = 24


def _now():
    return datetime.now(timezone.utc)


class AssistantService:
    def __init__(self, engine, orchestration, *, resolution=None, settings=None, models=None, embedder=None):
        self.engine, self.orc = engine, orchestration
        self.guard, self.repository, self.audit = engine.guard, engine.repository, engine.audit
        settings = settings or engine.settings
        self.settings = settings
        if embedder is None and getattr(settings, "embedding_model", None):
            embedder = EmbeddingProvider(settings.ollama_base_url, settings.embedding_model)
        self.index = CaseIndex(self.repository, self.audit, embedder=embedder)
        self.models = models if models is not None else getattr(orchestration, "models", None)
        self.tools = ToolRunner(guard=self.guard, catalog=getattr(orchestration, "catalog", None),
                                graph=getattr(orchestration, "graph", None),
                                timeline=getattr(orchestration, "timeline", None),
                                anomaly=getattr(orchestration, "anomaly", None),
                                behaviour=getattr(orchestration, "behaviour", None),
                                ldra=getattr(orchestration, "ldra", None),
                                reporting=getattr(orchestration, "reporting", None),
                                resolution=resolution, repository=self.repository)
        self.query = QueryEngine(self.tools, self.index, orchestration.verification, self.models, audit=self.audit)
        self.conversations = ConversationStore(self.repository, self.audit,
                                               retention_days=getattr(settings, "assistant_retention_days", 30))

    def _db(self):
        return self.repository.connection

    # ------------------------------------------------------------------ access
    def _permissions(self, user, case_id) -> frozenset:
        out = set()
        for p in CASE_PERMISSIONS:
            try:
                self.guard.policy.require(user.user_id, p, case_id=case_id)
                out.add(p)
            except PermissionError:
                pass
        return frozenset(out)

    def _context(self, credential, case_id) -> ToolContext:
        user = self.guard.authenticate(credential)
        try:   # case membership: evidence readers and legal officers (VIEW_REQUEST) may ask questions
            self.guard.require(credential, case_id, READ)
        except AuthorizationDenied:
            self.guard.require(credential, case_id, VIEW)
        perms = self._permissions(user, case_id)
        return ToolContext(user=user, credential=credential, case_id=case_id, permissions=perms, index=self.index)

    def check_case(self, *, credential, case_id) -> None:
        self._context(credential, case_id)

    def check_conversation(self, *, credential, case_id, conversation_id) -> dict:
        ctx = self._context(credential, case_id)
        conv = self.conversations.owned(ctx.user, case_id, conversation_id)
        if conv["status"] != "OPEN":
            raise ValidationFailed("Conversation is not open")
        return conv

    # ------------------------------------------------------------------ status
    def status(self, *, credential, case_id) -> dict:
        ctx = self._context(credential, case_id)
        return {"assistant": {"id": ASSISTANT_ID, "name": ASSISTANT_NAME, "version": ASSISTANT_VERSION,
                              "role": "DECISION_SUPPORT", "registered_as_workflow_agent": False},
                "index": self.index.status(case_id), "providers": self.providers(),
                "tools": self.tools.describe(ctx), "permissions": sorted(ctx.permissions),
                "retention_days": self.conversations.retention_days, "disclaimer": DISCLAIMER}

    def providers(self) -> dict:
        m = self.models
        if m is None:
            return {"default": None, "providers": [], "deterministic_available": True}
        out = []
        for d in m.describe():
            p = m.providers[d["name"]]
            try:
                health = p.health() if p.info.kind == "HOSTED_LLM" else {"status": "NOT_CHECKED"}
            except Exception:   # noqa: BLE001
                health = {"status": "UNKNOWN"}
            out.append({**d, "health": health.get("status")})
        return {"default": m.default, "providers": out, "deterministic_available": True,
                "approved_external": sorted(m.approved_external), "usage": dict(m.usage)}

    def rebuild_index(self, *, credential, case_id) -> dict:
        self._context(credential, case_id)
        return self.index.build(case_id)

    # ------------------------------------------------------------------ conversations
    def create_conversation(self, *, credential, case_id, title="") -> dict:
        ctx = self._context(credential, case_id)
        return self.conversations.create(ctx.user, case_id, title)

    def list_conversations(self, *, credential, case_id) -> list[dict]:
        ctx = self._context(credential, case_id)
        self.conversations.purge_expired()
        return self.conversations.list(ctx.user, case_id)

    def get_conversation(self, *, credential, case_id, conversation_id) -> dict:
        ctx = self._context(credential, case_id)
        self.conversations.purge_expired()
        conv = self.conversations.owned(ctx.user, case_id, conversation_id)
        return {**conv, "messages_list": self.conversations.messages(conv),
                "integrity": self.conversations.verify(conv)}

    def close_conversation(self, *, credential, case_id, conversation_id, purge=False) -> dict:
        ctx = self._context(credential, case_id)
        conv = self.conversations.owned(ctx.user, case_id, conversation_id)
        if purge:
            return self.conversations.purge(conv, ctx.user.user_id, "OWNER_REQUEST")
        return self.conversations.close(ctx.user, conv)

    # ------------------------------------------------------------------ questions
    def ask(self, *, credential, case_id, question, conversation_id=None, mode="auto", provider=None,
            progress=None) -> dict:
        if mode not in MODES:
            raise ValidationFailed("mode must be auto, deterministic or model")
        ctx = self._context(credential, case_id)
        conv = self.conversations.owned(ctx.user, case_id, conversation_id) if conversation_id else None
        if conv is not None and conv["status"] != "OPEN":
            raise ValidationFailed("Conversation is not open")
        q = S.clean_question(question)
        if not q:
            raise ValidationFailed("question is required")
        emit = progress or (lambda *_a, **_k: None)
        emit("RECEIVED", {"chars": len(q)})
        screen = S.screen_question(q, case_id)
        if screen["flags"]:
            self.audit.log_security_violation("ASSISTANT_PROMPT_INJECTION_PATTERN", ctx.user.user_id,
                                              {"case_id": case_id, "target_id": conversation_id or case_id,
                                               "patterns": len(screen["injection_patterns"])})
        if screen["blocked"]:
            self.audit.log_security_violation("ASSISTANT_REQUEST_BLOCKED", ctx.user.user_id,
                                              {"case_id": case_id, "target_id": conversation_id or case_id,
                                               "blocked": screen["blocked"]})
        answer_id = f"ANS-{uuid.uuid4().hex[:16].upper()}"
        if screen["blocked"] or screen["decline"]:
            texts = [S.BLOCK_TEXT[b] for b in screen["blocked"]] + (
                [S.DECLINE_TEXT[screen["decline"]]] if screen["decline"] else [])
            result = {"intents": ["DECLINED" if screen["decline"] else "BLOCKED"], "entities": [],
                      "summary": " ".join(texts), "summary_sentences": [{"text": t, "claim_ids": []} for t in texts],
                      "claims": [], "excluded_claims": [], "contradictions": [], "insufficient_evidence": False,
                      "insufficient_reason": None, "citations": {}, "tool_trace": [], "proposed_actions": [],
                      "notes": [], "generation": {"mode": "DETERMINISTIC", "provider": None},
                      "output_flags": [], "disclaimer": DISCLAIMER, "focus": (conv or {}).get("focus") or {}}
        else:
            emit("INDEXING", {})
            idx = self.index.ensure(case_id)
            ctx.names = tuple(self.query_names(case_id))
            result = self.query.answer(ctx, q, focus=(conv or {}).get("focus"), mode=mode, provider=provider,
                                       progress=emit)
            result["index"] = {k: idx.get(k) for k in ("version", "chunks", "built_at", "embedding_model")}
        result.update(answer_id=answer_id, case_id=case_id, question=q, conversation_id=conversation_id,
                      security={"flags": screen["flags"], "blocked": screen["blocked"], "declined": screen["decline"],
                                "evidence_injection_warnings": sum(1 for c in result["claims"] if c.get("warning"))},
                      assistant={"id": ASSISTANT_ID, "version": ASSISTANT_VERSION},
                      created_at=_now().isoformat())
        result["proposed_actions"] = [self._propose(ctx, conv, p) for p in result["proposed_actions"]]
        for c in result["claims"]:   # source previews only for users who may read evidence
            if READ not in ctx.permissions and c["classification"] != "STATUS":
                c["text"] = S.mask_preview(c["text"])
        if READ not in ctx.permissions:
            result["citations"] = {k: {kk: v.get(kk) for kk in ("citation_id", "evidence_id", "status", "integrity")}
                                   for k, v in result["citations"].items()}
        if conv is not None:
            self.conversations.append(conv, "USER", {"question": q})
            self.conversations.append(conv, "ASSISTANT", result)
            self.conversations.set_focus(conv, result.get("focus") or {})
        self.audit.log_event("ASSISTANT_QUERY", "TRINETRAAssistant", answer_id, ctx.user.user_id,
                             {"case_id": case_id, "conversation_id": conversation_id, "intents": result["intents"],
                              "tools": [t["tool"] for t in result["tool_trace"]], "claims": len(result["claims"]),
                              "excluded": len(result["excluded_claims"]),
                              "mode": result["generation"].get("mode"), "provider": result["generation"].get("provider"),
                              "insufficient": result["insufficient_evidence"], "blocked": screen["blocked"],
                              "declined": screen["decline"]})
        emit("ANSWER", {"answer_id": answer_id})
        return result

    def query_names(self, case_id) -> list[str]:
        version = self.index.current_version(case_id)   # M16: computed once per index version
        cached = getattr(self, "_names_cache", {}).get(case_id)
        if cached and cached[0] == version:
            return cached[1]
        names = set()
        for h in self.index.chunks(case_id, kinds={"RECORD"}, permissions=frozenset({READ}), limit=50_000):
            names.update(n for n in h["meta"].get("names", []) if isinstance(n, str) and len(n) >= 4)
        out = sorted(names, key=lambda s: (-len(s), s))
        self._names_cache = {**getattr(self, "_names_cache", {}), case_id: (version, out)}
        return out

    def stream(self, *, credential, case_id, question, conversation_id=None, mode="auto", provider=None):
        """Generator of (event, payload) tuples: progress events, then the answer."""
        import queue
        import threading
        q = queue.Queue()

        def progress(event, payload):
            q.put((event, {**payload, "at": round(time.monotonic(), 3)}))

        def work():
            try:
                q.put(("answer", self.ask(credential=credential, case_id=case_id, question=question,
                                          conversation_id=conversation_id, mode=mode, provider=provider,
                                          progress=progress)))
            except Exception as exc:   # noqa: BLE001 - reported to the client as a typed error
                q.put(("error", {"error": getattr(exc, "code", "ASSISTANT_ERROR"),
                                 "message": getattr(exc, "public_message", "Assistant request failed")}))
            q.put(None)
        threading.Thread(target=work, daemon=True, name="trinetra-assistant").start()
        while True:
            item = q.get()
            if item is None:
                return
            yield item

    # ------------------------------------------------------------------ citations
    def citation(self, *, credential, case_id, chunk_id=None, record_id=None) -> dict:
        ctx = self._context(credential, case_id)
        self.index.ensure(case_id)
        hit = None
        if chunk_id:
            hit = self.index.get(case_id, chunk_id)
        elif record_id:
            hit = next((h for h in self.index.chunks(case_id, kinds={"RECORD"}, permissions=ctx.permissions)
                        if h["source_id"] == record_id), None)
        if hit is None or (hit["meta"].get("permission") or READ) not in ctx.permissions:
            raise NotFound("Citation not found in this case")
        from dfap.trinetra.reporting.citations import CitationEngine
        engine = CitationEngine(self.orc.verification, case_id)
        cites = [engine.cite(r) for r in hit["evidence_refs"][:20]]
        preview = None
        if READ in ctx.permissions and hit["kind"] == "RECORD":
            preview = {"text": hit["text"], "record": hit["meta"]}
        self.audit.log_event("ASSISTANT_CITATION_READ", "TRINETRAAssistant", hit["chunk_id"], ctx.user.user_id,
                             {"case_id": case_id, "kind": hit["kind"]})
        return {"chunk_id": hit["chunk_id"], "kind": hit["kind"], "source_id": hit["source_id"],
                "classification": hit["classification"], "agent_id": hit.get("agent_id"),
                "text": hit["text"] if READ in ctx.permissions else S.mask_preview(hit["text"]),
                "citations": cites, "preview": preview, "injection_flags": hit["injection_flags"],
                "note": "A verified citation shows the cited record exists in this case and its evidence passed "
                        "integrity verification; it does not establish that the statement is true."}

    # ------------------------------------------------------------------ proposed actions
    def _propose(self, ctx, conv, p) -> dict:
        action_id = f"ACT-{uuid.uuid4().hex[:16].upper()}"
        now = _now()
        with self.repository.transaction():
            self._db().execute(
                "INSERT INTO trinetra_assistant_actions (action_id, case_id, conversation_id, proposed_by, tool, "
                "arguments, reason, status, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (action_id, ctx.case_id, (conv or {}).get("conversation_id"), ctx.user.user_id, p["tool"],
                 json.dumps(p["arguments"]), p["description"][:500], "PROPOSED", now.isoformat(),
                 (now + timedelta(hours=ACTION_TTL_HOURS)).isoformat()))
        return {"action_id": action_id, "tool": p["tool"], "arguments": p["arguments"], "description": p["description"],
                "status": "PROPOSED", "requires_human_confirmation": True,
                "note": "Nothing has been created. Confirm to run this as yourself; downstream reviews and "
                        "designated approvals still apply."}

    def _action(self, case_id, action_id) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_assistant_actions WHERE action_id=?",
                                     (action_id,)).fetchone()
        if row is None or row["case_id"] != case_id:
            raise NotFound("Action not found")
        return dict(row)

    def actions(self, *, credential, case_id) -> list[dict]:
        ctx = self._context(credential, case_id)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_assistant_actions WHERE case_id=? AND proposed_by=? "
                                      "ORDER BY created_at DESC LIMIT 100", (case_id, ctx.user.user_id)).fetchall()
        return [{**dict(r), "arguments": json.loads(r["arguments"]),
                 "result": json.loads(r["result"]) if r["result"] else None} for r in rows]

    def decide_action(self, *, credential, case_id, action_id, decision) -> dict:
        if decision not in {"CONFIRM", "REJECT"}:
            raise ValidationFailed("decision must be CONFIRM or REJECT")
        ctx = self._context(credential, case_id)
        row = self._action(case_id, action_id)
        if row["proposed_by"] != ctx.user.user_id:
            self.audit.log_security_violation("ASSISTANT_ACTION_NOT_OWNER", ctx.user.user_id,
                                              {"case_id": case_id, "target_id": action_id})
            raise NotFound("Action not found")
        if not getattr(ctx.user, "is_human", False):
            raise AuthorizationDenied("A human must confirm assistant actions")
        if row["status"] != "PROPOSED":
            raise ValidationFailed(f"Action is already {row['status']}")
        now = _now()
        status, result = "REJECTED", None
        if row["expires_at"] < now.isoformat():
            status = "EXPIRED"
        elif decision == "CONFIRM":
            res = self.tools.run(ctx, row["tool"], json.loads(row["arguments"]), confirmed=True)
            status = "CONFIRMED" if res["status"] == "COMPLETED" else "FAILED"
            result = {"status": res["status"], "data": res.get("data"), "error": res.get("error"),
                      "detail": res.get("detail")}
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_assistant_actions SET status=?, decided_by=?, decided_at=?, result=? "
                               "WHERE action_id=? AND status='PROPOSED'",
                               (status, ctx.user.user_id, now.isoformat(), json.dumps(result, default=str),
                                action_id))
        self.audit.log_event(f"ASSISTANT_ACTION_{status}", "TRINETRAAssistant", action_id, ctx.user.user_id,
                             {"case_id": case_id, "tool": row["tool"]})
        out = self._action(case_id, action_id)
        return {**out, "arguments": json.loads(out["arguments"]), "result": result}


__all__ = ["AssistantService", "ASSISTANT_ID", "ASSISTANT_NAME"]
