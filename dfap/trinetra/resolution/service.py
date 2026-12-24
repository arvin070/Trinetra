"""Case-scoped service around the Entity Resolution Agent (program Module 05).

* Runs are versioned and immutable (``trinetra_er_runs``: output, input digest, operation digest).
  Each run is also materialized into queryable tables (entities, evidence references, candidate
  decisions, lineage) for case-scoped lookups, filtering and pagination.
* Investigator decisions are append-only and replayed on every run, so they survive new evidence
  and can be reversed. MERGE / SPLIT / UNDO stay in ``trinetra_er_operations``; ACCEPT, REJECT,
  REQUEST_EVIDENCE, CORRECT_ATTRIBUTE and DISPUTE are in ``trinetra_er_review_actions``. Every
  action records the reviewer, case, entities, decision, supporting evidence, explanation, time
  and previous run version; the run that first applies it is recorded as the updated version.
* Incremental resolution reuses the previous run's pair decisions for mentions whose data and
  identifier usage did not change, re-scores only affected pairs, preserves historical versions,
  keeps entity ids stable through lineage, reopens review tasks whose evidence changed, and
  publishes ENTITY_* events for dependent agents.
* Cross-case comparison needs a host-issued, human-approved authorization bound to both case IDs;
  it returns candidates only and never merges.
"""
from __future__ import annotations

import json
import resource
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.agents.base import AgentContext
from dfap.trinetra.agents.entity_resolution_agent import EntityResolutionAgent
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import AuthorizationDenied, EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.fusion.service import default_registry
from dfap.trinetra.log import get_logger
from dfap.trinetra.resolution.core import ER_VERSION, build_units, name_similarity
from dfap.trinetra.resolution.similarity import fold

log = get_logger("resolution")
REVIEW_ACTIONS = {"ACCEPT", "REJECT", "REQUEST_EVIDENCE", "MERGE", "SPLIT", "CORRECT_ATTRIBUTE", "DISPUTE"}
CORRECTABLE_ATTRIBUTES = {"canonical_name"}
# Never stored, inferred or corrected on an entity profile (unsupported demographic / protected-trait inference).
PROTECTED_ATTRIBUTES = {"gender", "sex", "religion", "caste", "ethnicity", "race", "nationality", "sexual_orientation",
                        "political_opinion", "disability", "health", "age", "date_of_birth", "tribe"}
EVENT_CHUNK = 200


SUMMARY_FIELDS = ("entity_id", "entity_type", "identifier_type", "canonical_name", "canonical_value", "name_variants",
                  "resolution_status", "verification_status", "status", "evidence_ids", "first_seen", "last_seen",
                  "entity_version", "domains", "shared", "case_id")


def summarize_entity(e: dict) -> dict:
    """List view of an entity profile (M16): identity, status and coverage, without per-mention references."""
    out = {k: e[k] for k in SUMMARY_FIELDS if k in e}
    out["source_ref_count"] = len(e.get("source_refs") or [])
    return out


@dataclass(frozen=True)
class CrossCaseAuthorization:
    authorization_id: str
    case_ids: tuple[str, str]
    purpose: str
    authority_reference: str
    approved_by: str
    expires_at: datetime


def _now():
    return datetime.now(timezone.utc).isoformat()


def _page(offset, limit):
    if not (isinstance(offset, int) and offset >= 0 and isinstance(limit, int) and 1 <= limit <= 500):
        raise ValidationFailed("offset must be >= 0 and limit within 1..500")


