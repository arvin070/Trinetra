"""TRINETRA Multi-AI Agent Orchestration Engine (M04).

A lightweight, dependency-free orchestrator on the existing SQLite repository
and a bounded thread pool. LangGraph/Celery/Redis were not needed: workflows
are small DAGs on one host, state must live beside the evidence it governs,
and every transition must be audited in the same transaction.

Execution model
* ``create_workflow`` authenticates the caller, validates the request,
  plans one task per step (deterministic agent selection) and stores it.
* ``_advance`` is the only place that decides what runs next: tasks whose
  dependencies are COMPLETED/SKIPPED are QUEUED on a priority queue;
  failures and blocks propagate to dependents; terminal workflows are summarized.
* worker threads claim a task with a compare-and-set update (no duplicate
  execution), re-authorize the principal, run the agent in a watched thread
  with a deadline, validate its output, persist it immutably, fold it into the
  shared context, publish events and handle approvals, retries and failures.
* every state change is appended to a hash-chained workflow history.
"""
from __future__ import annotations

import itertools
import json
import queue
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from dfap.trinetra.access import READ
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import (
    AuthenticationRequired, AuthorizationDenied, CapacityExceeded, EvidenceIntegrityError, NotFound, SourceConflict,
    TrinetraError, ValidationFailed,
)
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.log import get_logger, log_context
from dfap.trinetra.orchestration.agent import CancelToken, ExecutionContext, TaskCancelled
from dfap.trinetra.orchestration.contracts import (
    SATISFIED, TERMINAL, AgentInput, ApprovalKind, TaskState, WorkflowRequest,
)
from dfap.trinetra.orchestration.context import merge_agent_output
from dfap.trinetra.orchestration.events import COMPLETION_EVENTS, Event, EventType
from dfap.trinetra.orchestration.workflows import validate_dag

log = get_logger("orchestration")
GENESIS = "0" * 64
ENGINE_AGENT = "TRINETRA-ORCHESTRATOR"
ALLOWED_PARAMETERS = {"evidence_ids", "gaps", "max_merge_approvals", "pinned_agents", "er_mode",
                      "behaviour_interval", "report_template", "report_use_model"}
RETRYABLE = (CapacityExceeded, TimeoutError, OSError, sqlite3.OperationalError, ConnectionError)
NON_RETRYABLE = (ValidationFailed, AuthorizationDenied, AuthenticationRequired, NotFound, EvidenceIntegrityError,
                 SourceConflict)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


