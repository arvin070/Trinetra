"""Case-scoped Behaviour Analysis service (program Module 07).

* Consumes the case's evidence records (M02), the latest entity-resolution run (M05, required; the
  run version can be pinned by the caller) and the latest knowledge graph version (M06, optional,
  for relationship context).
* Versioned, immutable runs. Unchanged inputs return the existing version. With new evidence, each
  subject's analysis is recomputed only if its feature series changed (incremental), and earlier
  versions stay queryable.
* Every finding cites the records its values were computed from and states the method, feature
  values, uncertainty and alternative explanations. Wording is checked against a list of
  profiling and protected-trait terms.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone

from dfap.trinetra.access import READ
from dfap.trinetra.behaviour import analysis as BA
from dfap.trinetra.behaviour.features import DOMAIN_GROUP, COUNT_FEATURES, extract, temporal_profile
from dfap.trinetra.db import apply_migrations
from dfap.trinetra.errors import EvidenceIntegrityError, NotFound, ValidationFailed
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text
from dfap.trinetra.log import get_logger

log = get_logger("behaviour")
FEATURE_DOMAINS = {**COUNT_FEATURES, "distinct_call_counterparts": ("CDR",), "distinct_beneficiaries": ("FINANCIAL",),
                   "distinct_email_recipients": ("EMAIL",), "mean_call_duration_seconds": ("CDR",)}
INTERPRETATION = ("Behavioural observations describe recorded activity in the evidence of this case: frequencies, "
                  "timing and changes. They are not assessments of character, intent, dangerousness or guilt, and a "
                  "change in recorded activity may come from how the evidence was collected.")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _fid(case_id, *parts):
    return f"BEH-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, *map(str, parts)))).hex[:20].upper()}"


def _domains(feature):
    if feature.startswith("amount_"):
        return ("FINANCIAL",)
    return FEATURE_DOMAINS.get(feature, ())


class BehaviourService:
    def __init__(self, engine, *, events=None, parameters=None):
        self.engine, self.guard, self.repository, self.audit = engine, engine.guard, engine.repository, engine.audit
        self.events = events
        self.parameters = {**BA.DEFAULTS, **(parameters or {})}
        apply_migrations(self.repository)

    def _db(self):
        return self.repository.connection

    def _latest(self, table, case_id, version_col="version"):
        row = self._db().execute(f"SELECT * FROM {table} WHERE case_id=? ORDER BY {version_col} DESC LIMIT 1",
                                 (case_id,)).fetchone()
        return row

    # ------------------------------------------------------------------ run
    def run(self, *, credential: str, case_id: str, interval: str | None = None) -> dict:
        return self.run_for(self.guard.require(credential, case_id, READ), case_id, interval=interval)

    def run_for(self, user, case_id: str, *, interval: str | None = None, workflow_id=None, should_stop=None,
                expected_er_version: int | None = None, progress=None) -> dict:
        p = {**self.parameters, **({"interval": interval} if interval else {})}
        if p["interval"] not in {"day", "week", "month"}:
            raise ValidationFailed("interval must be day, week or month")
        stop, report = should_stop or (lambda: None), progress or (lambda f, n: None)
        with self.repository.lock:
            er_row = self._latest("trinetra_er_runs", case_id)
            if er_row is None:
                raise NotFound("No entity resolution run exists for this case; resolve entities first")
            if sha256_text(er_row["output"]) != er_row["output_sha256"]:
                raise EvidenceIntegrityError()
            if expected_er_version is not None and er_row["version"] != expected_er_version:
                raise ValidationFailed(f"Entity resolution run v{expected_er_version} is no longer the latest "
                                       f"(v{er_row['version']}); refusing to analyse stale input")
            er = json.loads(er_row["output"])
            graph_row = self._db().execute("SELECT version FROM trinetra_graph_versions WHERE case_id=? ORDER BY "
                                           "version DESC LIMIT 1", (case_id,)).fetchone()
            graph_version = graph_row["version"] if graph_row else None
            records = self.engine.case_records(case_id)
            record_digest = self.engine.case_record_digest(case_id)
            latest = self._latest("trinetra_behaviour_runs", case_id)
            previous = json.loads(latest["output"]) if latest else None
        input_digest = sha256_text(canonical_json({"er": er_row["output_sha256"], "records": record_digest,
                                                   "graph": graph_version, "parameters": p,
                                                   "version": BA.BEHAVIOUR_VERSION}))
        if latest and latest["input_digest"] == input_digest:
            return {**self._render(latest), "unchanged": True}
        stop()
        extracted = extract(case_id, records, er, p["interval"])
        report(0.3, "features extracted")
        graph_ctx = self._graph_context(case_id, graph_version)
        output = self._analyse(case_id, er, extracted, p, graph_ctx, previous, stop, report)
        output["input"] = {"er_run_version": er_row["version"], "graph_version": graph_version,
                           "record_digest": record_digest, "input_digest": input_digest}
        body = canonical_json(output)
        with self.repository.transaction():
            latest = self._latest("trinetra_behaviour_runs", case_id)
            version = latest["version"] + 1 if latest else 1
            self._db().execute("INSERT INTO trinetra_behaviour_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (case_id, version, _now(), user.user_id, BA.BEHAVIOUR_VERSION, er_row["version"],
                                graph_version, input_digest, body, sha256_text(body)))
            rows = []
            for eid, feats in extracted["features"].items():
                for name, cells in feats.items():
                    for key, cell in cells.items():
                        rows.append((case_id, version, eid, name, key, cell["value"], cell["n"],
                                     canonical_json(cell["records"])))
            self._db().executemany("INSERT INTO trinetra_behaviour_features VALUES (?,?,?,?,?,?,?,?)", rows)
            self._db().executemany("INSERT INTO trinetra_behaviour_findings VALUES (?,?,?,?,?,?,?)",
                                   [(case_id, version, f["finding_id"], f["entity_id"], f["kind"], f["status"],
                                     canonical_json(f)) for f in output["findings"]])
            self.audit.log_event("BEHAVIOUR_RUN_CREATED", "TRINETRABehaviourAnalysis", case_id, user.user_id,
                                 {"version": version, "output_sha256": sha256_text(body),
                                  "er_run_version": er_row["version"], "findings": len(output["findings"])})
            row = self._db().execute("SELECT * FROM trinetra_behaviour_runs WHERE case_id=? AND version=?",
                                     (case_id, version)).fetchone()
        result = {**self._render(row), "unchanged": False}
        self._publish(case_id, result, workflow_id)
        return result

    def _graph_context(self, case_id, graph_version):
        if graph_version is None:
            return {}
        with self.repository.lock:
            rows = self._db().execute("SELECT source, target, status, edge_type FROM trinetra_graph_edges WHERE "
                                      "case_id=? AND version=?", (case_id, graph_version)).fetchall()
        degree, counterparts = Counter(), defaultdict(set)
        for r in rows:
            if r["status"] in {"OBSERVED", "VERIFIED"}:
                degree[r["source"]] += 1
                degree[r["target"]] += 1
                if r["edge_type"] != "USES_IDENTIFIER":
                    counterparts[r["source"]].add(r["target"])
                    counterparts[r["target"]].add(r["source"])
        return {"version": graph_version, "degree": degree, "counterparts": counterparts}

    def _analyse(self, case_id, er, ex, p, graph_ctx, previous, stop, report) -> dict:
        labels = {e["entity_id"]: (e.get("canonical_name") or e.get("canonical_value"), e["entity_type"])
                  for e in er["entities"]}
        rec_index = {}
        for evs in ex["events"].values():
            for e in evs:
                rec_index[e["record_id"]] = {"case_id": case_id, "evidence_id": e["evidence_id"],
                                             "record_id": e["record_id"], "row_sha256": e["row_sha256"]}
        prev_entities = (previous or {}).get("entities", {})
        prev_findings = defaultdict(list)
        prev_baselines = defaultdict(list)
        for f in (previous or {}).get("findings", []):
            prev_findings[f["entity_id"]].append(f)
        for b in (previous or {}).get("baselines", []):
            prev_baselines[b["entity_id"]].append(b)
        same_params = previous is not None and previous.get("parameters") == json.loads(canonical_json(p))
        entities, findings, baselines, reused = {}, [], [], 0
        total = len(ex["features"]) or 1
        for i, (eid, feats) in enumerate(sorted(ex["features"].items())):
            if i % 50 == 0:
                stop()
                report(0.3 + 0.6 * i / total, "analysing subjects")
            evs = ex["events"][eid]
            digest = sha256_text(canonical_json([feats, [e["record_id"] for e in evs], ex["coverage"]]))[:20]
            label, kind = labels.get(eid, (eid, "UNKNOWN"))
            graph = {"degree": graph_ctx.get("degree", {}).get(eid, 0),
                     "observed_counterparts": len(graph_ctx.get("counterparts", {}).get(eid, ())),
                     "graph_version": graph_ctx.get("version")} if graph_ctx else None
            entities[eid] = {"entity_id": eid, "label": label, "entity_type": kind, "digest": digest,
                             "temporal_profile": temporal_profile(evs), "undated_records": ex["undated"].get(eid, 0),
                             "domains": sorted({DOMAIN_GROUP.get(e["domain"], "other") for e in evs}),
                             "features": sorted(feats), "graph": graph}
            if same_params and prev_entities.get(eid, {}).get("digest") == digest:
                findings.extend(prev_findings[eid])
                baselines.extend(prev_baselines[eid])
                reused += 1
                continue
            f_entity, b_entity = self._entity(case_id, eid, label, feats, evs, ex, p, rec_index)
            findings.extend(f_entity[:p["max_findings_per_entity"]])
            baselines.extend(b_entity)
        findings.sort(key=lambda f: f["finding_id"])
        by_kind = Counter(f["kind"] for f in findings)
        return {"behaviour_version": BA.BEHAVIOUR_VERSION, "policy_version": BA.POLICY_VERSION, "case_id": case_id,
                "parameters": p, "interval": p["interval"], "intervals": ex["intervals"], "coverage": ex["coverage"],
                "entities": entities, "baselines": baselines, "findings": findings,
                "summary": {"subjects": len(entities), "findings": len(findings), "by_kind": dict(sorted(by_kind.items())),
                            "baselines_established": sum(1 for b in baselines if b["status"] == "ESTABLISHED"),
                            "insufficient_data": sum(1 for b in baselines if b["status"] == "INSUFFICIENT_DATA"),
                            "subjects_reused": reused, "subjects_recomputed": len(entities) - reused},
                "interpretation": INTERPRETATION,
                "limitations": ["Hours are UTC; local time zones are not established by the evidence.",
                                "Edge intervals only partly covered by the evidence are excluded from baselines and "
                                "change tests (they are still shown in feature series).",
                                "Intervals with no case evidence for a domain are missing, not zero.",
                                "Statistical significance is computed per subject and feature with Bonferroni "
                                "correction over intervals or splits, not across all subjects."]}

    def _entity(self, case_id, eid, label, feats, evs, ex, p, rec_index):
        findings, baselines = [], []

        def refs(record_ids):
            return [rec_index[r] for r in dict.fromkeys(record_ids) if r in rec_index][:20]

        def add(kind, key, statement, status, values, method, uncertainty, alternatives, record_ids):
            if not record_ids:
                return
            findings.append({"finding_id": _fid(case_id, eid, kind, key), "entity_id": eid, "entity_label": label,
                             "kind": kind, "status": status, "statement": BA.guard_text(statement),
                             "values": values, "method": method, "uncertainty": uncertainty,
                             "alternative_explanations": [BA.guard_text(a) for a in alternatives],
                             "evidence_refs": refs(record_ids), "interpretation": INTERPRETATION})

        for name, cells in feats.items():
            domains = _domains(name)
            covered = sorted(set().union(*(set(ex["coverage"].get(d, [])) for d in domains))) if domains else sorted(cells)
            partial = set().union(*(set(ex["partial_intervals"].get(d, [])) for d in domains)) if domains else set()
            series = BA._series(cells, [k for k in covered if k not in partial])  # partial edge intervals excluded
            base = BA.baseline(series, p)
            baselines.append({"baseline_id": _fid(case_id, eid, "baseline", name, BA.POLICY_VERSION,
                                                  canonical_json(base.get("intervals", []))),
                              "entity_id": eid, "feature": name, "policy_version": BA.POLICY_VERSION, **base})
            is_count = name in COUNT_FEATURES or name.startswith("distinct_")
            gaps = _gap_intervals(ex["intervals"], covered)
            for d in BA.deviations(name, series, base, p, is_count):
                cell = cells[d["interval"]]
                ratio = d["value"] / base["median"] if base["median"] else None
                alt = _alternatives(ex, domains, d["interval"], gaps, base, d["direction"], p, entity_ratio=ratio,
                                    source_shift=_new_source_share(evs, domains, base["intervals"], [d["interval"]]),
                                    single=True)
                status = "UNCERTAIN" if alt["coverage_explains"] else "INFERRED"
                add("BASELINE_DEVIATION", f"{name}:{d['interval']}",
                    f"{name.replace('_', ' ')} in {d['interval']} was {d['value']:g} against a baseline median of "
                    f"{d['baseline_median']:g} ({d['direction'].lower()}).", status,
                    {"feature": name, **d, "baseline_n": base["n"], "baseline_mad": base["mad"]},
                    "robust z (median/MAD, dfap.m3.baseline) with Poisson tail test, Bonferroni over intervals",
                    {"robust_z": d["robust_z"], "poisson_tail_p": d["poisson_tail_p"],
                     "baseline_intervals": base["n"]}, alt["explanations"], cell["records"])
            cp = BA.change_point(series, p)
            if cp:
                split_keys = [k for k, _ in series]
                alt = _alternatives(ex, domains, cp["split_interval"], gaps, base, cp["direction"], p,
                                    source_shift=_new_source_share(evs, domains, split_keys[:cp["split_index"]],
                                                                   split_keys[cp["split_index"]:]),
                                    entity_ratio=cp["ratio"])
                status = "UNCERTAIN" if alt["coverage_explains"] else "INFERRED"
                before = [k for k, _ in series[:cp["split_index"]]][-2:]
                after = [k for k, _ in series[cp["split_index"]:]][:2]
                record_ids = [r for k in before + after for r in cells[k]["records"][:5]]
                add("ACTIVITY_CHANGE", f"{name}:{cp['split_interval']}",
                    f"Recorded {name.replace('_', ' ')} changed from a median of {cp['before_median']:g} to "
                    f"{cp['after_median']:g} per {p['interval']} from {cp['split_interval']} "
                    f"({cp['direction'].lower()}).", status, {"feature": name, **cp},
                    "Mann-Whitney U over all admissible splits, Bonferroni-adjusted",
                    {"p_value": cp["p_value"], "p_adjusted": cp["p_adjusted"], "case_volume_ratio":
                     alt["case_ratio"]}, alt["explanations"], record_ids)
        domains_used = {e["domain"] for e in evs}
        daily_covered = sorted(set().union(*(set(ex["day_coverage"].get(d, [])) for d in domains_used)))
        for pat in BA.periodicity(evs, daily_covered):
            ids = [e["record_id"] for e in evs][:20]
            if pat["kind"] == "HOUR_OF_DAY_CONCENTRATION":
                text = (f"{pat['share_in_peak_hours']:.0%} of recorded events fall in UTC hours "
                        f"{', '.join(map(str, pat['peak_hours_utc']))}.")
            elif pat["kind"] == "WEEKDAY_CONCENTRATION":
                text = "Recorded events are unevenly spread across weekdays."
            else:
                text = f"Daily recorded activity repeats weekly (lag-7 autocorrelation {pat['lag7_autocorrelation']})."
            add("PERIODIC_ACTIVITY", pat["kind"], text, "INFERRED", pat,
                "chi-square against uniform" if "chi_square_p" in pat else "lag-7 autocorrelation",
                {k: pat[k] for k in ("chi_square_p", "lag7_autocorrelation") if k in pat},
                ["Collection schedules or time-zone conversion can create apparent timing patterns.",
                 "Hours are UTC; the subject's local time is not established."], ids)
        labels = lambda x: x  # noqa: E731
        for seq in BA.recurring_sequences(evs, p, labels):
            add("RECURRING_SEQUENCE", f"{seq['first']['domain']}:{seq['first']['counterpart']}>"
                                      f"{seq['then']['domain']}:{seq['then']['counterpart']}",
                f"On {seq['days']} separate days a {seq['first']['domain']} event with {seq['first']['counterpart']} "
                f"was followed within {seq['window_hours']:g} h by a {seq['then']['domain']} event with "
                f"{seq['then']['counterpart']}.", "INFERRED", seq, "ordered pair support over distinct days",
                {"support_days": seq["days"], "binomial_p": seq["binomial_p"], "pairs_tested": seq["pairs_tested"]},
                ["Temporal order only: the first event is not shown to cause the second.",
                 "Routine scheduling can produce recurring pairs."], seq["records"])
        for c in BA.cross_domain(feats, ex["intervals"]):
            ids = [r for f in c["features"] for k in sorted(feats[f])[:3] for r in feats[f][k]["records"][:3]]
            add("CROSS_DOMAIN_COVARIATION", "~".join(c["features"]),
                f"Recorded {c['features'][0].replace('_', ' ')} and {c['features'][1].replace('_', ' ')} vary together "
                f"across {c['intervals']} intervals (Spearman {c['spearman_rho']}).", "INFERRED", c,
                "Spearman rank correlation", {"p_value": c["p_value"], "intervals": c["intervals"]},
                ["Correlation does not establish that one activity causes the other.",
                 "Both series can follow the same evidence-collection volume."], ids)
        return findings, baselines

    # ------------------------------------------------------------------ helpers / reads
    @staticmethod
    def _render(row) -> dict:
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        out = json.loads(row["output"])
        return {"version": row["version"], "created_at": row["created_at"], "created_by": row["created_by"],
                "behaviour_version": row["behaviour_version"], "er_run_version": row["er_run_version"],
                "graph_version": row["graph_version"], "output_sha256": row["output_sha256"],
                "summary": out["summary"], "interval": out["interval"], "interpretation": out["interpretation"]}

    def _publish(self, case_id, result, workflow_id):
        if self.events is None or workflow_id is not None:
            return
        from dfap.trinetra.orchestration.events import Event, EventType
        try:
            self.events.publish(Event(event_type=EventType.BEHAVIOUR_ANALYSIS_COMPLETED, case_id=case_id,
                                      source_agent="A09-BEHAVIOUR-ANALYSIS",
                                      correlation_id=f"behaviour:{case_id}:{result['version']}",
                                      payload={"behaviour_version": result["version"],
                                               "subjects": result["summary"]["subjects"],
                                               "findings": result["summary"]["findings"]},
                                      dedup_key=f"behaviour:{result['version']}:completed"))
        except Exception:
            log.warning("behaviour event rejected")

    def _run_row(self, case_id, version=None):
        with self.repository.lock:
            if version is None:
                row = self._latest("trinetra_behaviour_runs", case_id)
            else:
                row = self._db().execute("SELECT * FROM trinetra_behaviour_runs WHERE case_id=? AND version=?",
                                         (case_id, version)).fetchone()
        if row is None:
            raise NotFound("No behaviour analysis run exists for this case" if version is None else
                           "Behaviour analysis version not found")
        return row

    def output_internal(self, case_id, version=None) -> dict:
        row = self._run_row(case_id, version)
        if sha256_text(row["output"]) != row["output_sha256"]:
            raise EvidenceIntegrityError()
        return {**json.loads(row["output"]), "run_version": row["version"]}

    def summary(self, *, credential, case_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        return self._render(self._run_row(case_id, version))

    def versions(self, *, credential, case_id) -> list[dict]:
        self.guard.require(credential, case_id, READ)
        with self.repository.lock:
            rows = self._db().execute("SELECT * FROM trinetra_behaviour_runs WHERE case_id=? ORDER BY version",
                                      (case_id,)).fetchall()
        return [self._render(r) for r in rows]

    def subjects(self, *, credential, case_id, version=None, offset=0, limit=100) -> dict:
        self.guard.require(credential, case_id, READ)
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")
        out = self.output_internal(case_id, version)
        items = sorted(out["entities"].values(), key=lambda e: (-e["temporal_profile"]["events"], e["entity_id"]))
        return {"version": out["run_version"], "total": len(items), "items": items[offset:offset + limit]}

    def entity_summary(self, *, credential, case_id, entity_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        out = self.output_internal(case_id, version)
        entity = out["entities"].get(entity_id)
        if entity is None:
            raise NotFound("No behaviour analysis for this entity")
        return {"version": out["run_version"], **entity,
                "baselines": [b for b in out["baselines"] if b["entity_id"] == entity_id],
                "findings": [f for f in out["findings"] if f["entity_id"] == entity_id],
                "interpretation": out["interpretation"]}

    def features(self, *, credential, case_id, entity_id, feature=None, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        v = self._run_row(case_id, version)["version"]
        query = ("SELECT feature, interval_key, value, observations, record_ids FROM trinetra_behaviour_features "
                 "WHERE case_id=? AND version=? AND entity_id=?")
        args = [case_id, v, entity_id]
        if feature:
            query, args = query + " AND feature=?", args + [feature]
        with self.repository.lock:
            rows = self._db().execute(query + " ORDER BY feature, interval_key", args).fetchall()
        if not rows:
            raise NotFound("No features for this entity")
        series = defaultdict(list)
        for r in rows:
            series[r["feature"]].append({"interval": r["interval_key"], "value": r["value"],
                                         "observations": r["observations"], "record_ids": json.loads(r["record_ids"])})
        return {"version": v, "entity_id": entity_id, "features": dict(series),
                "note": "Intervals absent from a series had no case evidence for that domain (missing, not zero)."}

    def findings(self, *, credential, case_id, kind=None, entity_id=None, status=None, version=None, offset=0,
                 limit=100) -> dict:
        self.guard.require(credential, case_id, READ)
        if offset < 0 or not 1 <= limit <= 500:
            raise ValidationFailed("offset must be >= 0 and limit 1..500")
        v = self._run_row(case_id, version)["version"]
        query, args = "FROM trinetra_behaviour_findings WHERE case_id=? AND version=?", [case_id, v]
        for col, val in (("kind", kind), ("entity_id", entity_id), ("status", status)):
            if val:
                query, args = query + f" AND {col}=?", args + [val]
        with self.repository.lock:
            total = self._db().execute(f"SELECT count(*) {query}", args).fetchone()[0]
            rows = self._db().execute(f"SELECT finding {query} ORDER BY finding_id LIMIT ? OFFSET ?",
                                      args + [limit, offset]).fetchall()
        return {"version": v, "total": total, "offset": offset, "limit": limit,
                "items": [json.loads(r["finding"]) for r in rows]}

    def finding(self, *, credential, case_id, finding_id, version=None) -> dict:
        self.guard.require(credential, case_id, READ)
        v = self._run_row(case_id, version)["version"]
        with self.repository.lock:
            row = self._db().execute("SELECT finding FROM trinetra_behaviour_findings WHERE case_id=? AND version=? "
                                     "AND finding_id=?", (case_id, v, finding_id)).fetchone()
        if row is None:
            raise NotFound("Finding not found")
        return {"version": v, **json.loads(row["finding"])}

    def activity(self, *, credential, case_id, entity_id, version=None) -> dict:
        """Visualization contract for Module 13: per-feature series, hour and weekday histograms, findings."""
        feats = self.features(credential=credential, case_id=case_id, entity_id=entity_id, version=version)
        entity = self.entity_summary(credential=credential, case_id=case_id, entity_id=entity_id, version=version)
        return {"version": feats["version"], "entity_id": entity_id, "label": entity["label"],
                "series": {k: [{"x": c["interval"], "y": c["value"]} for c in v] for k, v in feats["features"].items()},
                "hour_histogram_utc": entity["temporal_profile"]["hour_histogram_utc"],
                "weekday_histogram": entity["temporal_profile"]["weekday_histogram"],
                "markers": [{"kind": f["kind"], "status": f["status"], "at": f["values"].get("interval") or
                             f["values"].get("split_interval"), "finding_id": f["finding_id"]}
                            for f in entity["findings"] if f["kind"] in {"BASELINE_DEVIATION", "ACTIVITY_CHANGE"}],
                "interpretation": entity["interpretation"]}


def _gap_intervals(all_keys, covered):
    covered = set(covered)
    return [k for k in all_keys if k not in covered]


def _new_source_share(evs, domains, before_keys, after_keys):
    """Share of the subject's records in ``after_keys`` that come from evidence sources absent before."""
    before, after = set(before_keys), set(after_keys)
    known = {e["evidence_id"] for e in evs if e["domain"] in domains and e["interval"] in before}
    later = [e for e in evs if e["domain"] in domains and e["interval"] in after]
    if not later:
        return None
    new = [e for e in later if e["evidence_id"] not in known]
    return {"share": round(len(new) / len(later), 3), "sources": sorted({e["evidence_id"] for e in new})[:5]}