class EntityResolutionService:
    def __init__(self, engine, registry=None, cross_case_lookup=None, parameters=None, *, events=None,
                 fusion=None, calibrator=None, retention_versions: int = 10):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.cross_case_lookup, self.parameters = cross_case_lookup, parameters
        self.events, self.fusion, self.calibrator = events, fusion, calibrator
        self.retention_versions = retention_versions
        apply_migrations(self.repository)
        self.agent = EntityResolutionAgent(lambda case_id: engine.case_records(case_id))
        self.registry = registry or default_registry(self.guard)
        if self.agent.descriptor.agent_id not in {d["agent_id"] for d in self.registry.descriptors()}:
            self.registry.register(self.agent)

    def _db(self):
        return self.repository.connection

    def _operations(self, case_id):
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in self._db().execute(
            "SELECT * FROM trinetra_er_operations WHERE case_id=? ORDER BY at, operation_id", (case_id,))]

    def _actions(self, case_id):
        return [{**dict(r), "payload": json.loads(r["payload"]), "entity_ids": json.loads(r["entity_ids"]),
                 "supporting_evidence": json.loads(r["supporting_evidence"])} for r in self._db().execute(
            "SELECT * FROM trinetra_er_review_actions WHERE case_id=? ORDER BY at, action_id", (case_id,))]

    def _latest_row(self, case_id):
        return self._db().execute("SELECT * FROM trinetra_er_runs WHERE case_id=? ORDER BY version DESC LIMIT 1",
                                  (case_id,)).fetchone()

    @staticmethod
    def _render(row, unchanged=False):
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {"run_id": row["run_id"], "version": row["version"], "created_at": row["created_at"],
                "created_by": row["created_by"], "output_sha256": row["output_sha256"], "unchanged": unchanged,
                **json.loads(row["output"])}

    # ----------------------------------------------------------- fusion inputs
    def _fusion_inputs(self, case_id):
        """Investigator decisions recorded in fusion review: confirmed identifier variants and contested identifiers."""
        if self.fusion is None:
            return [], [], None
        with self.repository.lock:
            row = self._db().execute("SELECT output, output_sha256, version FROM trinetra_fusion_runs WHERE case_id=? "
                                     "ORDER BY version DESC LIMIT 1", (case_id,)).fetchone()
        if row is None:
            return [], [], None
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        run = json.loads(row["output"])
        must, conflicts = [], []
        for c in run["correlations"]:
            if c["type"] == "POSSIBLE_SAME_IDENTIFIER" and c["status"] == "CONFIRMED_BY_REVIEW":
                must.append({"units": [f"ID:{c['source']}", f"ID:{c['target']}"],
                             "source": f"FUSION:{c['review']['review_id']}"})
            elif c["type"] == "IDENTIFIER_ATTRIBUTION_CONFLICT" and c["status"] == "CONTRADICTED":
                conflicts.append({"kind": "FUSION_ATTRIBUTION_CONFLICT", "units": [f"ID:{c['source']}"],
                                  "detail": "fusion found this identifier attributed to dissimilar names",
                                  "source": f"fusion_run:{row['version']}"})
        return must, conflicts, {"fusion_run_version": row["version"], "record_digest": run["input"]["record_digest"]}

    # ----------------------------------------------------------- resolution
    def resolve(self, *, credential: str, case_id: str, mode: str = "auto") -> dict:
        return self.resolve_for(self.guard.require(credential, case_id, READ), case_id, mode=mode)

    def resolve_for(self, user, case_id: str, *, mode: str = "auto", workflow_id: str | None = None,
                    should_stop=None, progress=None) -> dict:
        """Resolve for a principal the caller has already authorized for ``case_id``.

        mode: ``full`` re-scores every candidate pair; ``incremental`` / ``auto`` reuse the previous
        run's decisions for unchanged mentions (falling back to full when parameters or version changed).
        """
        if mode not in {"auto", "full", "incremental"}:
            raise ValidationFailed("mode must be auto, full or incremental")
        started, t0 = _now(), time.perf_counter()
        external_must, external_conflicts, fusion_info = self._fusion_inputs(case_id)
        with self.repository.lock:
            operations, actions = self._operations(case_id), self._actions(case_id)
            latest = self._latest_row(case_id)
            previous = json.loads(latest["output"]) if latest and mode != "full" else None
            context = AgentContext(user.user_id, case_id, is_human=bool(getattr(user, "is_human", False)))
            payload = {"operations": operations, "parameters": self.parameters, "previous": previous,
                       "run_version": (latest["version"] + 1) if latest else 1, "review_actions": actions,
                       "external_must": external_must, "external_conflicts": external_conflicts,
                       "calibrator": self.calibrator, "should_stop": should_stop, "progress": progress}
            result = self.registry.invoke(self.agent.descriptor.agent_id, context, payload)
            output = result.output
            output["agent"] = {"agent_id": result.agent_id, "agent_version": result.agent_version,
                               "request_id": result.request_id, "claims": len(result.claims)}
            if fusion_info:
                output["fusion_input"] = fusion_info
                if fusion_info["record_digest"] != output["input"]["record_digest"]:
                    output["limitations"].append("The latest fusion run used a different evidence version; its "
                                                 "review decisions were applied by identifier.")
            mode_used = "INCREMENTAL" if output["summary"]["incremental"] else "FULL"
            with self.repository.transaction():
                latest = self._latest_row(case_id)
                if (latest and latest["input_digest"] == output["input"]["record_digest"]
                        and latest["operations_digest"] == output["input"]["operations_digest"]
                        and latest["er_version"] == ER_VERSION
                        and json.loads(latest["output"]).get("fusion_input") == output.get("fusion_input")):
                    self._execution(case_id, None, mode_used, "UNCHANGED", started, t0, user, workflow_id, output)
                    return self._render(latest, unchanged=True)
                version = latest["version"] + 1 if latest else 1
                output["run_version"] = version
                body = canonical_json(output)
                run_id = f"ERS-{uuid.uuid4().hex[:16].upper()}"
                self._db().execute("INSERT INTO trinetra_er_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                                   (run_id, case_id, version, _now(), user.user_id, ER_VERSION,
                                    output["input"]["record_digest"], output["input"]["operations_digest"], body,
                                    sha256_text(body)))
                self._materialize(case_id, version, output)
                changes = self._lineage(case_id, version, output, json.loads(latest["output"]) if latest else None)
                task_changes = self._sync_review_tasks(case_id, version, output, operations, actions)
                for item in operations + actions:
                    self._db().execute("INSERT OR IGNORE INTO trinetra_er_action_applications VALUES (?,?,?)",
                                       (case_id, item.get("operation_id") or item.get("action_id"), version))
                self._execution(case_id, version, mode_used, "COMPLETED", started, t0, user, workflow_id, output)
                self.audit.log_event("ENTITY_RESOLUTION_RUN_CREATED", "TRINETRAEntityResolution", case_id,
                                     user.user_id, {"run_id": run_id, "version": version, "mode": mode_used,
                                                    "output_sha256": sha256_text(body)})
                rendered = self._render(self._latest_row(case_id))
        self._publish(case_id, version, changes, task_changes, output, workflow_id, mode_used)
        return rendered

    def _execution(self, case_id, version, mode, status, started, t0, user, workflow_id, output):
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024  # process peak (Linux reports KiB)
        s = output["summary"]
        self._db().execute("INSERT INTO trinetra_er_executions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (f"ERX-{uuid.uuid4().hex[:16].upper()}", case_id, version, mode, status, started, _now(),
                            user.user_id, workflow_id, output["input"].get("records", 0),
                            output["input"]["party_mentions"],
                            s.get("rescored_pairs", 0), s.get("reused_pairs", 0),
                            round(time.perf_counter() - t0, 4), peak,
                            canonical_json({"candidate_generation": {k: v for k, v in
                                                                     output["candidate_generation"].items()
                                                                     if k != "exclusions"},
                                            "outcomes": s.get("outcomes")})))

    def _materialize(self, case_id, version, output):
        db = self._db()
        for e in output["entities"]:
            display = e.get("canonical_name") or e.get("canonical_value") or ""
            members = e.get("mention_ids") or e.get("units") or []
            db.execute("INSERT INTO trinetra_er_entities VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (case_id, version, e["entity_id"], e["entity_type"], display, fold(display),
                        e["resolution_status"], e["verification_status"], e["entity_version"], len(members),
                        e.get("first_seen"), e.get("last_seen"), e.get("created_in_run"), e.get("modified_in_run"),
                        canonical_json(e)))
            refs = e.get("mentions") or e.get("source_refs") or []
            db.executemany("INSERT INTO trinetra_er_entity_evidence VALUES (?,?,?,?,?,?,?,?,?,?)",
                           [(case_id, version, e["entity_id"], r["evidence_id"], r["record_id"], r["row_sha256"],
                             r.get("field"), r.get("role"), r.get("mention_id") or r.get("field") or "",
                             r.get("occurred_at") or r.get("observed_at")) for r in refs])
        assignment = output["assignments"]
        db.executemany("INSERT INTO trinetra_er_candidates VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       [(case_id, version, f"{d['pair'][0]}|{d['pair'][1]}", d["pair"][0], d["pair"][1],
                         assignment[d["pair"][0]], assignment[d["pair"][1]], d["outcome"], d["rule"],
                         d["match_weight"], d["model_posterior"], d.get("calibrated_probability"),
                         d["feature_digest"], canonical_json(d)) for d in output["pair_decisions"]])
        cutoff = version - self.retention_versions
        if cutoff > 0:  # retention: materialized rows of old versions only; run JSON and history stay
            for table in ("trinetra_er_entities", "trinetra_er_entity_evidence", "trinetra_er_candidates"):
                db.execute(f"DELETE FROM {table} WHERE case_id=? AND run_version<=?", (case_id, cutoff))

    def _lineage(self, case_id, version, output, previous):
        prev_ids = {e["entity_id"] for e in (previous or {}).get("entities", [])}
        new_ids = {e["entity_id"] for e in output["entities"]}
        changes = {"ENTITY_CREATED": [], "ENTITY_UPDATED": [], "ENTITY_MERGED": [], "ENTITY_SPLIT": []}
        for e in output["entities"]:
            lineage = e["lineage"]
            if previous is None or lineage["change"] != "UNCHANGED":
                self._db().execute("INSERT INTO trinetra_er_lineage VALUES (?,?,?,?,?,?,?)",
                                   (case_id, e["entity_id"], version, e["entity_version"], lineage["change"],
                                    canonical_json(lineage["predecessors"]), e["content_digest"]))
            if previous is None:
                continue
            if lineage["change"] == "MERGED":
                changes["ENTITY_MERGED"].append(e["entity_id"])
            elif lineage["change"] == "UPDATED":
                changes["ENTITY_UPDATED"].append(e["entity_id"])
            elif lineage["change"] in {"CREATED", "SPLIT_OR_RENAMED"}:
                changes["ENTITY_CREATED"].append(e["entity_id"])
        if previous is not None:
            successors = {}
            for unit, eid in previous.get("assignments", {}).items():
                if unit in output["assignments"]:
                    successors.setdefault(eid, set()).add(output["assignments"][unit])
            changes["ENTITY_SPLIT"] = sorted(eid for eid, nxt in successors.items() if len(nxt) > 1)
            for eid in sorted(prev_ids - new_ids):
                self._db().execute("INSERT OR IGNORE INTO trinetra_er_lineage VALUES (?,?,?,?,?,?,?)",
                                   (case_id, eid, version, 0, "RETIRED",
                                    canonical_json(sorted(successors.get(eid, set()))), "-"))
        return changes

    def _sync_review_tasks(self, case_id, version, output, operations, actions):
        db = self._db()
        existing = {r["review_id"]: dict(r) for r in db.execute(
            "SELECT * FROM trinetra_er_review_tasks WHERE case_id=?", (case_id,))}
        addressed = {}
        for a in actions:
            if a.get("review_id"):
                addressed[a["review_id"]] = a["action_id"]
        for op in operations:
            if op["kind"] in {"MERGE", "SPLIT"} and op["payload"].get("review_id"):
                addressed[op["payload"]["review_id"]] = op["operation_id"]
        current = {item["review_id"]: item for item in output["review_queue"]}
        opened, reopened = [], []
        for rid, item in current.items():
            digest = item.get("feature_digest")
            prior = existing.get(rid)
            action = addressed.get(rid)
            if action is None:
                status, stored = ("REOPENED", prior["feature_digest"]) if prior and prior["status"] == "REOPENED" \
                    else ("OPEN", digest)
                if not prior:
                    opened.append(rid)
            elif prior is None or prior["status"] in {"OPEN", "OBSOLETE"} or prior["resolved_by"] != action:
                status, stored = "RESOLVED", digest   # first run that sees this decision
            elif prior["feature_digest"] != digest:
                status, stored = "REOPENED", prior["feature_digest"]  # evidence changed after the decision
                if prior["status"] != "REOPENED":
                    reopened.append(rid)
            else:
                status, stored = prior["status"], prior["feature_digest"]
            db.execute("INSERT INTO trinetra_er_review_tasks VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(case_id, "
                       "review_id) DO UPDATE SET status=excluded.status, updated_in_run=excluded.updated_in_run, "
                       "entity_ids=excluded.entity_ids, detail=excluded.detail, resolved_by=excluded.resolved_by, "
                       "feature_digest=excluded.feature_digest",
                       (case_id, rid, item["kind"], canonical_json(item["entity_ids"]), status,
                        prior["opened_in_run"] if prior else version, version, stored, action,
                        canonical_json({k: item[k] for k in ("explanation", "supporting_pairs", "model_posterior")
                                        if k in item})))
        for rid, prior in existing.items():
            if rid not in current and prior["status"] in {"OPEN", "REOPENED"}:
                db.execute("UPDATE trinetra_er_review_tasks SET status=?, updated_in_run=? WHERE case_id=? AND "
                           "review_id=?", ("OBSOLETE", version, case_id, rid))
        return {"opened": opened, "reopened": reopened}

    def _publish(self, case_id, version, changes, task_changes, output, workflow_id, mode):
        if self.events is None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType

        def emit(kind, ids, **extra):
            for i in range(0, len(ids), EVENT_CHUNK):
                chunk = ids[i:i + EVENT_CHUNK]
                try:
                    self.events.publish(Event(
                        event_type=kind, case_id=case_id, workflow_id=workflow_id,
                        source_agent="A03-ENTITY-RESOLUTION", correlation_id=workflow_id or f"er:{case_id}:{version}",
                        payload={"er_run_version": version, "entity_ids": chunk, "count": len(ids),
                                 "chunk": i // EVENT_CHUNK, **extra},
                        dedup_key=f"er:{version}:{kind.value}:{i // EVENT_CHUNK}"))
                except Exception:
                    log.warning("entity event rejected", extra={"event_type": kind.value})

        for name, kind in (("ENTITY_CREATED", EventType.ENTITY_CREATED), ("ENTITY_UPDATED", EventType.ENTITY_UPDATED),
                           ("ENTITY_MERGED", EventType.ENTITY_MERGED), ("ENTITY_SPLIT", EventType.ENTITY_SPLIT)):
            if changes.get(name):
                emit(kind, changes[name])
        proposed = [i for i in output["review_queue"] if i["kind"] == "POSSIBLE_MATCH"]
        if proposed:
            emit(EventType.ENTITY_MATCH_PROPOSED, sorted({e for i in proposed for e in i["entity_ids"]}),
                 review_ids=[i["review_id"] for i in proposed][:EVENT_CHUNK])
        if output["conflicts"]:
            emit(EventType.ENTITY_CONFLICT_DETECTED, sorted({e for c in output["conflicts"] for e in c["entity_ids"]}),
                 conflict_ids=[c["conflict_id"] for c in output["conflicts"]][:EVENT_CHUNK])
        needs = task_changes["opened"] + task_changes["reopened"]
        if needs:
            emit(EventType.ENTITY_REVIEW_REQUIRED,
                 sorted({e for i in output["review_queue"] if i["review_id"] in needs for e in i["entity_ids"]}),
                 review_ids=needs[:EVENT_CHUNK])
        if workflow_id is None:  # inside a workflow the orchestrator announces completion itself
            emit(EventType.ENTITY_RESOLUTION_COMPLETED, [], mode=mode)

    # ----------------------------------------------------------- reads
    def _latest(self, credential, case_id):
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            row = self._latest_row(case_id)
        if row is None:
            raise NotFound("No entity resolution run exists for this case")
        return self._render(row)

    def _version(self, case_id, version=None):
        row = self._db().execute("SELECT max(version) AS v FROM trinetra_er_runs WHERE case_id=?", (case_id,)).fetchone()
        if row["v"] is None:
            raise NotFound("No entity resolution run exists for this case")
        if version is not None:
            if not self._db().execute("SELECT 1 FROM trinetra_er_entities WHERE case_id=? AND run_version=? LIMIT 1",
                                      (case_id, version)).fetchone():
                raise NotFound("Run version not available (unknown or pruned by retention)")
            return version
        return row["v"]

    def list_entities(self, *, credential: str, case_id: str, entity_type: str | None = None,
                      status: str | None = None, verification: str | None = None, q: str | None = None,
                      offset: int = 0, limit: int = 500, version: int | None = None, with_total: bool = False,
                      fields: str | None = None):
        """``fields="summary"`` (M16) returns list fields only - no per-mention source references - which is what
        list views need; the default returns full profiles as before."""
        if fields not in (None, "", "full", "summary"):
            raise ValidationFailed("fields must be full or summary")
        self.guard.require(credential, case_id, READ)
        _page(offset, limit)
        with self.repository.lock:
            v = self._version(case_id, version)
            query, args = "FROM trinetra_er_entities WHERE case_id=? AND run_version=?", [case_id, v]
            for column, value in (("entity_type", entity_type), ("resolution_status", status),
                                  ("verification_status", verification)):
                if value:
                    query, args = query + f" AND {column}=?", args + [value]
            if q:
                if len(q) > 100:
                    raise ValidationFailed("search text is too long")
                query, args = query + " AND display_key LIKE ? ESCAPE '\\'", args + [
                    "%" + fold(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"]
            total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
            rows = self._db().execute(f"SELECT profile {query} ORDER BY entity_id LIMIT ? OFFSET ?",
                                      args + [limit, offset]).fetchall()
        items = [json.loads(r["profile"]) for r in rows]
        if fields == "summary":
            items = [summarize_entity(e) for e in items]
        return (items, total) if with_total else items

    def get_entity(self, *, credential: str, case_id: str, entity_id: str, version: int | None = None) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            v = self._version(case_id, version)
            row = self._db().execute("SELECT profile FROM trinetra_er_entities WHERE case_id=? AND run_version=? AND "
                                     "entity_id=?", (case_id, v, entity_id)).fetchone()
            if row is None:
                raise NotFound("Entity not found")
            tasks = [dict(r) for r in self._db().execute(
                "SELECT review_id, kind, status, entity_ids FROM trinetra_er_review_tasks WHERE case_id=? AND "
                "entity_ids LIKE ?", (case_id, f'%"{entity_id}"%'))]
            run = json.loads(self._db().execute("SELECT output FROM trinetra_er_runs WHERE case_id=? AND version=?",
                                                (case_id, v)).fetchone()["output"])
        entity = json.loads(row["profile"])
        related = [r for r in run["review_queue"] if entity_id in r.get("entity_ids", [])]
        conflicts = [c for c in run["conflicts"] if entity_id in c["entity_ids"]]
        return {**entity, "review_items": related, "review_tasks": tasks, "conflicts": conflicts, "run_version": v}

    def entity_evidence(self, *, credential: str, case_id: str, entity_id: str, offset: int = 0,
                        limit: int = 100) -> dict:
        self.guard.require(credential, case_id, READ)
        _page(offset, limit)
        with self.repository.lock:
            v = self._version(case_id)
            total = self._db().execute("SELECT count(*) FROM trinetra_er_entity_evidence WHERE case_id=? AND "
                                       "run_version=? AND entity_id=?", (case_id, v, entity_id)).fetchone()[0]
            if not total and not self._db().execute("SELECT 1 FROM trinetra_er_entities WHERE case_id=? AND "
                                                    "run_version=? AND entity_id=?", (case_id, v, entity_id)).fetchone():
                raise NotFound("Entity not found")
            rows = self._db().execute("SELECT evidence_id, record_id, row_sha256, field, role, member, observed_at "
                                      "FROM trinetra_er_entity_evidence WHERE case_id=? AND run_version=? AND "
                                      "entity_id=? ORDER BY observed_at, record_id LIMIT ? OFFSET ?",
                                      (case_id, v, entity_id, limit, offset)).fetchall()
        return {"entity_id": entity_id, "run_version": v, "total": total, "offset": offset, "limit": limit,
                "evidence_refs": [{"case_id": case_id, **dict(r)} for r in rows],
                "note": "References to preserved source records; original content is read through the evidence API."}

    def entity_history(self, *, credential: str, case_id: str, entity_id: str) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            lineage = [{**dict(r), "predecessors": json.loads(r["predecessors"])} for r in self._db().execute(
                "SELECT run_version, entity_version, change, predecessors, content_digest FROM trinetra_er_lineage "
                "WHERE case_id=? AND entity_id=? ORDER BY run_version", (case_id, entity_id))]
            if not lineage:
                raise NotFound("Entity not found")
            successors = [dict(r) for r in self._db().execute(
                "SELECT entity_id, run_version, change FROM trinetra_er_lineage WHERE case_id=? AND predecessors LIKE ?",
                (case_id, f'%"{entity_id}"%'))]
            applications = {r["action_id"]: r["applied_in_run_version"] for r in self._db().execute(
                "SELECT action_id, applied_in_run_version FROM trinetra_er_action_applications WHERE case_id=?",
                (case_id,))}
            ops = [o for o in self._operations(case_id) if entity_id in json.dumps(o["payload"])]
            actions = [a for a in self._actions(case_id) if entity_id in a["entity_ids"]]
        decisions = [{"id": o["operation_id"], "kind": o["kind"], "reviewer": o["reviewer"], "at": o["at"],
                      "reason": o["reason"], "previous_run_version": o["based_on_run_version"],
                      "applied_in_run_version": applications.get(o["operation_id"])} for o in ops] + \
                    [{"id": a["action_id"], "kind": a["kind"], "reviewer": a["reviewer"], "at": a["at"],
                      "reason": a["reason"], "previous_run_version": a["previous_run_version"],
                      "applied_in_run_version": applications.get(a["action_id"]),
                      "supporting_evidence": a["supporting_evidence"]} for a in actions]
        return {"entity_id": entity_id, "versions": lineage,
                "successors": [s for s in successors if s["entity_id"] != entity_id],
                "decisions": sorted(decisions, key=lambda d: (d["at"], d["id"]))}

    def status(self, *, credential: str, case_id: str) -> dict:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            row = self._latest_row(case_id)
            executions = [{**dict(r), "detail": json.loads(r["detail"])} for r in self._db().execute(
                "SELECT * FROM trinetra_er_executions WHERE case_id=? ORDER BY started_at DESC LIMIT 10", (case_id,))]
            tasks = {r["status"]: r["n"] for r in self._db().execute(
                "SELECT status, count(*) AS n FROM trinetra_er_review_tasks WHERE case_id=? GROUP BY status", (case_id,))}
            current_digest = self.engine.case_record_digest(case_id)
        if row is None:
            return {"case_id": case_id, "latest_version": None, "executions": executions, "review_tasks": tasks}
        out = json.loads(row["output"])
        return {"case_id": case_id, "latest_version": row["version"], "er_version": row["er_version"],
                "created_at": row["created_at"], "created_by": row["created_by"], "summary": out["summary"],
                "up_to_date": current_digest == row["input_digest"], "review_tasks": tasks,
                "calibration": out.get("calibration"), "fusion_input": out.get("fusion_input"),
                "candidate_generation": {k: v for k, v in out["candidate_generation"].items() if k != "exclusions"},
                "executions": executions}

    def candidates(self, *, credential: str, case_id: str, outcome: str | None = None, entity_id: str | None = None,
                   offset: int = 0, limit: int = 100) -> dict:
        self.guard.require(credential, case_id, READ)
        _page(offset, limit)
        from dfap.trinetra.resolution.core import OUTCOMES
        if outcome is not None and outcome not in OUTCOMES:
            raise ValidationFailed(f"outcome must be one of {list(OUTCOMES)}")
        with self.repository.lock:
            v = self._version(case_id)
            query, args = "FROM trinetra_er_candidates WHERE case_id=? AND run_version=?", [case_id, v]
            if outcome:
                query, args = query + " AND outcome=?", args + [outcome]
            if entity_id:
                query, args = query + " AND (entity_a=? OR entity_b=?)", args + [entity_id, entity_id]
            total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
            rows = self._db().execute(f"SELECT decision, entity_a, entity_b {query} ORDER BY model_posterior DESC, "
                                      "pair_key LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
        items = []
        for r in rows:
            d = json.loads(r["decision"])
            items.append({**d, "entity_ids": [r["entity_a"], r["entity_b"]],
                          "comparison": {"names": [f.get("level") for f in d["features"] if f["feature"] == "name"],
                                         "features": {f["feature"]: f.get("state") or f.get("level")
                                                      for f in d["features"]},
                                         "similarity_scores": next((f["scores"] for f in d["features"]
                                                                    if f["feature"] == "name"), {})}})
        return {"run_version": v, "total": total, "offset": offset, "limit": limit, "items": items}

    def conflicts(self, *, credential: str, case_id: str, kind: str | None = None, offset: int = 0,
                  limit: int = 100) -> dict:
        run = self._latest(credential, case_id)
        _page(offset, limit)
        items = [c for c in run["conflicts"] if kind is None or c["kind"] == kind]
        return {"run_version": run["version"], "total": len(items), "offset": offset, "limit": limit,
                "items": items[offset:offset + limit]}

    def review_tasks(self, *, credential: str, case_id: str, status: str | None = None, offset: int = 0,
                     limit: int = 100) -> dict:
        self.guard.require(credential, case_id, READ)
        _page(offset, limit)
        with self.repository.lock:
            query, args = "FROM trinetra_er_review_tasks WHERE case_id=?", [case_id]
            if status:
                query, args = query + " AND status=?", args + [status]
            total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
            rows = self._db().execute(f"SELECT * {query} ORDER BY review_id LIMIT ? OFFSET ?",
                                      args + [limit, offset]).fetchall()
        return {"total": total, "offset": offset, "limit": limit,
                "items": [{**dict(r), "entity_ids": json.loads(r["entity_ids"]), "detail": json.loads(r["detail"])}
                          for r in rows]}

    def review_queue(self, *, credential: str, case_id: str) -> list[dict]:
        return self._latest(credential, case_id)["review_queue"]

    # ---------------------------------------------------------- operations
    def _record_operation(self, user, case_id, kind, payload, reason, run_version, target=None):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValidationFailed("A written reason (1-2000 characters) is required")
        op = {"operation_id": f"ERO-{uuid.uuid4().hex[:16].upper()}", "case_id": case_id, "kind": kind,
              "payload": canonical_json(payload), "target_operation_id": target, "reason": reason.strip(),
              "reviewer": user.user_id, "at": _now(), "based_on_run_version": run_version}
        with self.repository.transaction():
            self._db().execute("INSERT INTO trinetra_er_operations VALUES (?,?,?,?,?,?,?,?,?)", tuple(op.values()))
            self.audit.log_event(f"ENTITY_{kind}", "TRINETRAEntityOperation", case_id, user.user_id,
                                 {"operation_id": op["operation_id"], "target_operation_id": target,
                                  "payload_sha256": sha256_text(op["payload"])})
        return {**op, "payload": payload, "applies_on_next_run": True, "previous_run_version": run_version}

    def merge(self, *, credential: str, case_id: str, entity_ids: list[str], reason: str,
              review_id: str | None = None) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        run = self._latest(credential, case_id)
        if not isinstance(entity_ids, list) or len(set(entity_ids)) < 2 or len(entity_ids) > 50:
            raise ValidationFailed("Provide 2-50 distinct entity IDs to merge")
        index = {e["entity_id"]: e for e in run["entities"]}
        missing = [e for e in entity_ids if e not in index]
        if missing:
            raise NotFound("Entity not found in the latest resolution run")
        kinds = {index[e]["entity_type"] for e in entity_ids}
        if len(kinds) != 1:
            raise ValidationFailed("Only entities of the same type can be merged")
        units = sorted({u for e in entity_ids for u in (index[e].get("mention_ids") or index[e].get("units"))})
        payload = {"entity_ids": sorted(set(entity_ids)), "units": units}
        if review_id:
            payload["review_id"] = review_id
        return self._record_operation(user, case_id, "MERGE", payload, reason, run["version"])

    def split(self, *, credential: str, case_id: str, entity_id: str, mention_ids: list[str], reason: str,
              review_id: str | None = None) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        run = self._latest(credential, case_id)
        entity = next((e for e in run["entities"] if e["entity_id"] == entity_id), None)
        if entity is None:
            raise NotFound("Entity not found in the latest resolution run")
        members = entity.get("mention_ids") or entity.get("units")
        if not isinstance(mention_ids, list) or not mention_ids or not set(mention_ids) <= set(members):
            raise ValidationFailed("mention_ids must be a non-empty subset of the entity's members")
        remaining = sorted(set(members) - set(mention_ids))
        if not remaining:
            raise ValidationFailed("A split must leave at least one member in the original entity")
        payload = {"entity_id": entity_id, "moved": sorted(set(mention_ids)), "remaining": remaining}
        if review_id:
            payload["review_id"] = review_id
        return self._record_operation(user, case_id, "SPLIT", payload, reason, run["version"])

    def undo(self, *, credential: str, case_id: str, operation_id: str, reason: str) -> dict:
        user = self.guard.require_human(credential, case_id, READ)
        run = self._latest(credential, case_id)
        with self.repository.lock:
            target = self._db().execute("SELECT * FROM trinetra_er_operations WHERE operation_id=? AND case_id=?",
                                        (operation_id, case_id)).fetchone()
            already = self._db().execute("SELECT 1 FROM trinetra_er_operations WHERE target_operation_id=? "
                                         "AND kind='UNDO'", (operation_id,)).fetchone()
        if target is None:
            raise NotFound("Operation not found")
        if target["kind"] == "UNDO" or already:
            raise ValidationFailed("This operation cannot be undone (already undone or is an undo)")
        return self._record_operation(user, case_id, "UNDO", {}, reason, run["version"], target=operation_id)

    def review(self, *, credential: str, case_id: str, action: str, reason: str, entity_ids: list | None = None,
               review_id: str | None = None, mention_ids: list | None = None, attribute: str | None = None,
               value: str | None = None, supporting_evidence: list | None = None, gap: dict | None = None) -> dict:
        """One structured investigator decision; MERGE and SPLIT delegate to the existing operations."""
        if action not in REVIEW_ACTIONS:
            raise ValidationFailed(f"action must be one of {sorted(REVIEW_ACTIONS)}")
        user = self.guard.require_human(credential, case_id, READ)
        run = self._latest(credential, case_id)
        index = {e["entity_id"]: e for e in run["entities"]}
        if review_id is not None:
            item = next((r for r in run["review_queue"] if r["review_id"] == review_id), None)
            if item is None:
                raise NotFound("Review item not found in the latest run")
            entity_ids = entity_ids or item["entity_ids"]
        entity_ids = list(dict.fromkeys(entity_ids or []))
        if any(e not in index for e in entity_ids):
            raise NotFound("Entity not found in the latest resolution run")
        if action == "MERGE":
            return self.merge(credential=credential, case_id=case_id, entity_ids=entity_ids, reason=reason,
                              review_id=review_id)
        if action == "SPLIT":
            if len(entity_ids) != 1:
                raise ValidationFailed("SPLIT takes exactly one entity id")
            return self.split(credential=credential, case_id=case_id, entity_id=entity_ids[0],
                              mention_ids=mention_ids or [], reason=reason, review_id=review_id)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValidationFailed("A written explanation (1-2000 characters) is required")
        members = {e: (index[e].get("mention_ids") or index[e].get("units")) for e in entity_ids}
        refs = self._validate_support(case_id, supporting_evidence or [], entity_ids, index)
        if action in {"ACCEPT", "REJECT"}:
            if len(entity_ids) != 2:
                raise ValidationFailed(f"{action} needs exactly two entities (or a review_id)")
            kinds = {index[e]["entity_type"] for e in entity_ids}
            if len(kinds) != 1:
                raise ValidationFailed("Only entities of the same type can be associated")
            payload = ({"units": sorted(members[entity_ids[0]] + members[entity_ids[1]])} if action == "ACCEPT"
                       else {"units_a": sorted(members[entity_ids[0]]), "units_b": sorted(members[entity_ids[1]])})
        elif action == "REQUEST_EVIDENCE":
            if not entity_ids:
                raise ValidationFailed("REQUEST_EVIDENCE needs at least one entity")
            payload = {"entity_ids": entity_ids, "gap": self._validate_gap(gap) if gap is not None else None}
        elif action == "CORRECT_ATTRIBUTE":
            if attribute in PROTECTED_ATTRIBUTES:
                raise ValidationFailed(f"'{attribute}' is a protected attribute; TRINETRA does not record or infer it")
            if attribute not in CORRECTABLE_ATTRIBUTES:
                raise ValidationFailed(f"attribute must be one of {sorted(CORRECTABLE_ATTRIBUTES)}")
            if len(entity_ids) != 1 or index[entity_ids[0]]["entity_type"] not in {"PERSON", "ORGANIZATION"}:
                raise ValidationFailed("CORRECT_ATTRIBUTE applies to exactly one person or organization entity")
            if not isinstance(value, str) or not value.strip() or len(value) > 200:
                raise ValidationFailed("value must be 1-200 characters")
            if not refs:
                raise ValidationFailed("A correction must cite at least one supporting evidence reference")
            payload = {"attribute": attribute, "value": value.strip(), "anchor_unit": members[entity_ids[0]][0],
                       "previous_value": index[entity_ids[0]].get("canonical_name")}
        else:  # DISPUTE
            if len(entity_ids) != 1:
                raise ValidationFailed("DISPUTE marks one entity (optionally a subset of its mentions)")
            units = mention_ids or members[entity_ids[0]]
            if not set(units) <= set(members[entity_ids[0]]):
                raise ValidationFailed("mention_ids must belong to the disputed entity")
            payload = {"units": sorted(units)}
        action_row = {"action_id": f"ERA-{uuid.uuid4().hex[:16].upper()}", "case_id": case_id, "kind": action,
                      "entity_ids": canonical_json(entity_ids), "payload": canonical_json(payload),
                      "supporting_evidence": canonical_json(refs), "reason": reason.strip(),
                      "reviewer": user.user_id, "at": _now(), "previous_run_version": run["version"],
                      "review_id": review_id}
        with self.repository.transaction():
            self._db().execute("INSERT INTO trinetra_er_review_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               tuple(action_row.values()))
            self.audit.log_event(f"ENTITY_REVIEW_{action}", "TRINETRAEntityReview", case_id, user.user_id,
                                 {"action_id": action_row["action_id"], "entity_ids": entity_ids,
                                  "review_id": review_id, "payload_sha256": sha256_text(action_row["payload"])})
        return {**action_row, "entity_ids": entity_ids, "payload": payload, "supporting_evidence": refs,
                "applies_on_next_run": True}

    def _validate_support(self, case_id, refs, entity_ids, index):
        if not isinstance(refs, list) or len(refs) > 50:
            raise ValidationFailed("supporting_evidence must be a list of at most 50 references")
        allowed = set()
        for e in entity_ids:
            for r in index[e].get("mentions") or index[e].get("source_refs") or []:
                allowed.add((r["evidence_id"], r["record_id"]))
        out = []
        for r in refs:
            if not isinstance(r, dict) or r.get("case_id", case_id) != case_id:
                raise ValidationFailed("Supporting evidence must belong to this case")
            key = (r.get("evidence_id"), r.get("record_id"))
            if key not in allowed:
                raise ValidationFailed("Supporting evidence must be a record of the reviewed entities")
            out.append({"case_id": case_id, "evidence_id": key[0], "record_id": key[1]})
        return out

    @staticmethod
    def _validate_gap(gap):
        if not isinstance(gap, dict) or set(gap) - {"target_type", "target_value", "dataset_type", "provider_id",
                                                    "start_time", "end_time", "justification"}:
            raise ValidationFailed("gap may contain target_type, target_value, dataset_type, provider_id, "
                                   "start_time, end_time and justification (the LDRA gap format)")
        if any(not isinstance(v, str) or len(v) > 500 for v in gap.values()):
            raise ValidationFailed("gap values must be short strings")
        return gap

    # ---------------------------------------------------------- cross-case
    def compare_across_cases(self, *, credential: str, case_ids: list[str], authorization_id: str) -> dict:
        """Candidate matches between two cases; requires explicit human-approved authorization."""
        if not isinstance(case_ids, (list, tuple)) or len(set(case_ids)) != 2:
            raise ValidationFailed("Exactly two distinct case IDs are required")
        users = [self.guard.require(credential, case, READ) for case in case_ids]
        grant = self.cross_case_lookup(authorization_id) if self.cross_case_lookup and authorization_id else None
        if (not isinstance(grant, CrossCaseAuthorization) or set(grant.case_ids) != set(case_ids)
                or grant.authorization_id != authorization_id or not grant.purpose.strip()
                or not grant.authority_reference.strip() or grant.expires_at.tzinfo is None
                or grant.expires_at <= datetime.now(timezone.utc)):
            for case in case_ids:
                self.audit.log_security_violation("CROSS_CASE_LINKAGE_DENIED", users[0].user_id,
                                                  {"case_id": case, "target_id": case})
            raise AuthorizationDenied("Cross-case linkage requires explicit authorization")
        for case in case_ids:
            try:
                approver = self.guard.policy.require(grant.approved_by, "AUTHORIZE_REQUEST", case_id=case)
            except PermissionError:
                raise AuthorizationDenied("Cross-case linkage requires explicit authorization") from None
            if not approver.is_human or not approver.designated_approver or grant.approved_by == users[0].user_id:
                raise AuthorizationDenied("Cross-case linkage needs an independent human approver")
        a, b = sorted(case_ids)
        ids_a, parties_a = build_units(a, self.engine.case_records(a))
        ids_b, parties_b = build_units(b, self.engine.case_records(b))
        shared_identifiers = sorted(set(ids_a) & set(ids_b))
        name_candidates = []
        for pa in sorted(parties_a.values(), key=lambda m: m["unit"]):
            for pb in sorted(parties_b.values(), key=lambda m: m["unit"]):
                if pa["entity_type"] != pb["entity_type"]:
                    continue
                sim, level = name_similarity(pa["name"], pb["name"], pa["entity_type"] == "ORGANIZATION")
                shared = sorted(set(pa["identifiers"]) & set(pb["identifiers"]))
                if level in {"EXACT", "HIGH"} or shared:
                    name_candidates.append({"mentions": [pa["unit"], pb["unit"]], "names": [pa["name"], pb["name"]],
                                            "name_level": level, "similarity": sim, "shared_identifiers": shared,
                                            "refs": [pa["ref"], pb["ref"]]})
        result = {"case_ids": [a, b], "authorization_id": authorization_id, "purpose": grant.purpose,
                  "shared_identifiers": shared_identifiers, "candidate_mention_pairs": name_candidates[:500],
                  "status": "CANDIDATES_ONLY_NOT_MERGED",
                  "limitations": ["Cross-case candidates are never merged; each case keeps its own entities."]}
        for case in (a, b):
            self.audit.log_event("CROSS_CASE_COMPARISON", "TRINETRAEntityResolution", case, users[0].user_id,
                                 {"authorization_id": authorization_id, "other_case": b if case == a else a,
                                  "shared_identifiers": len(shared_identifiers),
                                  "candidates": len(name_candidates)})
        return result
