"""Central registry of TRINETRA investigation agents.

Registration is closed: only host code registers agents. The registry keeps
every version of an agent, selects by capability among *operational, enabled
and healthy* agents (highest version unless a version is pinned), validates
declared dependencies, persists enable/disable/configure decisions in an
append-only table, and tracks health and execution metrics.

A pending agent is registered as a description of a capability, with the
reason it is unavailable. It has no implementation object, so it cannot be
executed, and it is always reported as PENDING_IMPLEMENTATION.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import defaultdict
from datetime import datetime, timezone

from dfap.trinetra.errors import AuthorizationDenied, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json
from dfap.trinetra.orchestration.agent import InvestigationAgent, now_iso
from dfap.trinetra.orchestration.contracts import AgentSpec, Availability, HealthReport, HealthStatus

ENGINE_CAPABILITIES = {"EVIDENCE_INVENTORY", "IMPACT_ANALYSIS"}  # provided by the orchestrator itself


def _version_key(version: str):
    parts = []
    for piece in version.replace("-", ".").split("."):
        parts.append((0, int(piece), "") if piece.isdigit() else (1, 0, piece))
    return tuple(parts)


class AgentMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.data = defaultdict(lambda: {"executions": 0, "completed": 0, "failed": 0, "timeouts": 0,
                                         "cancelled": 0, "seconds_total": 0.0, "seconds_max": 0.0,
                                         "cpu_seconds_total": 0.0, "output_bytes_total": 0, "last_error": None})

    def record(self, agent_id: str, outcome: str, seconds: float, cpu: float = 0.0, output_bytes: int = 0,
               error: str | None = None):
        with self._lock:
            m = self.data[agent_id]
            m["executions"] += 1
            m[{"COMPLETED": "completed", "TIMEOUT": "timeouts", "CANCELLED": "cancelled"}.get(outcome, "failed")] += 1
            m["seconds_total"] += seconds
            m["seconds_max"] = max(m["seconds_max"], seconds)
            m["cpu_seconds_total"] += cpu
            m["output_bytes_total"] += output_bytes
            if error:
                m["last_error"] = error[:200]

    def snapshot(self, agent_id: str | None = None) -> dict:
        with self._lock:
            items = {k: dict(v) for k, v in self.data.items() if agent_id in (None, k)}
        for v in items.values():
            n = v["executions"]
            v["failure_rate"] = round((v["failed"] + v["timeouts"]) / n, 4) if n else 0.0
            v["seconds_mean"] = round(v["seconds_total"] / n, 4) if n else 0.0
            v["seconds_total"] = round(v["seconds_total"], 4)
            v["cpu_seconds_total"] = round(v["cpu_seconds_total"], 4)
        return items if agent_id is None else items.get(agent_id, AgentMetrics()._empty())

    @staticmethod
    def _empty():
        return {"executions": 0, "completed": 0, "failed": 0, "timeouts": 0, "cancelled": 0, "failure_rate": 0.0,
                "seconds_mean": 0.0, "seconds_max": 0.0, "seconds_total": 0.0, "cpu_seconds_total": 0.0,
                "output_bytes_total": 0, "last_error": None}


class AgentCatalog:
    def __init__(self, repository, audit, policy=None):
        self.repository, self.audit, self.policy = repository, audit, policy
        self._lock = threading.RLock()
        self._specs: dict[str, dict[str, AgentSpec]] = {}
        self._impl: dict[tuple[str, str], InvestigationAgent] = {}
        self._health: dict[tuple[str, str], HealthReport] = {}
        self.metrics = AgentMetrics()

    # ------------------------------------------------------------ registration (host code only)
    def register(self, agent: InvestigationAgent) -> AgentSpec:
        spec = AgentSpec.model_validate(agent.spec.model_dump())
        if spec.availability is not Availability.OPERATIONAL:
            raise ValidationFailed("Register pending capabilities with register_pending()")
        with self._lock:
            if spec.version in self._specs.get(spec.agent_id, {}):
                raise ValidationFailed(f"{spec.agent_id} {spec.version} is already registered")
            pending = self._specs.get(spec.agent_id, {})
            if any(s.availability is Availability.PENDING_IMPLEMENTATION for s in pending.values()):
                self._specs[spec.agent_id] = {}  # a real implementation replaces the pending placeholder
            agent.initialize(self._stored_config(spec.agent_id))
            self._specs.setdefault(spec.agent_id, {})[spec.version] = spec
            self._impl[(spec.agent_id, spec.version)] = agent
        return spec

    def register_pending(self, spec: AgentSpec) -> AgentSpec:
        spec = AgentSpec.model_validate(spec.model_dump())
        if spec.availability is not Availability.PENDING_IMPLEMENTATION:
            raise ValidationFailed("register_pending() only accepts PENDING_IMPLEMENTATION specs")
        with self._lock:
            if self._specs.get(spec.agent_id):
                return next(iter(self._specs[spec.agent_id].values()))
            self._specs[spec.agent_id] = {spec.version: spec}
        return spec

    # ------------------------------------------------------------ controls (persisted, audited)
    def _controls(self, agent_id):
        return self.repository.connection.execute(
            "SELECT * FROM trinetra_agent_controls WHERE agent_id=? ORDER BY at, rowid", (agent_id,)).fetchall()

    def _enabled(self, agent_id) -> tuple[bool, str | None]:
        with self.repository.lock:
            rows = [r for r in self._controls(agent_id) if r["action"] in {"ENABLE", "DISABLE"}]
        if rows and rows[-1]["action"] == "DISABLE":
            return False, rows[-1]["reason"]
        return True, None

    def _stored_config(self, agent_id) -> dict:
        with self.repository.lock:
            rows = [r for r in self._controls(agent_id) if r["action"] == "CONFIGURE"]
        return json.loads(rows[-1]["config"]) if rows else {}

    def _admin(self, actor_id):
        if self.policy is None:
            raise AuthorizationDenied("Agent administration is not configured")
        try:
            return self.policy.administrator(actor_id)
        except PermissionError:
            self.audit.log_security_violation("AGENT_ADMINISTRATION_DENIED", actor_id, {"target_id": "AGENTS"})
            raise AuthorizationDenied("Administrator required") from None

    def _control(self, actor_id, agent_id, action, reason, config=None):
        if agent_id not in self._specs:
            raise NotFound("Unknown agent")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValidationFailed("A reason (1-2000 characters) is required")
        self._admin(actor_id)
        with self.repository.transaction():
            control_id = f"CTL-{uuid.uuid4().hex[:16].upper()}"
            self.repository.connection.execute(
                "INSERT INTO trinetra_agent_controls VALUES (?,?,?,?,?,?,?)",
                (control_id, agent_id, action, canonical_json(config) if config is not None else None,
                 reason.strip(), actor_id, datetime.now(timezone.utc).isoformat()))
            self.audit.log_event(f"AGENT_{action}", "TRINETRAAgent", agent_id, actor_id,
                                 {"control_id": control_id, "reason": reason.strip()[:200]})
        return self.describe(agent_id)

    def enable(self, actor_id, agent_id, reason):
        return self._control(actor_id, agent_id, "ENABLE", reason)

    def disable(self, actor_id, agent_id, reason):
        return self._control(actor_id, agent_id, "DISABLE", reason)

    def configure(self, actor_id, agent_id, config: dict, reason: str):
        if not isinstance(config, dict):
            raise ValidationFailed("config must be an object")
        with self._lock:
            agents = [self._impl[(agent_id, v)] for v in self._specs.get(agent_id, {}) if (agent_id, v) in self._impl]
        if not agents:
            raise ValidationFailed("Only operational agents can be configured")
        for agent in agents:
            agent.initialize(config)  # validates before anything is stored
        return self._control(actor_id, agent_id, "CONFIGURE", reason, config)

    # ------------------------------------------------------------ discovery and selection
    def health(self, agent_id: str, version: str | None = None) -> HealthReport:
        spec = self.spec(agent_id, version)
        agent = self._impl.get((spec.agent_id, spec.version))
        if agent is None:
            report = HealthReport(agent_id=agent_id, status=HealthStatus.NOT_APPLICABLE,
                                  detail=spec.unavailable_reason or "not implemented", checked_at=now_iso())
        else:
            try:
                report = agent.health()
            except Exception as exc:  # health checks must not crash the registry
                report = HealthReport(agent_id=agent_id, status=HealthStatus.UNHEALTHY,
                                      detail=f"health check failed: {type(exc).__name__}", checked_at=now_iso())
        self._health[(spec.agent_id, spec.version)] = report
        return report

    def spec(self, agent_id: str, version: str | None = None) -> AgentSpec:
        versions = self._specs.get(agent_id)
        if not versions:
            raise NotFound("Unknown agent")
        if version is None:
            return versions[max(versions, key=_version_key)]
        if version not in versions:
            raise NotFound("Unknown agent version")
        return versions[version]

    def implementation(self, agent_id: str, version: str) -> InvestigationAgent:
        agent = self._impl.get((agent_id, version))
        if agent is None:
            raise NotFound("Agent has no operational implementation")
        return agent

    def status(self, spec: AgentSpec) -> dict:
        enabled, reason = self._enabled(spec.agent_id)
        if spec.availability is Availability.PENDING_IMPLEMENTATION:
            state = "PENDING_IMPLEMENTATION"
        elif not enabled:
            state = "DISABLED"
        else:
            health = self._health.get((spec.agent_id, spec.version)) or self.health(spec.agent_id, spec.version)
            state = "AVAILABLE" if health.status in {HealthStatus.HEALTHY, HealthStatus.DEGRADED} else "UNHEALTHY"
        return {"state": state, "enabled": enabled, "disabled_reason": reason}

    def describe(self, agent_id: str) -> dict:
        spec = self.spec(agent_id)
        health = self._health.get((spec.agent_id, spec.version))
        return {**spec.model_dump(mode="json"), "versions": sorted(self._specs[agent_id], key=_version_key),
                "status": self.status(spec), "health": health.model_dump(mode="json") if health else None,
                "metrics": self.metrics.snapshot(agent_id),
                "configuration": self._stored_config(agent_id) if (agent_id, spec.version) in self._impl else None}

    def list(self, *, capability: str | None = None) -> list[dict]:
        ids = sorted(self._specs)
        out = [self.describe(a) for a in ids]
        if capability:
            out = [d for d in out if capability in d["capabilities"] or capability in d["pending_capabilities"]]
        return out

    def select(self, capability: str, pinned: dict | None = None) -> tuple[AgentSpec | None, str]:
        """Pick an executable agent for ``capability``; returns (spec, reason-if-none)."""
        candidates, reasons = [], []
        for agent_id, versions in sorted(self._specs.items()):
            for version, spec in versions.items():
                if capability in spec.pending_capabilities:
                    reasons.append(f"{spec.name}: capability {capability} pending implementation")
                if capability not in spec.capabilities:
                    continue
                if pinned and agent_id in pinned and pinned[agent_id] != version:
                    continue
                status = self.status(spec)
                if status["state"] == "AVAILABLE":
                    candidates.append(spec)
                elif status["state"] == "PENDING_IMPLEMENTATION":
                    reasons.append(f"{spec.name}: {spec.unavailable_reason}")
                else:
                    reasons.append(f"{spec.name}: {status['state'].lower()}"
                                   + (f" ({status['disabled_reason']})" if status["disabled_reason"] else ""))
        if not candidates:
            return None, "; ".join(reasons) or f"no agent provides {capability}"
        return max(candidates, key=lambda s: (_version_key(s.version), s.agent_id)), ""

    def capabilities(self) -> set[str]:
        caps = set(ENGINE_CAPABILITIES)
        for versions in self._specs.values():
            for spec in versions.values():
                caps |= set(spec.capabilities) | set(spec.pending_capabilities)
        return caps

    def validate_dependencies(self) -> list[str]:
        """Every declared dependency must name a known capability, and capabilities must not form a cycle."""
        problems, provided = [], self.capabilities()
        graph = defaultdict(set)
        for versions in self._specs.values():
            for spec in versions.values():
                for dep in spec.depends_on:
                    if dep not in provided:
                        problems.append(f"{spec.agent_id} depends on unknown capability {dep}")
                    for cap in spec.capabilities + spec.pending_capabilities:
                        graph[cap].add(dep)
        state = {}

        def visit(node, path):
            if state.get(node) == 1:
                problems.append("capability dependency cycle: " + " -> ".join(path + [node]))
                return
            if state.get(node) == 2:
                return
            state[node] = 1
            for nxt in sorted(graph[node]):
                visit(nxt, path + [node])
            state[node] = 2

        for node in sorted(graph):
            visit(node, [])
        return problems