def _alternatives(ex, domains, key, gaps, base, direction, p, entity_ratio=None, single=False, source_shift=None):
    covered = sorted(set().union(*(set(ex["coverage"].get(d, [])) for d in domains))) if domains else ex["intervals"]
    if single:  # one interval against the case's own baseline intervals
        case_ratio = BA.case_interval_ratio(ex["events"], domains, base.get("intervals", []), key)
    else:
        case_ratio = BA.case_volume_ratio(ex["events"], domains, covered, key)
    explains = False
    out = ["A change in the subject's recorded activity in this evidence."]
    if case_ratio is not None and entity_ratio is not None:
        same_direction = (case_ratio > 1) == (entity_ratio > 1)
        if same_direction and max(case_ratio, entity_ratio) / max(1e-9, min(case_ratio, entity_ratio)) <= \
                p["coverage_ratio_tolerance"] and abs(case_ratio - 1) >= 0.3:
            explains = True
            out.insert(0, f"Case-wide {', '.join(domains)} volume changed by a similar factor ({case_ratio}) at the "
                          "same point: likely a change in evidence collection or coverage, not in the subject's "
                          "activity.")
    elif case_ratio is not None and abs(case_ratio - 1) >= 0.5 and \
            ((case_ratio > 1) == (direction == "INCREASE")):
        explains = True
        out.insert(0, f"Case-wide {', '.join(domains)} volume changed by a factor of {case_ratio} at the same point; "
                      "the deviation may reflect evidence collection rather than the subject's activity.")
    if source_shift and source_shift["share"] >= 0.3:
        explains = True
        out.insert(0, f"{source_shift['share']:.0%} of the subject's records in this period come from evidence "
                      f"source(s) {', '.join(source_shift['sources'])} that contributed nothing to the baseline: "
                      "likely a change in collection, not in activity.")
    near = [g for g in gaps if g and abs(ex["intervals"].index(g) - ex["intervals"].index(key)) <= 1] \
        if key in ex["intervals"] else []
    if near:
        out.append(f"Evidence is missing for adjacent interval(s) {', '.join(near)}; the comparison may be incomplete.")
    if base.get("status") == "ESTABLISHED" and base["n"] < 8:
        out.append(f"The baseline rests on only {base['n']} intervals.")
    out.append("Evidence for the comparison periods may be incomplete or collected differently.")
    return {"explanations": out, "coverage_explains": explains, "case_ratio": case_ratio}