class OrchestrationEngine:
    def __init__(self, *, guard, repository, audit, catalog, library, events, context, approvals, ingestion,
                 settings, models=None, resolution=None, start: bool = True):
        self.guard, self.repository, self.audit = guard, repository, audit
        self.catalog, self.library, self.events, self.context = catalog, library, events, context
        self.approvals, self.ingestion, self.settings = approvals, ingestion, settings
        self.models, self.resolution = models, resolution
        apply_migrations(repository)
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._tokens: dict[str, CancelToken] = {}
        # Completions in flight per workflow: a task's state commit and its context merge happen in two steps,
        # and no other thread (sweeper, sibling tasks) may advance the workflow in between - otherwise the
        # workflow status, or a dependent task's context_version, could miss that task's output.
        self._completing: dict[str, int] = {}
        self._completing_lock = threading.Lock()
        self._timers: list[threading.Timer] = []
        self._stop = threading.Event()
        self._workers: list[threading.Thread] = []
        self._progress_at: dict[str, float] = {}
        approvals.on_decided(self._approval_decided)
        approvals.on_action(self._approval_action)
        if start:
            self.start()

    # =========================================================== lifecycle
    def start(self):
        if self._workers:
            return
        self._stop.clear()
        self.recover()
        for i in range(self.settings.orchestration_workers):
            worker = threading.Thread(target=self._work, name=f"trinetra-orchestrator-{i}", daemon=True)
            worker.start()
            self._workers.append(worker)

    def shutdown(self, wait: bool = True):
        self._stop.set()
        for token in list(self._tokens.values()):
            token.cancel("engine shutdown")
        for timer in self._timers:
            timer.cancel()
        for _ in self._workers:
            self._queue.put((-1, -1, None, 0))
        if wait:
            for worker in self._workers:
                worker.join(timeout=10)
        self._workers = []

    def _db(self):
        return self.repository.connection

    # =========================================================== history
    def _history(self, workflow_id, case_id, actor, kind, *, task_id=None, state=None, detail=None):
        prev = self._db().execute("SELECT entry_hash FROM trinetra_workflow_history WHERE workflow_id=? "
                                  "ORDER BY seq DESC LIMIT 1", (workflow_id,)).fetchone()
        prev_hash = prev["entry_hash"] if prev else GENESIS
        at = _iso()
        body = {"workflow_id": workflow_id, "case_id": case_id, "at": at, "actor": actor, "kind": kind,
                "task_id": task_id, "state": state, "detail": detail or {}}
        entry_hash = sha256_text(prev_hash + canonical_json(body))
        self._db().execute("INSERT INTO trinetra_workflow_history (workflow_id, case_id, at, actor, kind, task_id, "
                           "state, detail, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (workflow_id, case_id, at, actor, kind, task_id, state, canonical_json(detail or {}),
                            prev_hash, entry_hash))

    def verify_history(self, workflow_id: str) -> bool:
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_workflow_history WHERE workflow_id=? ORDER BY seq",
                                      (workflow_id,)).fetchall()
        prev = GENESIS
        for r in rows:
            body = {"workflow_id": r["workflow_id"], "case_id": r["case_id"], "at": r["at"], "actor": r["actor"],
                    "kind": r["kind"], "task_id": r["task_id"], "state": r["state"], "detail": json.loads(r["detail"])}
            if r["prev_hash"] != prev or sha256_text(prev + canonical_json(body)) != r["entry_hash"]:
                return False
            prev = r["entry_hash"]
        return True

    def _event(self, event_type, case_id, workflow_id, *, payload=None, source=ENGINE_AGENT, refs=None,
               dedup=None, correlation=None):
        try:
            stored, _ = self.events.publish(Event(event_type=event_type, case_id=case_id, workflow_id=workflow_id,
                                                  source_agent=source, payload=payload or {},
                                                  evidence_refs=refs or [], correlation_id=correlation or workflow_id,
                                                  dedup_key=dedup))
            return stored
        except TrinetraError:
            log.warning("event rejected", extra={"event_type": str(event_type)})
            return None

    # =========================================================== create / plan
    def create_workflow(self, *, credential: str, request: dict) -> dict:
        try:
            req = WorkflowRequest(**(request or {}))
        except (ValidationError, TypeError):
            raise ValidationFailed("Invalid workflow request") from None
        user = self.guard.require(credential, req.case_id, READ)
        definition = self.library.get(req.workflow)
        validate_dag(definition, self.settings.max_tasks_per_workflow)
        params = self._validate_parameters(req.parameters)
        with self.repository.transaction():
            if req.idempotency_key:
                row = self._db().execute("SELECT * FROM trinetra_workflows WHERE case_id=? AND idempotency_key=?",
                                         (req.case_id, req.idempotency_key)).fetchone()
                if row:
                    if row["name"] != req.workflow or row["objective"] != req.objective or \
                            json.loads(row["parameters"]) != params:
                        raise SourceConflict("Idempotency key was already used for a different request")
                    return self.get_workflow_internal(row["workflow_id"])
            active = self._db().execute("SELECT case_id FROM trinetra_workflows WHERE status NOT IN "
                                        "('COMPLETED','FAILED','BLOCKED','CANCELLED','SKIPPED')").fetchall()
            if len(active) >= self.settings.max_active_workflows or \
                    sum(1 for r in active if r["case_id"] == req.case_id) >= self.settings.max_active_workflows_per_case \
                    or self._queue.qsize() >= self.settings.orchestration_queue_size:
                raise CapacityExceeded()
            workflow_id = f"WFL-{uuid.uuid4().hex[:16].upper()}"
            now = _now()
            definition_json = canonical_json(definition.model_dump(mode="json"))
            self._db().execute(
                "INSERT INTO trinetra_workflows (workflow_id, case_id, name, definition, definition_sha256, objective, "
                "parameters, priority, requested_by, idempotency_key, status, created_at, updated_at, deadline_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (workflow_id, req.case_id, definition.name, definition_json, sha256_text(definition_json),
                 req.objective, canonical_json(params), req.priority, user.user_id, req.idempotency_key,
                 TaskState.PENDING.value, _iso(now), _iso(now),
                 _iso(now + timedelta(seconds=self.settings.workflow_timeout_seconds))))
            self._history(workflow_id, req.case_id, user.user_id, "WORKFLOW_CREATED", state="PENDING",
                          detail={"name": definition.name, "version": definition.version,
                                  "objective_sha256": sha256_text(req.objective), "parameters": sorted(params)})
            self._plan(workflow_id, req.case_id, definition, params, user, req.priority)
            self.audit.log_event("WORKFLOW_CREATED", "TRINETRAWorkflow", req.case_id, user.user_id,
                                 {"workflow_id": workflow_id, "name": definition.name,
                                  "definition_sha256": sha256_text(definition_json)})
        self._seed_context(workflow_id, req, user)
        self._event(EventType.WORKFLOW_STARTED, req.case_id, workflow_id,
                    payload={"name": definition.name, "objective_sha256": sha256_text(req.objective),
                             "steps": len(definition.steps), "priority": req.priority},
                    dedup=f"{workflow_id}:started")
        self._advance(workflow_id)
        return self.get_workflow_internal(workflow_id)

    def _validate_parameters(self, params: dict) -> dict:
        if not isinstance(params, dict) or set(params) - ALLOWED_PARAMETERS:
            raise ValidationFailed(f"Workflow parameters may only contain: {sorted(ALLOWED_PARAMETERS)}")
        if len(canonical_json(params)) > 64 * 1024:
            raise ValidationFailed("Workflow parameters are too large")
        ids = params.get("evidence_ids")
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > 10_000):
            raise ValidationFailed("evidence_ids must be a list of evidence ids")
        pinned = params.get("pinned_agents")
        if pinned is not None and (not isinstance(pinned, dict) or not all(isinstance(v, str) for v in pinned.values())):
            raise ValidationFailed("pinned_agents maps agent ids to versions")
        if "behaviour_interval" in params and params["behaviour_interval"] not in {"day", "week", "month"}:
            raise ValidationFailed("behaviour_interval must be day, week or month")
        if "er_mode" in params and params["er_mode"] not in {"auto", "full", "incremental"}:
            raise ValidationFailed("er_mode must be auto, full or incremental")
        if "max_merge_approvals" in params and not (isinstance(params["max_merge_approvals"], int)
                                                    and 0 <= params["max_merge_approvals"] <= 50):
            raise ValidationFailed("max_merge_approvals must be 0-50")
        if "report_template" in params and not (isinstance(params["report_template"], str)
                                                and 3 <= len(params["report_template"]) <= 64):
            raise ValidationFailed("report_template must be a report template id")
        if "report_use_model" in params and not isinstance(params["report_use_model"], bool):
            raise ValidationFailed("report_use_model must be true or false")
        return params

    def _plan(self, workflow_id, case_id, definition, params, user, wf_priority):
        for step in definition.steps:
            agent_id = agent_version = None
            state, reason = TaskState.PENDING, None
            timeout = step.timeout_seconds or self.settings.task_timeout_seconds
            if step.kind == "AGENT":
                spec, why = self.catalog.select(step.capability, params.get("pinned_agents"))
                if spec is None:
                    state = TaskState.BLOCKED if step.required else TaskState.SKIPPED
                    reason = f"UNAVAILABLE: {why}"
                else:
                    agent_id, agent_version = spec.agent_id, spec.version
                    timeout = min(timeout, spec.resources.max_seconds)
                    try:  # least privilege: the requester must hold the agent's permission for this case
                        self.guard.require_principal(user.user_id, case_id, spec.resources.permission)
                    except AuthorizationDenied:
                        state, reason = TaskState.BLOCKED, f"PERMISSION_REQUIRED: {spec.resources.permission}"
            task_id = f"TSK-{uuid.uuid4().hex[:16].upper()}"
            self._db().execute(
                "INSERT INTO trinetra_tasks (task_id, workflow_id, case_id, step_id, kind, capability, agent_id, "
                "agent_version, state, state_reason, required, priority, depends_on, parameters, max_attempts, "
                "timeout_seconds, approval_kind, created_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, workflow_id, case_id, step.step_id, step.kind, step.capability, agent_id, agent_version,
                 state.value, reason, int(step.required), wf_priority * 10 + step.priority,
                 canonical_json(step.depends_on), canonical_json(step.parameters),
                 step.max_attempts or self.settings.max_task_attempts, timeout,
                 step.approval.value if step.approval else None, _iso(),
                 _iso() if state in TERMINAL else None))
            self._history(workflow_id, case_id, ENGINE_AGENT, "TASK_PLANNED", task_id=task_id, state=state.value,
                          detail={"step_id": step.step_id, "capability": step.capability, "agent_id": agent_id,
                                  "agent_version": agent_version, "reason": reason})

    def _seed_context(self, workflow_id, req, user):
        with self.repository.lock:
            inventory = self._db().execute(
                "SELECT e.evidence_id, e.source_sha256, e.detected_domain, e.status, "
                "(SELECT count(*) FROM trinetra_records r WHERE r.evidence_id=e.evidence_id) AS records "
                "FROM trinetra_evidence e WHERE e.case_id=? ORDER BY e.received_at", (req.case_id,)).fetchall()

        def mutate(content):
            content["objectives"] = (content["objectives"] + [{"workflow_id": workflow_id, "objective": req.objective,
                                                               "requested_by": user.user_id, "at": _iso()}])[-200:]
            content["principals"][user.user_id] = {"role": getattr(user, "role", None),
                                                   "is_human": bool(getattr(user, "is_human", False)),
                                                   "permission_checked": READ}
            for r in inventory:
                entry = content["evidence"].setdefault(r["evidence_id"], {})
                entry.update(source_sha256=r["source_sha256"], domain=r["detected_domain"], status=r["status"])
                content["normalized_evidence"][r["evidence_id"]] = {"records": r["records"]}
            content["workflows"][workflow_id] = {"name": req.workflow, "status": "PENDING", "created_at": _iso()}

        self.context.update_with_retry(req.case_id, author=user.user_id, reason=f"workflow {workflow_id} started",
                                       mutate=mutate, workflow_id=workflow_id)

    # =========================================================== advancing
    def _tasks(self, workflow_id):
        return {r["step_id"]: r for r in self._db().execute("SELECT * FROM trinetra_tasks WHERE workflow_id=?",
                                                              (workflow_id,)).fetchall()}

    def _set_task(self, task, state: TaskState, reason=None, actor=ENGINE_AGENT, **fields):
        sets = {"state": state.value, "state_reason": reason, **fields}
        if state in TERMINAL:
            sets.setdefault("finished_at", _iso())
        clause = ", ".join(f"{k}=?" for k in sets)
        self._db().execute(f"UPDATE trinetra_tasks SET {clause} WHERE task_id=?", (*sets.values(), task["task_id"]))
        self._history(task["workflow_id"], task["case_id"], actor, "TASK_STATE", task_id=task["task_id"],
                      state=state.value, detail={"step_id": task["step_id"], "reason": reason})

    def _advance(self, workflow_id: str):
        with self._completing_lock:
            if self._completing.get(workflow_id):
                return   # a task of this workflow is mid-completion; it advances the workflow when done
        ready = []
        finished = None
        with self.repository.transaction():
            wf = self._db().execute("SELECT * FROM trinetra_workflows WHERE workflow_id=?", (workflow_id,)).fetchone()
            if wf is None or TaskState(wf["status"]) in TERMINAL:
                return
            tasks = self._tasks(workflow_id)
            if _now() > datetime.fromisoformat(wf["deadline_at"]):
                for t in tasks.values():
                    if TaskState(t["state"]) not in TERMINAL:
                        if t["task_id"] in self._tokens:
                            self._tokens[t["task_id"]].cancel("workflow deadline")
                        self._set_task(t, TaskState.FAILED, "WORKFLOW_TIMEOUT")
                tasks = self._tasks(workflow_id)
            self._expire_approvals(tasks)
            tasks = self._tasks(workflow_id)
            changed = True
            while changed:
                changed = False
                for step_id, t in sorted(tasks.items()):
                    state = TaskState(t["state"])
                    if state not in {TaskState.PENDING, TaskState.WAITING_FOR_DEPENDENCY}:
                        continue
                    deps = [tasks[d] for d in json.loads(t["depends_on"])]
                    bad = [d for d in deps if TaskState(d["state"]) in {TaskState.FAILED, TaskState.BLOCKED,
                                                                        TaskState.CANCELLED}]
                    if bad:
                        self._set_task(t, TaskState.BLOCKED,
                                       f"DEPENDENCY_{bad[0]['state']}: {bad[0]['step_id']}")
                        changed = True
                    elif all(TaskState(d["state"]) in SATISFIED for d in deps):
                        self._set_task(t, TaskState.QUEUED)
                        ready.append(t)
                        changed = True
                    elif state is TaskState.PENDING:
                        self._set_task(t, TaskState.WAITING_FOR_DEPENDENCY)
                        changed = True
                    if changed:
                        tasks = self._tasks(workflow_id)
                        break
            states = {TaskState(t["state"]) for t in tasks.values()}
            done = sum(1 for t in tasks.values() if TaskState(t["state"]) in TERMINAL)
            progress = round(done / len(tasks), 4) if tasks else 1.0
            if all(s in TERMINAL for s in states):
                finished = self._finalize(wf, tasks, progress)
            else:
                if states & {TaskState.RUNNING, TaskState.QUEUED, TaskState.RETRYING}:
                    status = TaskState.RUNNING
                elif TaskState.WAITING_FOR_APPROVAL in states:
                    status = TaskState.WAITING_FOR_APPROVAL
                else:
                    status = TaskState.RUNNING
                if wf["status"] != status.value:
                    self._history(workflow_id, wf["case_id"], ENGINE_AGENT, "WORKFLOW_STATE", state=status.value)
                self._db().execute("UPDATE trinetra_workflows SET status=?, progress=?, updated_at=? WHERE workflow_id=?",
                                   (status.value, progress, _iso(), workflow_id))
        for t in ready:
            self._queue.put((t["priority"], next(self._seq), t["task_id"], t["attempts"] + 1))
        if finished:
            self._announce_finished(finished)

    def _finalize(self, wf, tasks, progress):
        states = {s: TaskState(t["state"]) for s, t in tasks.items()}
        required = {s for s, t in tasks.items() if t["required"]}
        reason = None
        if any(v is TaskState.CANCELLED for v in states.values()):
            status, reason = TaskState.CANCELLED, wf["status_reason"] or "cancelled"
        elif any(states[s] is TaskState.FAILED for s in required):
            status = TaskState.FAILED
            reason = "; ".join(f"{s}: {tasks[s]['state_reason']}" for s in sorted(required)
                               if states[s] is TaskState.FAILED)[:4000]
        elif any(states[s] is TaskState.BLOCKED for s in required):
            status = TaskState.BLOCKED
            reason = "; ".join(f"{s}: {tasks[s]['state_reason']}" for s in sorted(required)
                               if states[s] is TaskState.BLOCKED)[:4000]
        else:
            status = TaskState.COMPLETED
        # optional steps that did not run for a reason other than "not affected" limit the outcome
        limited = [s for s, t in tasks.items() if not t["required"] and states[s] is not TaskState.COMPLETED
                   and not (t["state_reason"] or "").startswith("NOT_AFFECTED")]
        outcome = None
        if status is TaskState.COMPLETED:
            outcome = "COMPLETED_WITH_LIMITATIONS" if limited else "COMPLETED"
        summary = self._summary(wf, tasks, status, outcome, reason)
        self._db().execute("UPDATE trinetra_workflows SET status=?, outcome=?, status_reason=?, progress=?, "
                           "updated_at=?, finished_at=?, summary=? WHERE workflow_id=?",
                           (status.value, outcome, reason, 1.0 if status is TaskState.COMPLETED else progress,
                            _iso(), _iso(), canonical_json(summary), wf["workflow_id"]))
        self._history(wf["workflow_id"], wf["case_id"], ENGINE_AGENT, "WORKFLOW_FINISHED", state=status.value,
                      detail={"outcome": outcome, "reason": reason})
        self.audit.log_event("WORKFLOW_FINISHED", "TRINETRAWorkflow", wf["case_id"], ENGINE_AGENT,
                             {"workflow_id": wf["workflow_id"], "status": status.value, "outcome": outcome,
                              "summary_sha256": sha256_text(canonical_json(summary))})
        return {"workflow_id": wf["workflow_id"], "case_id": wf["case_id"], "name": wf["name"],
                "status": status.value, "outcome": outcome, "progress": progress, "reason": reason}

    def _announce_finished(self, info):
        self._event(EventType.WORKFLOW_COMPLETED, info["case_id"], info["workflow_id"],
                    payload={"name": info["name"], "status": info["status"], "outcome": info["outcome"],
                             "progress": info["progress"], "reason": (info["reason"] or "")[:1000] or None},
                    dedup=f"{info['workflow_id']}:finished:{info['status']}")

        def mutate(content):
            content["workflows"].setdefault(info["workflow_id"], {}).update(
                status=info["status"], outcome=info["outcome"], finished_at=_iso())

        try:
            self.context.update_with_retry(info["case_id"], author=ENGINE_AGENT, mutate=mutate,
                                           reason=f"workflow {info['workflow_id']} {info['status']}",
                                           workflow_id=info["workflow_id"])
        except TrinetraError:
            log.warning("context update after workflow failed")

    def _summary(self, wf, tasks, status, outcome, reason) -> dict:
        steps, limitations, unavailable = [], [], []
        findings_by_status, evidence = {}, set()
        for step_id, t in sorted(tasks.items(), key=lambda kv: kv[1]["created_at"] + kv[0]):
            output = self._result(t["result_id"]) if t["result_id"] else None
            if output:
                for f in output["findings"]:
                    findings_by_status[f["status"]] = findings_by_status.get(f["status"], 0) + 1
                limitations += [f"{step_id}: {x}" for x in output["limitations"][:20]]
                evidence |= set(output["evidence_accessed"])
            if (t["state_reason"] or "").startswith("UNAVAILABLE"):
                unavailable.append({"step_id": step_id, "capability": t["capability"], "required": bool(t["required"]),
                                    "reason": t["state_reason"]})
            steps.append({"step_id": step_id, "capability": t["capability"], "kind": t["kind"], "state": t["state"],
                          "reason": t["state_reason"], "agent_id": t["agent_id"], "agent_version": t["agent_version"],
                          "attempts": t["attempts"], "started_at": t["started_at"], "finished_at": t["finished_at"],
                          "approval_id": t["approval_id"],
                          "findings": len(output["findings"]) if output else 0})
        if unavailable:
            limitations.insert(0, "Capabilities not executed because no operational agent exists: "
                               + ", ".join(u["capability"] for u in unavailable))
        return {"workflow_id": wf["workflow_id"], "name": wf["name"], "case_id": wf["case_id"], "status": status.value,
                "outcome": outcome, "reason": reason, "steps": steps, "unavailable_capabilities": unavailable,
                "findings_by_status": findings_by_status, "evidence_accessed": len(evidence),
                "limitations": limitations[:200],
                "interpretation": "Agent findings are investigative leads with cited evidence; they do not "
                                  "establish identity, intent or guilt."}

    # =========================================================== worker
    def _work(self):
        while not self._stop.is_set():
            try:
                _, _, task_id, attempt = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if task_id is None:
                return
            try:
                self._execute(task_id, attempt)
            except Exception:  # never let a worker die
                log.exception("orchestrator worker error")

    def _claim(self, task_id, attempt):
        with self.repository.transaction():
            cur = self._db().execute("UPDATE trinetra_tasks SET state='RUNNING', attempts=?, started_at=?, "
                                     "next_attempt_at=NULL WHERE task_id=? AND state='QUEUED' AND attempts=?",
                                     (attempt, _iso(), task_id, attempt - 1))
            if cur.rowcount != 1:
                return None, None
            task = self._db().execute("SELECT * FROM trinetra_tasks WHERE task_id=?", (task_id,)).fetchone()
            wf = self._db().execute("SELECT * FROM trinetra_workflows WHERE workflow_id=?",
                                    (task["workflow_id"],)).fetchone()
            self._history(task["workflow_id"], task["case_id"], ENGINE_AGENT, "TASK_STATE", task_id=task_id,
                          state="RUNNING", detail={"step_id": task["step_id"], "attempt": attempt})
        return task, wf

    def _execute(self, task_id, attempt):
        task, wf = self._claim(task_id, attempt)
        if task is None:
            return  # already claimed, cancelled or superseded: duplicate delivery is ignored
        base = {"task_id": task_id, "step_id": task["step_id"], "agent_id": task["agent_id"],
                "agent_version": task["agent_version"], "attempt": attempt}
        with log_context(case_id=task["case_id"], workflow_id=task["workflow_id"], task_id=task_id):
            if task["kind"] != "AGENT":
                try:
                    self._engine_step(task, wf, attempt)
                except Exception as exc:  # an engine step never leaves a task RUNNING
                    log.exception("engine step failed")
                    with self.repository.transaction():
                        self._set_task(task, TaskState.FAILED, f"ENGINE_STEP_ERROR: {type(exc).__name__}")
                return self._advance(task["workflow_id"])
            spec = self.catalog.spec(task["agent_id"], task["agent_version"])
            try:
                principal = self.guard.require_principal(wf["requested_by"], task["case_id"],
                                                         spec.resources.permission)
                agent = self.catalog.implementation(spec.agent_id, spec.version)
                if self.catalog.status(spec)["state"] != "AVAILABLE":
                    raise ValidationFailed(f"{spec.name} is no longer available")
            except (AuthorizationDenied, NotFound, ValidationFailed) as exc:
                with self.repository.transaction():
                    self._set_task(task, TaskState.FAILED, f"{type(exc).__name__}: {exc}"[:500])
                self._event(EventType.AGENT_EXECUTION_FAILED, task["case_id"], task["workflow_id"],
                            payload={**base, "error_code": getattr(exc, "code", "ERROR"), "retryable": False},
                            source=task["agent_id"], dedup=f"{task_id}:{attempt}:failed")
                return self._advance(task["workflow_id"])
            self._event(EventType.AGENT_EXECUTION_STARTED, task["case_id"], task["workflow_id"], payload=base,
                        source=spec.agent_id, dedup=f"{task_id}:{attempt}:started")
            token = CancelToken()
            self._tokens[task_id] = token
            ctx = ExecutionContext(
                case_id=task["case_id"], workflow_id=task["workflow_id"], task_id=task_id,
                principal_id=principal.user_id, is_human=bool(getattr(principal, "is_human", False)),
                correlation_id=f"{task['workflow_id']}:{task['step_id']}:{attempt}",
                deadline=time.monotonic() + task["timeout_seconds"], cancel=token, user=principal,
                models=self.models if spec.resources.uses_model else None,
                _progress=lambda f, note, t=task, b=base: self._report_progress(t, b, f, note))
            payload = self._input(task, wf)
            outcome, output, error, seconds, cpu = self._run_watched(agent, ctx, payload, task["timeout_seconds"])
            self._tokens.pop(task_id, None)
            wid = task["workflow_id"]
            with self._completing_lock:
                self._completing[wid] = self._completing.get(wid, 0) + 1
            try:
                self._complete(task, wf, spec, attempt, base, outcome, output, error, seconds, cpu, ctx)
            finally:
                with self._completing_lock:
                    left = self._completing.pop(wid) - 1
                    if left:
                        self._completing[wid] = left
            self._advance(wid)   # after the context merge; whichever completion finishes last advances

    def _run_watched(self, agent, ctx, payload, timeout):
        box = {}

        def target():
            started = time.thread_time()
            try:
                data = agent.validate_input(payload)
                result = agent.execute(ctx, data)
                box["output"] = agent.validate_output(ctx, result)
            except BaseException as exc:  # noqa: BLE001 - classified by the caller
                box["error"] = exc
            finally:
                try:
                    agent.cleanup(ctx)
                except Exception:
                    log.warning("agent cleanup failed")
                box["cpu"] = time.thread_time() - started

        start = time.monotonic()
        runner = threading.Thread(target=target, name=f"agent-{ctx.task_id}", daemon=True)
        runner.start()
        runner.join(timeout)
        seconds = time.monotonic() - start
        if runner.is_alive():
            ctx.cancel.cancel("timeout")  # cooperative agents stop; a late result is discarded
            return "TIMEOUT", None, TimeoutError(f"exceeded {timeout:g} s"), seconds, 0.0
        error = box.get("error")
        if error is None:
            return "COMPLETED", box["output"], None, seconds, box.get("cpu", 0.0)
        if isinstance(error, TaskCancelled):
            return "CANCELLED", None, error, seconds, box.get("cpu", 0.0)
        return "ERROR", None, error, seconds, box.get("cpu", 0.0)

    def _report_progress(self, task, base, fraction, note):
        key = task["task_id"]
        if time.monotonic() - self._progress_at.get(key, 0) < 0.5 and fraction < 1:
            return
        self._progress_at[key] = time.monotonic()
        with self.repository.lock:
            self._db().execute("UPDATE trinetra_tasks SET progress=? WHERE task_id=?", (fraction, key))
        self._event(EventType.AGENT_EXECUTION_PROGRESS, task["case_id"], task["workflow_id"],
                    payload={**base, "progress": round(fraction, 3), "note": note}, source=task["agent_id"] or ENGINE_AGENT,
                    dedup=f"{key}:{base['attempt']}:progress:{round(fraction, 2)}")

    def _input(self, task, wf) -> dict:
        with self.repository.lock:  # one shared SQLite connection: every read holds the lock
            return self._input_locked(task, wf)

    def _input_locked(self, task, wf) -> dict:
        tasks = self._tasks(task["workflow_id"])
        by_step = {t["step_id"]: t for t in tasks.values()}
        ancestors, stack = set(), list(json.loads(task["depends_on"]))
        while stack:
            step = stack.pop()
            if step not in ancestors:
                ancestors.add(step)
                stack.extend(json.loads(by_step[step]["depends_on"]))
        upstream = {}
        for step in sorted(ancestors):
            t = by_step[step]
            if t["state"] == TaskState.COMPLETED.value and t["result_id"]:
                out = self._result(t["result_id"])
                upstream[t["capability"]] = {"agent_id": out["agent_id"], "status": out["status"],
                                             "summary": out["summary"], "artifacts": out["artifacts"],
                                             "findings": [{k: f[k] for k in ("finding_id", "kind", "status",
                                                                              "review_required")}
                                                          for f in out["findings"][:200]]}
        params = {**json.loads(task["parameters"])}
        wf_params = json.loads(wf["parameters"])
        for key in ("gaps", "max_merge_approvals", "er_mode", "behaviour_interval", "report_template",
                    "report_use_model"):
            if key in wf_params:
                params[key] = wf_params[key]
        scoped = (upstream.get("EVIDENCE_INVENTORY") or {}).get("artifacts", {}).get("scoped_evidence_ids")
        if task["capability"] == "EVIDENCE_INTEGRITY_VERIFICATION" and scoped is not None:
            params["evidence_ids"] = scoped
        return AgentInput(case_id=task["case_id"], workflow_id=task["workflow_id"], task_id=task["task_id"],
                          objective=wf["objective"], parameters=params, upstream=upstream,
                          context_version=self.context.snapshot(task["case_id"])["version"],
                          capability=task["capability"]).model_dump()

    def _result(self, result_id) -> dict | None:
        row = self._db().execute("SELECT output, output_sha256 FROM trinetra_task_results WHERE result_id=?",
                                 (result_id,)).fetchone()
        if row is None:
            return None
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return json.loads(row["output"])

    def _store_result(self, task, attempt, output: dict) -> str:
        body = canonical_json(output)
        result_id = f"RES-{uuid.uuid4().hex[:16].upper()}"
        self._db().execute("INSERT INTO trinetra_task_results VALUES (?,?,?,?,?,?,?,?,?)",
                           (result_id, task["task_id"], task["workflow_id"], task["case_id"], attempt,
                            output["status"], _iso(), body, sha256_text(body)))
        return result_id

    def _complete(self, task, wf, spec, attempt, base, outcome, output, error, seconds, cpu, ctx):
        output_dict = output.model_dump(mode="json") if output is not None else None
        size = len(canonical_json(output_dict)) if output_dict else 0
        if output_dict and size > self.settings.max_agent_output_bytes:
            outcome, error, output_dict = "ERROR", ValidationFailed("Agent output exceeds the size limit"), None
        reads = sorted(set(ctx.evidence_reads) | set((output_dict or {}).get("evidence_accessed", [])))
        self.catalog.metrics.record(spec.agent_id, outcome if outcome != "ERROR" else "FAILED", seconds, cpu, size,
                                    None if error is None else type(error).__name__)
        approval_ids, blocking_approval, retry_flag = [], None, False
        with self.repository.transaction():
            current = self._db().execute("SELECT * FROM trinetra_tasks WHERE task_id=?", (task["task_id"],)).fetchone()
            still_running = current["state"] == TaskState.RUNNING.value and current["attempts"] == attempt
            if reads:
                self.audit.log_event("AGENT_EVIDENCE_ACCESS", "TRINETRAWorkflowTask", task["case_id"],
                                     ctx.principal_id, {"workflow_id": task["workflow_id"], "task_id": task["task_id"],
                                                        "agent_id": spec.agent_id, "evidence_ids": reads[:500],
                                                        "evidence_count": len(reads)})
            result_id = self._store_result(task, attempt, output_dict) if output_dict else None
            if not still_running:
                self._history(task["workflow_id"], task["case_id"], ENGINE_AGENT, "LATE_RESULT_DISCARDED",
                              task_id=task["task_id"], detail={"attempt": attempt, "outcome": outcome})
                return
            if outcome == "COMPLETED" and output_dict["status"] == "COMPLETED":
                for req in output.approval_requests:
                    approval, _ = self.approvals.request(
                        case_id=task["case_id"], kind=req.kind, subject=req.subject, reason=req.reason,
                        requested_by=spec.agent_id, workflow_id=task["workflow_id"], task_id=task["task_id"],
                        blocking=req.blocking, evidence_refs=[r.model_dump(exclude_none=True) for r in req.evidence_refs])
                    approval_ids.append(approval)
                    if req.blocking and blocking_approval is None:
                        blocking_approval = approval
                if task["approval_kind"] and blocking_approval is None:
                    blocking_approval, _ = self.approvals.request(
                        case_id=task["case_id"], kind=ApprovalKind(task["approval_kind"]),
                        subject={"workflow_id": task["workflow_id"], "step_id": task["step_id"],
                                 "agent_id": spec.agent_id, "result_id": result_id,
                                 "result_sha256": sha256_text(canonical_json(output_dict)),
                                 "summary": output_dict["summary"], "artifacts": output_dict["artifacts"]},
                        reason=f"Checkpoint after {task['step_id']}: {task['approval_kind']} requires human approval",
                        requested_by=ENGINE_AGENT, workflow_id=task["workflow_id"], task_id=task["task_id"],
                        blocking=True)
                    approval_ids.append(blocking_approval)
                if blocking_approval:
                    self._set_task(current, TaskState.WAITING_FOR_APPROVAL, f"APPROVAL: {blocking_approval['kind']}",
                                   result_id=result_id, approval_id=blocking_approval["approval_id"], progress=1.0)
                else:
                    self._set_task(current, TaskState.COMPLETED, None, result_id=result_id, progress=1.0)
            elif outcome == "CANCELLED":
                self._set_task(current, TaskState.CANCELLED, "cancelled during execution", result_id=result_id)
            else:
                retryable = outcome == "TIMEOUT" or (error is not None and isinstance(error, RETRYABLE)) or (
                    error is not None and not isinstance(error, NON_RETRYABLE) and not isinstance(error, TrinetraError))
                if output_dict and output_dict["status"] == "FAILED":
                    retryable = any(e["retryable"] for e in output_dict["errors"]) and bool(output_dict["errors"])
                    reason = "; ".join(e["message"] for e in output_dict["errors"]) or "agent reported failure"
                else:
                    reason = f"{outcome}: {type(error).__name__}: {error}"[:500] if error else outcome
                retry_flag = retryable and attempt < current["max_attempts"]
                if retry_flag:
                    delay = self.settings.retry_backoff_seconds * (2 ** (attempt - 1))
                    self._set_task(current, TaskState.RETRYING, reason, result_id=result_id,
                                   next_attempt_at=_iso(_now() + timedelta(seconds=delay)))
                    self._schedule_retry(task["task_id"], attempt, delay)
                else:
                    self._set_task(current, TaskState.FAILED, reason, result_id=result_id)
        # events and context outside the state transaction
        if outcome == "COMPLETED" and output_dict and output_dict["status"] == "COMPLETED":
            self._event(EventType.AGENT_EXECUTION_COMPLETED, task["case_id"], task["workflow_id"],
                        payload={**base, "findings": len(output_dict["findings"]),
                                 "elapsed_seconds": round(seconds, 4)},
                        source=spec.agent_id, dedup=f"{task['task_id']}:{attempt}:completed")
            domain = COMPLETION_EVENTS.get(task["capability"])
            if domain:
                self._event(domain, task["case_id"], task["workflow_id"], source=spec.agent_id,
                            payload=self._domain_payload(domain, base, output_dict),
                            dedup=f"{task['task_id']}:{attempt}:{domain.value}")
            if task["capability"] == "EVIDENCE_INTEGRITY_VERIFICATION":
                self._event(EventType.EVIDENCE_VALIDATED, task["case_id"], task["workflow_id"], source=spec.agent_id,
                            payload={**base, "evidence_checked": output_dict["summary"].get("evidence_checked"),
                                     "integrity_failures": output_dict["summary"].get("integrity_failures")},
                            dedup=f"{task['task_id']}:{attempt}:validated")
            for approval in approval_ids:
                self._approval_event(approval, task)
            try:
                self.context.update_with_retry(
                    task["case_id"], author=ctx.principal_id, workflow_id=task["workflow_id"],
                    reason=f"{task['step_id']} completed",
                    mutate=lambda content: _fold(content, task, output_dict, approval_ids))
            except TrinetraError:
                log.warning("context merge failed")
        elif outcome != "CANCELLED":
            self._event(EventType.AGENT_EXECUTION_FAILED, task["case_id"], task["workflow_id"], source=spec.agent_id,
                        payload={**base, "error_code": getattr(error, "code", outcome) if error else "AGENT_FAILED",
                                 "retryable": retry_flag,
                                 "reason": (str(error) if error else "agent reported failure")[:500]},
                        dedup=f"{task['task_id']}:{attempt}:failed")

    @staticmethod
    def _domain_payload(domain, base, out):
        payload = {**base, "summary": {k: v for k, v in out["summary"].items()
                                       if isinstance(v, (int, float, str, bool)) or v is None}}
        if domain is EventType.FUSION_COMPLETED:
            delta = out["artifacts"].get("delta") or {}
            payload.update(fusion_run_version=out["artifacts"].get("fusion_run_version"),
                           unchanged=out["artifacts"].get("unchanged"),
                           delta_counts={k: len(v) for k, v in delta.items() if isinstance(v, list)})
        elif domain is EventType.ENTITY_RESOLUTION_COMPLETED:
            payload.update(er_run_version=out["artifacts"].get("er_run_version"),
                           unchanged=out["artifacts"].get("unchanged"))
        elif domain is EventType.EVIDENCE_VERIFIED:
            payload.update(evidence_checked=out["summary"].get("evidence_checked"),
                           integrity_failures=out["summary"].get("integrity_failures"))
        elif domain is EventType.LEGAL_REQUEST_DRAFTED:
            drafts = out["artifacts"].get("drafts", [])
            payload.update(drafts_created=len(drafts), request_ids=[d["request_id"] for d in drafts])
        return payload

    def _approval_event(self, approval, task):
        self._event(EventType.HUMAN_APPROVAL_REQUIRED, approval["case_id"], approval["workflow_id"],
                    payload={"approval_id": approval["approval_id"], "kind": approval["kind"],
                             "blocking": approval["blocking"], "task_id": task["task_id"],
                             "step_id": task["step_id"], "expires_at": approval["expires_at"]},
                    dedup=f"{approval['approval_id']}:required")

    def _schedule_retry(self, task_id, attempt, delay):
        def fire():
            if self._stop.is_set():
                return
            with self.repository.transaction():
                task = self._db().execute("SELECT * FROM trinetra_tasks WHERE task_id=?", (task_id,)).fetchone()
                if task is None or task["state"] != TaskState.RETRYING.value or task["attempts"] != attempt:
                    return
                self._set_task(task, TaskState.QUEUED, f"retry {attempt + 1}")
            self._queue.put((task["priority"], next(self._seq), task_id, attempt + 1))

        timer = threading.Timer(delay, fire)
        timer.daemon = True
        self._timers = [t for t in self._timers if t.is_alive()] + [timer]
        timer.start()

    # =========================================================== engine steps
    def _engine_step(self, task, wf, attempt):
        params = json.loads(task["parameters"])
        wf_params = json.loads(wf["parameters"])
        definition = json.loads(wf["definition"])
        output = {"agent_id": ENGINE_AGENT, "agent_version": "trinetra.orchestration.v1", "case_id": task["case_id"],
                  "status": "COMPLETED", "summary": {}, "findings": [], "artifacts": {}, "explanation": "",
                  "confidence": None, "limitations": [], "errors": [], "approval_requests": [],
                  "evidence_accessed": [], "metadata": {}, "schema_version": "trinetra.orchestration.v1"}
        block = None
        skip_descendants = None
        with self.repository.transaction():
            if task["kind"] == "PRECONDITION":
                query = "SELECT evidence_id, received_at, detected_domain FROM trinetra_evidence WHERE case_id=? " \
                        "AND status='PROCESSED'"
                args = [task["case_id"]]
                if params.get("domain"):
                    query, args = query + " AND detected_domain=?", args + [params["domain"]]
                rows = self._db().execute(query + " ORDER BY received_at", args).fetchall()
                scoped = None
                if definition.get("incremental"):
                    if wf_params.get("evidence_ids") is not None:
                        known = {r["evidence_id"] for r in rows}
                        missing = [e for e in wf_params["evidence_ids"] if e not in known]
                        if missing:
                            block = f"PRECONDITION: {len(missing)} requested evidence item(s) are not processed in this case"
                        scoped = list(wf_params["evidence_ids"])
                    else:
                        # baseline: the latest earlier workflow whose fusion step completed
                        last = self._db().execute(
                            "SELECT max(w.created_at) AS t FROM trinetra_workflows w JOIN trinetra_tasks t "
                            "ON t.workflow_id=w.workflow_id WHERE w.case_id=? AND w.workflow_id<>? AND "
                            "t.capability='DIGITAL_FOOTPRINT_FUSION' AND t.state='COMPLETED'",
                            (task["case_id"], task["workflow_id"])).fetchone()["t"]
                        scoped = [r["evidence_id"] for r in rows if last is None or r["received_at"] > last]
                    if not block and not scoped:
                        block = "PRECONDITION: no additional processed evidence since the last completed fusion"
                if not rows and not block:
                    block = ("PRECONDITION: no processed evidence" +
                             (f" of domain {params['domain']}" if params.get("domain") else "") +
                             " in this case; upload it through the ingestion API")
                output["summary"] = {"processed_evidence": len(rows), "domain": params.get("domain")}
                output["artifacts"] = {"evidence_ids": [r["evidence_id"] for r in rows][:10_000]}
                if scoped is not None:
                    output["artifacts"]["scoped_evidence_ids"] = scoped
                    if scoped and not block:
                        self._event(EventType.ADDITIONAL_EVIDENCE_RECEIVED, task["case_id"], task["workflow_id"],
                                    payload={"evidence_ids": scoped[:500]}, dedup=f"{task['task_id']}:additional")
            else:  # IMPACT_ANALYSIS
                fusion = None
                for t in self._tasks(task["workflow_id"]).values():
                    if t["capability"] == "DIGITAL_FOOTPRINT_FUSION" and t["result_id"]:
                        fusion = self._result(t["result_id"])
                delta = (fusion or {}).get("artifacts", {}).get("delta") or {}
                changed = {k: v for k, v in delta.items() if k != "previous_version" and v}
                unchanged = bool((fusion or {}).get("artifacts", {}).get("unchanged"))
                affected = bool(changed) and not unchanged
                output["summary"] = {"affected": affected, "changed_categories": sorted(changed)}
                output["artifacts"] = {"affected_findings": sorted({x if isinstance(x, str) else x.get("correlation_id")
                                                                    for v in changed.values() for x in v})[:5000],
                                       "fusion_run_version": (fusion or {}).get("artifacts", {}).get("fusion_run_version")}
                output["explanation"] = ("New evidence changed fused correlations or footprints; dependent agents "
                                         "re-run." if affected else "Fusion inputs and results are unchanged; "
                                         "dependent agents are not re-run.")
                if not affected:
                    skip_descendants = "NOT_AFFECTED: fusion results unchanged by the additional evidence"
            result_id = self._store_result(task, attempt, output)
            if block:
                self._set_task(task, TaskState.BLOCKED, block, result_id=result_id)
            else:
                self._set_task(task, TaskState.COMPLETED, None, result_id=result_id, progress=1.0)
            if skip_descendants:
                self._skip_descendants(task, skip_descendants)

    def _skip_descendants(self, task, reason):
        tasks = self._tasks(task["workflow_id"])
        frontier, seen = [task["step_id"]], set()
        while frontier:
            current = frontier.pop()
            for t in tasks.values():
                if current in json.loads(t["depends_on"]) and t["step_id"] not in seen:
                    seen.add(t["step_id"])
                    frontier.append(t["step_id"])
        for step in sorted(seen):
            t = self._db().execute("SELECT * FROM trinetra_tasks WHERE task_id=?", (tasks[step]["task_id"],)).fetchone()
            if TaskState(t["state"]) not in TERMINAL:
                self._set_task(t, TaskState.SKIPPED, reason)

    # =========================================================== approvals
    def _expire_approvals(self, tasks):
        for t in tasks.values():
            if t["state"] == TaskState.WAITING_FOR_APPROVAL.value and t["approval_id"]:
                approval = self.approvals.get_internal(t["approval_id"])
                if approval["status"] == "EXPIRED":
                    self._set_task(t, TaskState.BLOCKED, "APPROVAL_EXPIRED")

    def _approval_action(self, approval, decision, credential):
        """Ambiguous-merge decisions become the reviewer's own entity-resolution decision (merge or reject)."""
        if approval["kind"] != ApprovalKind.AMBIGUOUS_ENTITY_MERGE.value:
            return None
        if self.resolution is None:
            raise ValidationFailed("Entity resolution service is not configured")
        if decision == "APPROVED":
            op = self.resolution.merge(credential=credential, case_id=approval["case_id"],
                                       entity_ids=approval["subject"]["entity_ids"],
                                       reason=f"Approved ambiguous merge {approval['approval_id']}",
                                       review_id=approval["subject"].get("review_id"))
            return {"er_operation_id": op.get("operation_id"), "applies_on_next_resolution": True}
        if hasattr(self.resolution, "review"):
            act = self.resolution.review(credential=credential, case_id=approval["case_id"], action="REJECT",
                                         entity_ids=approval["subject"]["entity_ids"],
                                         reason=f"Rejected ambiguous merge {approval['approval_id']}")
            return {"er_action_id": act["action_id"], "applies_on_next_resolution": True}
        return None

    def _approval_decided(self, approval):
        decision = approval["decision"]["decision"]
        self._event(EventType.HUMAN_APPROVAL_DECIDED, approval["case_id"], approval["workflow_id"] or approval["case_id"],
                    payload={"approval_id": approval["approval_id"], "kind": approval["kind"], "decision": decision,
                             "task_id": approval["task_id"], "decided_by": approval["decision"]["decided_by"]},
                    dedup=f"{approval['approval_id']}:decided")

        def mutate(content):
            content["approvals"][approval["approval_id"]] = {"kind": approval["kind"], "status": decision,
                                                             "decided_by": approval["decision"]["decided_by"]}
            if approval["kind"] == ApprovalKind.DISPUTED_EVIDENCE_INTERPRETATION.value or \
                    approval["kind"] == ApprovalKind.AMBIGUOUS_ENTITY_MERGE.value:
                content["investigator_feedback"] = (content["investigator_feedback"] + [
                    {"approval_id": approval["approval_id"], "kind": approval["kind"], "decision": decision,
                     "comment": approval["decision"]["comment"][:500], "by": approval["decision"]["decided_by"]}])[-500:]

        try:
            self.context.update_with_retry(approval["case_id"], author=approval["decision"]["decided_by"],
                                           reason=f"approval {approval['approval_id']} {decision}", mutate=mutate,
                                           workflow_id=approval["workflow_id"])
        except TrinetraError:
            log.warning("context update after approval failed")
        if not approval["blocking"] or not approval["task_id"]:
            return
        with self.repository.transaction():
            task = self._db().execute("SELECT * FROM trinetra_tasks WHERE task_id=?", (approval["task_id"],)).fetchone()
            if task is None or task["state"] != TaskState.WAITING_FOR_APPROVAL.value or \
                    task["approval_id"] != approval["approval_id"]:
                return
            if decision == "APPROVED":
                self._set_task(task, TaskState.COMPLETED, f"APPROVED by {approval['decision']['decided_by']}",
                               actor=approval["decision"]["decided_by"])
            else:
                self._set_task(task, TaskState.BLOCKED, f"APPROVAL_REJECTED by {approval['decision']['decided_by']}",
                               actor=approval["decision"]["decided_by"])
        self._advance(task["workflow_id"])

    def decide_approval(self, *, credential: str, approval_id: str, decision: str, comment: str,
                        expected_subject_sha256: str | None = None) -> dict:
        approval = self.approvals.get(credential=credential, approval_id=approval_id)
        initiator = None
        if approval["workflow_id"]:
            with self.repository.lock:
                row = self._db().execute("SELECT requested_by FROM trinetra_workflows WHERE workflow_id=?",
                                         (approval["workflow_id"],)).fetchone()
            initiator = row["requested_by"] if row else None
        return self.approvals.decide(credential=credential, approval_id=approval_id, decision=decision,
                                     comment=comment, expected_subject_sha256=expected_subject_sha256,
                                     workflow_initiator=initiator)

    # =========================================================== control
    def _workflow_for(self, credential, workflow_id, human=False):
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_workflows WHERE workflow_id=?",
                                     (workflow_id,)).fetchone()
        if row is None:
            self.guard.authenticate(credential)
            raise NotFound("Workflow not found")
        user = (self.guard.require_human if human else self.guard.require)(credential, row["case_id"], READ)
        return row, user

    def cancel_workflow(self, *, credential: str, workflow_id: str, reason: str = "cancelled by investigator") -> dict:
        wf, user = self._workflow_for(credential, workflow_id, human=True)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValidationFailed("A cancellation reason (1-2000 characters) is required")
        if TaskState(wf["status"]) in TERMINAL:
            raise SourceConflict(f"Workflow is already {wf['status']}")
        with self.repository.transaction():
            self._db().execute("UPDATE trinetra_workflows SET status_reason=? WHERE workflow_id=?",
                               (f"cancelled by {user.user_id}: {reason.strip()}"[:500], workflow_id))
            for t in self._tasks(workflow_id).values():
                if TaskState(t["state"]) not in TERMINAL:
                    token = self._tokens.get(t["task_id"])
                    if token:
                        token.cancel("workflow cancelled")
                    self._set_task(t, TaskState.CANCELLED, f"workflow cancelled by {user.user_id}", actor=user.user_id)
            self.audit.log_event("WORKFLOW_CANCELLED", "TRINETRAWorkflow", wf["case_id"], user.user_id,
                                 {"workflow_id": workflow_id, "reason": reason.strip()[:200]})
        self._advance(workflow_id)
        return self.get_workflow_internal(workflow_id)

    def retry_workflow(self, *, credential: str, workflow_id: str) -> dict:
        wf, user = self._workflow_for(credential, workflow_id, human=True)
        if wf["status"] not in {TaskState.FAILED.value, TaskState.BLOCKED.value}:
            raise SourceConflict("Only FAILED or BLOCKED workflows can be retried")
        params = json.loads(wf["parameters"])
        with self.repository.transaction():
            for t in self._tasks(workflow_id).values():
                state = TaskState(t["state"])
                if state not in {TaskState.FAILED, TaskState.BLOCKED}:
                    continue
                if (t["state_reason"] or "").startswith("APPROVAL_REJECTED"):
                    continue  # a person's rejection is not undone by a retry
                fields = {"attempts": 0, "result_id": None, "approval_id": None, "finished_at": None,
                          "started_at": None, "progress": 0.0}
                if t["kind"] == "AGENT":
                    spec, why = self.catalog.select(t["capability"], params.get("pinned_agents"))
                    if spec is None:
                        if t["required"]:
                            self._set_task(t, TaskState.BLOCKED, f"UNAVAILABLE: {why}", actor=user.user_id)
                        else:
                            self._set_task(t, TaskState.SKIPPED, f"UNAVAILABLE: {why}", actor=user.user_id)
                        continue
                    fields.update(agent_id=spec.agent_id, agent_version=spec.version)
                self._set_task(t, TaskState.PENDING, f"retry requested by {user.user_id}", actor=user.user_id, **fields)
            deadline = _iso(_now() + timedelta(seconds=self.settings.workflow_timeout_seconds))
            self._db().execute("UPDATE trinetra_workflows SET status='RUNNING', outcome=NULL, status_reason=NULL, "
                               "finished_at=NULL, summary=NULL, deadline_at=?, updated_at=? WHERE workflow_id=?",
                               (deadline, _iso(), workflow_id))
            self._history(workflow_id, wf["case_id"], user.user_id, "WORKFLOW_RETRIED", state="RUNNING")
            self.audit.log_event("WORKFLOW_RETRIED", "TRINETRAWorkflow", wf["case_id"], user.user_id,
                                 {"workflow_id": workflow_id})
        self._advance(workflow_id)
        return self.get_workflow_internal(workflow_id)

    def recover(self) -> int:
        """Resume workflows interrupted by a restart; running work is re-queued (agents are idempotent)."""
        with self.repository.transaction():
            rows = self._db().execute("SELECT workflow_id, case_id FROM trinetra_workflows WHERE status NOT IN "
                                      "('COMPLETED','FAILED','BLOCKED','CANCELLED','SKIPPED')").fetchall()
            for row in rows:
                interrupted = 0
                for t in self._tasks(row["workflow_id"]).values():
                    if t["state"] in {TaskState.RUNNING.value, TaskState.QUEUED.value, TaskState.RETRYING.value}:
                        interrupted += 1
                        # attempts already used stay counted, so recovery cannot loop forever
                        state = TaskState.PENDING if t["attempts"] < t["max_attempts"] else TaskState.FAILED
                        self._set_task(t, state, f"INTERRUPTED: recovered after restart "
                                                 f"(attempts used {t['attempts']})")
                self._history(row["workflow_id"], row["case_id"], ENGINE_AGENT, "WORKFLOW_RECOVERED",
                              detail={"interrupted_tasks": interrupted})
        for row in rows:
            self._advance(row["workflow_id"])
        return len(rows)

    def sweep(self):
        """Periodic maintenance: deadlines and approval expiry."""
        with self.repository.lock:
            rows = self._db().execute("SELECT workflow_id FROM trinetra_workflows WHERE status NOT IN "
                                      "('COMPLETED','FAILED','BLOCKED','CANCELLED','SKIPPED')").fetchall()
        for row in rows:
            self._advance(row["workflow_id"])

    # =========================================================== reads
    def get_workflow_internal(self, workflow_id) -> dict:
        with self.repository.lock:
            row = self._db().execute("SELECT * FROM trinetra_workflows WHERE workflow_id=?", (workflow_id,)).fetchone()
            if row is None:
                raise NotFound("Workflow not found")
            tasks = self._db().execute("SELECT state, count(*) AS n FROM trinetra_tasks WHERE workflow_id=? "
                                       "GROUP BY state", (workflow_id,)).fetchall()
        return {"workflow_id": row["workflow_id"], "case_id": row["case_id"], "name": row["name"],
                "objective": row["objective"], "parameters": json.loads(row["parameters"]),
                "priority": row["priority"], "requested_by": row["requested_by"], "status": row["status"],
                "outcome": row["outcome"], "status_reason": row["status_reason"], "progress": row["progress"],
                "created_at": row["created_at"], "updated_at": row["updated_at"], "finished_at": row["finished_at"],
                "deadline_at": row["deadline_at"], "definition_sha256": row["definition_sha256"],
                "task_states": {r["state"]: r["n"] for r in tasks},
                "summary": json.loads(row["summary"]) if row["summary"] else None,
                "history_verified": self.verify_history(workflow_id)}

    def get_workflow(self, *, credential: str, workflow_id: str) -> dict:
        self._workflow_for(credential, workflow_id)
        self._advance(workflow_id)
        return self.get_workflow_internal(workflow_id)

    def list_workflows(self, *, credential: str, case_id: str, status: str | None = None, offset: int = 0,
                       limit: int = 50) -> dict:
        self.guard.require(credential, case_id, READ)
        if status is not None and status not in {s.value for s in TaskState}:
            raise ValidationFailed("Unknown workflow status")
        query, args = "FROM trinetra_workflows WHERE case_id=?", [case_id]
        if status:
            query, args = query + " AND status=?", args + [status]
        with self.repository.lock:
            total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
            ids = [r["workflow_id"] for r in self._db().execute(
                f"SELECT workflow_id {query} ORDER BY created_at DESC LIMIT ? OFFSET ?", args + [limit, offset])]
        return {"total": total, "offset": offset, "limit": limit,
                "items": [self.get_workflow_internal(i) for i in ids]}

    def list_tasks(self, *, credential: str, workflow_id: str) -> list[dict]:
        self._workflow_for(credential, workflow_id)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_tasks WHERE workflow_id=? ORDER BY priority, created_at",
                                      (workflow_id,)).fetchall()
        return [{k: (json.loads(r[k]) if k in {"depends_on", "parameters"} else r[k]) for k in r.keys()} for r in rows]

    def get_results(self, *, credential: str, workflow_id: str) -> dict:
        wf, _ = self._workflow_for(credential, workflow_id)
        with self.repository.lock:
            tasks = self._db().execute("SELECT * FROM trinetra_tasks WHERE workflow_id=? ORDER BY priority, created_at",
                                       (workflow_id,)).fetchall()
            results = {t["step_id"]: self._result(t["result_id"]) for t in tasks if t["result_id"]}
        return {"workflow_id": workflow_id, "case_id": wf["case_id"], "status": wf["status"],
                "summary": json.loads(wf["summary"]) if wf["summary"] else None, "results": results}

    def list_events(self, *, credential: str, workflow_id: str, after_seq: int = 0, limit: int = 100) -> list[dict]:
        wf, _ = self._workflow_for(credential, workflow_id)
        return self.events.list(wf["case_id"], workflow_id=workflow_id, after_seq=after_seq, limit=limit)


def _fold(content, task, output, approvals):
    merge_agent_output(content, workflow_id=task["workflow_id"], task=dict(task), output=output, upstream_version=None)
    for a in approvals:
        content["approvals"][a["approval_id"]] = {"kind": a["kind"], "status": a["status"], "blocking": a["blocking"]}
