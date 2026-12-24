"""Deterministic core of the TRINETRA Entity Resolution Agent (program Module 05).

Pipeline (case-scoped, deterministic, reproducible):

1. **Observations**:
   * every identifier in every non-duplicate record becomes an identifier observation: original and
     normalized value, normalization status, role, time, evidence reference;
   * observations of one normalized value form an identifier unit ``ID:<TYPE>:<value>`` (exact
     identifier equality);
   * every named party in a record becomes a party mention ``MEN-…`` carrying the identifiers
     attributed to that party in that record.
2. **Identifier usage**:
   * the named users of each identifier are grouped by name compatibility;
   * several incompatible groups make it a shared identifier: ``CONCURRENT_SHARED_USE`` when their
     periods overlap, ``SEQUENTIAL_POSSIBLE_REASSIGNMENT`` when they do not;
   * identifier equality is never treated as identity equality.
3. **Candidates**: blocking (``blocking.py``) emits explained candidate pairs.
4. **Deterministic rules** first: investigator decisions, shared identifiers with disagreeing
   names, weak-identifier-only evidence, organization names.
5. **Probabilistic linkage**, Fellegi-Sunter (formulation reused from ``dfap.linkage``):
   * one categorical name feature, with levels from several similarity metrics, so name evidence
     counts once;
   * one strong-identifier feature, one device feature and one IP feature; correlated identifiers
     of one class count once;
   * a feature that cannot be evaluated because one side lacks that attribute is MISSING
     (weight 0), not a disagreement.
6. **Outcomes** under policy ``DECISION_POLICY_VERSION``: VERIFIED_ASSOCIATION,
   HIGH_CONFIDENCE_CANDIDATE, AMBIGUOUS_MATCH, CONFLICTING_EVIDENCE, INSUFFICIENT_EVIDENCE,
   REJECTED_MATCH. ``model_posterior`` is the model's posterior under documented m/u parameters;
   it is labeled uncalibrated unless a calibrator fitted on labeled data is supplied.
7. **Clustering**:
   * investigator must-links first;
   * HIGH_CONFIDENCE candidates merge only if no member pair across the two clusters conflicts,
     so A~B and B~C never imply A~C without checking A against C;
   * cannot-links always hold.
8. **Profiles**: canonical attributes by documented rules, alternative values, evidence
   references, relationship layers (observed, inferred, verified, disputed), conflicts, stable
   entity ids with lineage, and per-entity versions.
"""
from __future__ import annotations

import math
import re
import unicodedata
import uuid
from collections import defaultdict
from functools import lru_cache

from dfap.linkage import _jaro_winkler_sim

# Exact dfap.linkage Jaro-Winkler, memoized (names and tokens repeat heavily across candidate pairs).
jaro_winkler = lru_cache(maxsize=1_000_000)(_jaro_winkler_sim)
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text
from dfap.trinetra.resolution.blocking import DEFAULT_BLOCKING, generate_candidates
from dfap.trinetra.resolution.similarity import fold, name_features, transliteration_key

ER_VERSION = "trinetra.entity-resolution.v2"
DECISION_POLICY_VERSION = "trinetra.er.policy.v1"

ENTITY_TYPE = {"PHONE": "PHONE", "EMAIL": "EMAIL", "ACCOUNT": "FINANCIAL_ACCOUNT", "IP_ADDRESS": "IP_ADDRESS",
               "DEVICE_ID": "DEVICE", "IMEI": "DEVICE", "MAC_ADDRESS": "DEVICE", "SOCIAL_HANDLE": "SOCIAL_ACCOUNT",
               "IMSI": "SIM_IDENTIFIER", "USERNAME": "ACCOUNT_USERNAME", "HOSTNAME": "DEVICE",
               "NETWORK_SESSION": "NETWORK_SESSION"}
STRONG = {"PHONE", "EMAIL", "ACCOUNT", "SOCIAL_HANDLE", "IMSI"}
DEVICE = {"DEVICE_ID", "IMEI", "MAC_ADDRESS"}
WEAK = {"IP_ADDRESS"}
NOT_IDENTIFYING = {"NETWORK_SESSION", "HOSTNAME", "USERNAME"}  # entities, but never matching evidence
ORG_SUFFIXES = re.compile(r"\b(pvt|private|ltd|limited|llp|llc|inc|incorporated|corp|corporation|co|company|"
                          r"plc|gmbh|sa|ag|bank|the)\b")
SOURCE_RELIABILITY = {"FINANCIAL": 5, "CASE_EVIDENCE": 4, "CDR": 3, "IPDR": 3, "EMAIL": 2, "SOCIAL": 1}

OUTCOMES = ("VERIFIED_ASSOCIATION", "HIGH_CONFIDENCE_CANDIDATE", "AMBIGUOUS_MATCH", "CONFLICTING_EVIDENCE",
            "INSUFFICIENT_EVIDENCE", "REJECTED_MATCH")
LEGACY_DECISION = {"VERIFIED_ASSOCIATION": "MERGE", "HIGH_CONFIDENCE_CANDIDATE": "MERGE",
                   "AMBIGUOUS_MATCH": "REVIEW", "CONFLICTING_EVIDENCE": "SHARED_IDENTIFIER",
                   "INSUFFICIENT_EVIDENCE": "NO_MATCH", "REJECTED_MATCH": "NO_MATCH"}

DEFAULT_PARAMETERS = {
    "prior": 0.02,
    # Decision policy per entity type; thresholds are on the model posterior and are justified in
    # docs/architecture/ENTITY_MATCHING_PIPELINE.md and measured in docs/testing/M05_BENCHMARK_REPORT.md.
    "policy": {"PERSON": {"auto_merge_posterior": 0.95, "review_posterior": 0.50, "requires_strong_identifier": True},
               "ORGANIZATION": {"auto_merge": "EXACT_NORMALIZED_NAME", "review_levels": ["HIGH", "PARTIAL"]}},
    "merge_probability": 0.95,     # backward-compatible alias of policy.PERSON.auto_merge_posterior
    "review_probability": 0.50,    # backward-compatible alias of policy.PERSON.review_posterior
    "name_conflict_jw": 0.60,
    "reassignment_min_gap_hours": 72,   # sequential use closer than this is reported as concurrent sharing
    "max_block_size": 200,
    "blocking": {},
    "m_u": {
        "name": {"EXACT": (0.55, 0.002), "HIGH": (0.25, 0.010), "PARTIAL": (0.12, 0.040),
                 "DISAGREE": (0.08, 0.948)},
        "strong_identifier": (0.65, 0.0005),
        "device": (0.25, 0.004),
        "ip_address": (0.20, 0.030),
    },
}


def _uid(*parts) -> str:
    return uuid.uuid5(NAMESPACE_TRINETRA, "|".join(parts)).hex[:20].upper()


def entity_id(case_id: str, kind: str, unit: str) -> str:
    return f"ENT-{_uid(case_id, 'entity', kind, unit)}"


def mention_id(record_id: str, role: str, field: str, value: str) -> str:
    return f"MEN-{_uid(record_id, role, field, value)}"


def pair_key(a: str, b: str) -> str:
    return f"{min(a, b)}|{max(a, b)}"


def identifier_unit(identifier: dict, record: dict) -> str:
    if identifier["type"] == "SOCIAL_HANDLE":
        platform = str(record.get("attributes", {}).get("platform") or "?").strip().lower() or "?"
        return f"ID:SOCIAL_HANDLE:{platform}:{identifier['value']}"
    return f"ID:{identifier['type']}:{identifier['value']}"


def unit_type(unit: str) -> str:
    return unit.split(":")[1]


@lru_cache(maxsize=500_000)
def normalize_name(value: str, organization=False) -> str:
    text = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    if organization:
        text = ORG_SUFFIXES.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


@lru_cache(maxsize=500_000)
def name_similarity(a: str, b: str, organization=False) -> tuple[float, str]:
    na, nb = normalize_name(a, organization), normalize_name(b, organization)
    if not na or not nb:
        return 0.0, "DISAGREE"
    if na == nb:
        return 1.0, "EXACT"
    ta, tb = na.split(), nb.split()
    reordered = jaro_winkler(" ".join(sorted(ta)), " ".join(sorted(tb)))
    score = max(jaro_winkler(na, nb), reordered)
    if sorted(ta) == sorted(tb):
        return round(score, 4), "HIGH"
    if not organization and len(ta) > 1 and len(tb) > 1:
        # Order-independent family-name check: align one shared token, compare the remaining given names.
        shared = next(((x, y) for x in ta for y in tb if len(x) > 1 and len(y) > 1 and jaro_winkler(x, y) >= 0.92),
                      None)
        if shared:
            rest_a = [t for t in ta if t != shared[0]] or [""]
            rest_b = [t for t in tb if t != shared[1]] or [""]
            if rest_a[0] and rest_b[0] and rest_a[0][0] != rest_b[0][0]:
                # Same surname, different given-name initial: typically relatives sharing a phone or address.
                return round(min(score, 0.4), 4), "DISAGREE"
            if rest_a[0] and rest_b[0] and (len(rest_a[0]) == 1 or len(rest_b[0]) == 1):
                return round(max(score, 0.85), 4), "PARTIAL"  # initial-compatible ("A Rao" ~ "Asha Rao")
    if not organization and transliteration_key(na) == transliteration_key(nb):
        return round(max(score, 0.93), 4), "HIGH"    # romanization variant ("Shaarma" ~ "Sharma")
    if score >= 0.93:
        return round(score, 4), "HIGH"
    if score >= 0.85:
        return round(score, 4), "PARTIAL"
    return round(score, 4), "DISAGREE"


def _ref(record, field=None):
    out = {"case_id": record["case_id"], "evidence_id": record["evidence_id"], "record_id": record["record_id"],
           "row_sha256": record["provenance"]["row_sha256"]}
    if field:
        out["field"] = field
    return out


def _parse(value):
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _min(a, b):
    return b if a is None else (a if b is None else min(a, b))


def _max(a, b):
    return b if a is None else (a if b is None else max(a, b))


# ============================================================ 1. observations
def build_units(case_id: str, records: list[dict]):
    """Return identifier units and party mentions from case-scoped, non-duplicate records."""
    identifiers, parties = {}, {}
    for record in records:
        if record["case_id"] != case_id or record["quality"].get("duplicate_of"):
            continue
        by_role = defaultdict(list)
        observed = list(record["identifiers"])
        session = (record.get("attributes") or {}).get("session_id")
        if session and record["domain"] == "IPDR":
            observed.append({"type": "NETWORK_SESSION", "value": str(session).strip(), "original": str(session),
                             "field": "session_id", "role": "CONTEXT", "status": "OK"})
        for ident in observed:
            if ident["type"] not in ENTITY_TYPE:
                continue
            unit = identifier_unit(ident, record)
            item = identifiers.setdefault(unit, {"unit": unit, "identifier_type": ident["type"],
                                                 "entity_type": ENTITY_TYPE[ident["type"]], "value": ident["value"],
                                                 "raw_variants": defaultdict(int), "refs": [], "domains": set(),
                                                 "first_seen": None, "last_seen": None, "statuses": set()})
            item["raw_variants"][ident.get("original", ident["value"])] += 1
            item["refs"].append({**_ref(record, ident["field"]), "role": ident["role"],
                                 "observed_at": record["occurred_at"]})
            item["domains"].add(record["domain"])
            item["statuses"].add(ident.get("status", "OK"))
            item["first_seen"] = _min(item["first_seen"], record["occurred_at"])
            item["last_seen"] = _max(item["last_seen"], record["occurred_at"])
            by_role[ident["role"]].append(unit)
        for name in record["names"]:
            kind = "ORGANIZATION" if name["type"] == "ORGANIZATION_NAME" else "PERSON"
            mid = mention_id(record["record_id"], name["role"], name["field"], name["value"])
            attached = sorted({u for u in by_role.get(name["role"], []) if unit_type(u) not in NOT_IDENTIFYING}) \
                if kind == "PERSON" else []
            parties[mid] = {"unit": mid, "entity_type": kind, "name": name["value"], "role": name["role"],
                            "field": name["field"], "identifiers": attached, "_idset": frozenset(attached),
                            "ref": _ref(record, name["field"]),
                            "occurred_at": record["occurred_at"], "domain": record["domain"],
                            "name_note": name.get("note"), "record_id": record["record_id"]}
    return identifiers, parties


# ============================================================ 2. identifier usage
def identifier_usage(parties: dict, p: dict) -> dict:
    """Group the named users of each identifier by name compatibility; several groups = shared identifier."""
    users = defaultdict(list)
    for mid in sorted(parties):
        m = parties[mid]
        if m["entity_type"] == "PERSON":
            for unit in m["identifiers"]:
                users[unit].append(mid)
    usage = {}
    for unit, mids in sorted(users.items()):
        groups = []
        for mid in mids:
            name = parties[mid]["name"]
            for g in groups:
                if name_similarity(name, g["representative"])[1] != "DISAGREE":
                    g["mentions"].append(mid)
                    break
            else:
                groups.append({"representative": name, "mentions": [mid]})
        if len(groups) < 2:
            usage[unit] = {"pattern": "SINGLE_NAME_GROUP", "groups": len(groups)}
            continue
        spans = []
        for g in groups:
            times = sorted(t for t in (parties[x]["occurred_at"] for x in g["mentions"]) if t)
            spans.append((times[0], times[-1]) if times else (None, None))
        known = sorted(s for s in spans if s[0])
        gap = p.get("reassignment_min_gap_hours", 72) * 3600
        overlap = any(a[0] <= b[1] and b[0] <= a[1] for i, a in enumerate(known) for b in known[i + 1:]) or any(
            (_parse(b[0]) - _parse(a[1])).total_seconds() < gap for a, b in zip(known, known[1:]))
        pattern = "CONCURRENT_SHARED_USE" if overlap or len(known) < len(spans) else \
            "SEQUENTIAL_POSSIBLE_REASSIGNMENT"
        usage[unit] = {"pattern": pattern, "groups": len(groups),
                       "periods": [{"names": sorted({parties[x]["name"] for x in g["mentions"]})[:10],
                                    "first_seen": s[0], "last_seen": s[1], "mentions": len(g["mentions"])}
                                   for g, s in zip(groups, spans)],
                       "group_of": {x: i for i, g in enumerate(groups) for x in g["mentions"]}}
    return usage


# ============================================================ 4-6. rules, linkage, outcomes
def _weight(agree: bool, m: float, u: float) -> float:
    return math.log2(m / u) if agree else math.log2((1 - m) / (1 - u))


def _classes(units):
    if isinstance(units, tuple):  # precomputed per mention in build_units
        return _classes_cached(units)
    return _classes_uncached(units)


@lru_cache(maxsize=500_000)
def _classes_cached(units: tuple):
    return _classes_uncached(units)


def _classes_uncached(units):
    out = {"strong_identifier": set(), "device": set(), "ip_address": set()}
    for u in units:
        t = unit_type(u)
        if t in STRONG:
            out["strong_identifier"].add(u)
        elif t in DEVICE:
            out["device"].add(u)
        elif t in WEAK:
            out["ip_address"].add(u)
    return out


def score_pair(a: dict, b: dict, p: dict, usage: dict | None = None, calibrator=None) -> dict:
    """Score one candidate pair: deterministic rules, then Fellegi-Sunter; returns an explained decision."""
    usage = usage or {}
    mu = p["m_u"]
    org = a["entity_type"] == "ORGANIZATION"
    ids_a, ids_b = a.get("_idset") or set(a["identifiers"]), b.get("_idset") or set(b["identifiers"])
    sim, level = name_similarity(a["name"], b["name"], organization=org)
    if level == "DISAGREE" and not (ids_a & ids_b):
        # Fast path: dissimilar names and nothing shared. Rejected; kept compactly (pair + posterior).
        total = math.log2(mu["name"]["DISAGREE"][0] / mu["name"]["DISAGREE"][1])
        if not org:
            ca, cb = _classes(tuple(a["identifiers"])), _classes(tuple(b["identifiers"]))
            total += sum(_weight(False, *mu[k]) for k in ca if ca[k] and cb[k])
        log_odds = math.log2(p["prior"] / (1 - p["prior"])) + total
        return {"pair": [a["unit"], b["unit"]], "outcome": "REJECTED_MATCH", "compact": True,
                "rule": "NAME_DISAGREES_NOTHING_SHARED",
                "model_posterior": round(1 / (1 + 2 ** (-log_odds)), 6)}
    features = [{"feature": "name", "level": level, "similarity": sim, "scores": name_features(a["name"], b["name"]),
                 "weight": round(math.log2(mu["name"][level][0] / mu["name"][level][1]), 4)}]
    excluded, shared = [], []
    shared_all = sorted(ids_a & ids_b)
    for u in shared_all:
        info = usage.get(u, {})
        gof = info.get("group_of", {})
        if info.get("pattern") == "SEQUENTIAL_POSSIBLE_REASSIGNMENT" and gof.get(a["unit"]) != gof.get(b["unit"]):
            excluded.append({"unit": u, "reason": "used by different name groups in different periods "
                                                  "(possible reassignment); not counted as agreement"})
        else:
            shared.append(u)
    ca, cb = _classes(tuple(a["identifiers"])), _classes(tuple(b["identifiers"]))
    groups = {k: sorted(set(shared) & ca[k]) for k in ca}
    if not org:
        for label in ("strong_identifier", "device", "ip_address"):
            m, u = mu[label]
            if groups[label]:
                state, w = "AGREE", _weight(True, m, u)
            elif ca[label] and cb[label]:
                state, w = "DISAGREE", _weight(False, m, u)
            else:
                state, w = "MISSING", 0.0  # one side has no identifier of this class: no evidence either way
            features.append({"feature": label, "agree": state == "AGREE", "state": state, "shared": groups[label],
                             "weight": round(w, 4)})
    total = sum(f["weight"] for f in features)
    prior = p["prior"]
    log_odds = math.log2(prior / (1 - prior)) + total
    posterior = 1 / (1 + 2 ** (-log_odds)) if log_odds > -1000 else 0.0
    strong, device, ip = bool(groups["strong_identifier"]), bool(groups["device"]), bool(groups["ip_address"])
    any_shared = bool(_classes(shared_all)["strong_identifier"] or _classes(shared_all)["device"]
                      or _classes(shared_all)["ip_address"])
    merge_at, review_at = p["merge_probability"], p["review_probability"]
    if org:
        if level == "EXACT":
            outcome, rule, why = ("HIGH_CONFIDENCE_CANDIDATE", "ORG_EXACT_NORMALIZED_NAME",
                                  "Organization names are identical after legal-suffix normalization.")
        elif level in p["policy"]["ORGANIZATION"]["review_levels"]:
            outcome, rule, why = ("AMBIGUOUS_MATCH", "ORG_SIMILAR_NAME",
                                  "Similar organization names; investigator review required.")
        else:
            outcome, rule, why = "REJECTED_MATCH", "ORG_NAME_DISAGREES", "Organization names differ."
    elif level == "DISAGREE" and sim < p["name_conflict_jw"] and any_shared:
        outcome, rule = "CONFLICTING_EVIDENCE", "SHARED_IDENTIFIER_DISAGREEING_NAMES"
        why = ("Identifiers are shared but the names disagree: recorded as a shared identifier, "
               "not as one identity.")
    elif posterior >= merge_at and (strong or (level == "EXACT" and device)) and level != "DISAGREE":
        outcome = "HIGH_CONFIDENCE_CANDIDATE"
        rule = "FS_POSTERIOR_WITH_STRONG_IDENTIFIER" if strong else "FS_EXACT_NAME_WITH_DEVICE"
        why = "High posterior with a shared strong identifier (or exact name with a shared device)."
    elif ip and not (strong or device) and level not in {"EXACT", "HIGH"}:
        outcome, rule = "INSUFFICIENT_EVIDENCE", "WEAK_IDENTIFIER_ONLY"
        why = "Only a network address is shared; an IP address alone never identifies a person."
    elif posterior >= review_at or level in {"EXACT", "HIGH"}:
        outcome, rule = "AMBIGUOUS_MATCH", "FS_REVIEW_BAND"
        why = ("Plausible match without a strong shared identifier (same-name-only, device- or IP-only, or "
               "moderate posterior): investigator review required.")
    elif level == "PARTIAL" and not (strong or device or ip):
        outcome, rule = "INSUFFICIENT_EVIDENCE", "PARTIAL_NAME_ONLY"
        why = "Only a partial name similarity; not enough evidence to propose a match."
    else:
        outcome, rule, why = "REJECTED_MATCH", "FS_BELOW_REVIEW_BAND", "Evidence does not support a match."
    conflicts = [f["feature"] for f in features if f.get("state") == "DISAGREE" or
                 (f["feature"] == "name" and f["level"] == "DISAGREE")]
    calibrated = round(calibrator.probability(posterior), 6) if calibrator is not None else None
    return {"pair": [a["unit"], b["unit"]], "outcome": outcome, "decision": LEGACY_DECISION[outcome], "rule": rule,
            "model_posterior": round(posterior, 6), "probability": round(posterior, 6),
            "probability_basis": "CALIBRATED" if calibrator is not None else "MODEL_POSTERIOR_UNCALIBRATED",
            "calibrated_probability": calibrated, "match_weight": round(total, 4), "features": features,
            "matching_attributes": [f["feature"] for f in features if f.get("agree") or
                                    (f["feature"] == "name" and f["level"] in {"EXACT", "HIGH", "PARTIAL"})],
            "conflicting_attributes": conflicts, "excluded_identifiers": excluded,
            "method": "FELLEGI_SUNTER(dfap.linkage formulation)" if not org else "ORGANIZATION_NAME_RULES",
            "explanation": why, "evidence_refs": [a["ref"], b["ref"]],
            "feature_digest": sha256_text(repr((level, sim, [(f["feature"], f.get("state"), f.get("shared"))
                                                            for f in features], excluded)))[:16]}


# ============================================================ 7. clustering
class _Clusters:
    """Union-find with cannot-link constraints checked at component level."""

    def __init__(self, units, cannot_link):
        self.parent = {u: u for u in units}
        self.members = {u: {u} for u in units}
        self.cannot = defaultdict(set)
        for a, b in cannot_link:
            self.cannot[a].add(b)
            self.cannot[b].add(a)

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def blocked(self, a, b):
        ra, rb = self.find(a), self.find(b)
        small, large = sorted((self.members[ra], self.members[rb]), key=len)
        return any(self.cannot[x] & large for x in small)

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.blocked(a, b):
            return False
        keep, drop = min(ra, rb), max(ra, rb)
        self.parent[drop] = keep
        self.members[keep] |= self.members.pop(drop)
        return True


def active_constraints(operations: list[dict]):
    """Replay investigator decisions; later decisions on the same pair supersede earlier ones.

    MERGE / ACCEPT -> must-link; SPLIT / REJECT -> cannot-link; UNDO cancels its target.
    """
    undone = {op["target_operation_id"] for op in operations if op["kind"] == "UNDO"}
    applied, pair_state = [], {}
    for op in sorted(operations, key=lambda o: (o["at"], o["operation_id"])):
        if op["kind"] == "UNDO" or op["operation_id"] in undone:
            continue
        applied.append(op["operation_id"])
        if op["kind"] in {"MERGE", "ACCEPT"}:
            units = sorted(op["payload"]["units"])
            for i, a in enumerate(units):
                for b in units[i + 1:]:
                    pair_state[(a, b)] = ("MUST", op["operation_id"])
        elif op["kind"] in {"SPLIT", "REJECT"}:
            moved = sorted(op["payload"].get("moved") or op["payload"].get("units_a") or [])
            remaining = sorted(op["payload"].get("remaining") or op["payload"].get("units_b") or [])
            for a in moved:
                for b in remaining:
                    pair_state[tuple(sorted((a, b)))] = ("CANNOT", op["operation_id"])
            if op["kind"] == "SPLIT":
                for i, a in enumerate(moved):
                    for b in moved[i + 1:]:
                        pair_state[(a, b)] = ("MUST", op["operation_id"])
    must = sorted((pair, opid) for pair, (kind, opid) in pair_state.items() if kind == "MUST")
    cannot = sorted(pair for pair, (kind, _) in pair_state.items() if kind == "CANNOT")
    return must, cannot, applied, sorted(undone)


def _cluster_conflict(clusters, parties, conflict_partners, a, b, p):
    """Refuse to merge two clusters if any cross pair conflicts (no unchecked transitive merges).

    Checks every cross pair of *distinct names* and every recorded conflicting-evidence pair, so the
    cost depends on name variety, not on how many records a party has.
    """
    ra, rb = clusters.find(a), clusters.find(b)
    left = [u for u in clusters.members[ra] if u in parties]
    right_set = {u for u in clusters.members[rb] if u in parties}
    for x in left:
        hit = conflict_partners.get(x, set()) & right_set
        if hit:
            return f"{x} vs {min(hit)}: conflicting evidence"
    org = parties[a]["entity_type"] == "ORGANIZATION"
    left_names = sorted({parties[u]["name"] for u in left})
    right_names = sorted({parties[u]["name"] for u in right_set})
    if len(left_names) * len(right_names) > 250_000:
        return "too many distinct names to verify consistency"
    for x in left_names:
        for y in right_names:
            sim, level = name_similarity(x, y, org)
            if level == "DISAGREE" and (sim < p["name_conflict_jw"] or (_full_name(x) and _full_name(y))):
                return f"names disagree: {x!r} vs {y!r}"
    return None


def _full_name(name: str) -> bool:
    tokens = fold(name).split()
    return len(tokens) > 1 and all(len(t) > 1 for t in tokens)


# ============================================================ resolve
def resolve(case_id: str, records: list[dict], operations: list[dict] | None = None,
            parameters: dict | None = None, *, previous: dict | None = None, run_version: int | None = None,
            external_must: list | None = None, external_conflicts: list | None = None, calibrator=None,
            should_stop=None, progress=None, review_actions: list | None = None) -> dict:
    p = {**DEFAULT_PARAMETERS, **(parameters or {})}
    actions = list(review_actions or [])
    operations = list(operations or []) + [
        {"operation_id": a["action_id"], "kind": a["kind"], "payload": a["payload"], "at": a["at"],
         "target_operation_id": None} for a in actions if a["kind"] in {"ACCEPT", "REJECT"}]
    limitations = []
    stop = should_stop or (lambda: None)
    report = progress or (lambda f, n: None)
    records = sorted(records, key=lambda r: r["record_id"])
    identifiers, parties = build_units(case_id, records)
    units = sorted(identifiers) + sorted(parties)
    must, cannot, applied_ops, undone_ops = active_constraints(operations)
    for item in external_must or []:  # e.g. identifier variants an investigator confirmed in fusion review
        must.append((tuple(sorted(item["units"])), item["source"]))
    known = set(units)
    stale = [opid for (a, b), opid in must if a not in known or b not in known]
    must = [((a, b), opid) for (a, b), opid in must if a in known and b in known]
    cannot = [(a, b) for a, b in cannot if a in known and b in known]
    if stale:
        limitations.append(f"{len(set(stale))} operation(s) reference units no longer present; ignored.")
    usage = identifier_usage(parties, p)
    digests = _mention_digests(parties, usage)
    report(0.1, "identifier usage analysed")

    # Identical mentions (same normalized name and the same identifier set containing a strong identifier or
    # a device) are one party by a deterministic rule; only one representative enters pairwise scoring.
    # Mentions under investigator constraints are never collapsed.
    constrained = {u for pair, _ in must for u in pair} | {u for pair in cannot for u in pair}
    signature_groups = defaultdict(list)
    for mid in sorted(parties):
        m = parties[mid]
        cls = _classes(tuple(m["identifiers"]))
        if m["entity_type"] == "PERSON" and (cls["strong_identifier"] or cls["device"]) and mid not in constrained:
            signature_groups[(normalize_name(m["name"]), tuple(m["identifiers"]))].append(mid)
    collapsed = {x: g[0] for g in signature_groups.values() if len(g) > 1 for x in g[1:]}
    matching = {u: m for u, m in parties.items() if u not in collapsed}

    # 3. candidates; incremental: only pairs touching changed mentions are re-scored
    reuse, dirty, reused_rejections = {}, None, {}
    if previous and previous.get("er_version") == ER_VERSION \
            and canonical_json(previous.get("parameters")) == canonical_json(p) \
            and calibrator is None and previous.get("calibration", {}).get("method") == "UNCALIBRATED":
        old = previous.get("mention_digests", {})
        dirty = {u for u, d in digests.items() if old.get(u) != d}
        for d in previous.get("pair_decisions", []):
            a, b = d["pair"]
            if a in matching and b in matching and a not in dirty and b not in dirty:
                fresh = {k: v for k, v in d.items() if k not in {"algorithm_outcome", "reviewed_by_operation"}}
                if "algorithm_outcome" in d:
                    fresh.update(outcome=d["algorithm_outcome"], decision=LEGACY_DECISION[d["algorithm_outcome"]],
                                 rule=d.get("algorithm_rule", d["rule"]),
                                 explanation=d.get("algorithm_explanation", d["explanation"]))
                reuse[pair_key(a, b)] = fresh
        for a, b, posterior in previous.get("rejected_pairs", []):
            if a in matching and b in matching and a not in dirty and b not in dirty:
                reused_rejections[pair_key(a, b)] = posterior
    blocking_cfg = {**DEFAULT_BLOCKING, "max_block_size": p["max_block_size"], **(p.get("blocking") or {})}
    candidates = generate_candidates(matching, blocking_cfg, dirty=dirty, should_stop=stop)
    report(0.3, "candidates generated")
    for item in candidates["exclusions"]:
        limitations.append(item["explanation"])
    scored: dict[str, dict] = {}
    rejected: dict[str, float] = {}
    total = len(candidates["pairs"]) or 1
    ordered = sorted(candidates["pairs"].items())
    workers = int(p.get("workers") or 1)
    if workers > 1 and len(ordered) >= int(p.get("parallel_min_pairs", 50_000)):
        results = _score_parallel(ordered, parties, p, usage, calibrator, workers, stop, report)
    else:
        results = []
        for i, ((a, b), keys) in enumerate(ordered):
            if i % 2000 == 0:
                stop()
                report(0.3 + 0.5 * i / total, "scoring candidate pairs")
            if parties[a]["entity_type"] != parties[b]["entity_type"]:
                continue
            results.append((a, b, keys, score_pair(parties[a], parties[b], p, usage, calibrator)))
    for a, b, keys, decision in results:
        if decision.get("compact"):
            rejected[pair_key(a, b)] = decision["model_posterior"]
            continue
        decision["blocking_keys"] = keys
        scored[pair_key(a, b)] = decision
    for key, d in reuse.items():
        scored.setdefault(key, d)
    for key, posterior in reused_rejections.items():
        if key not in scored:
            rejected.setdefault(key, posterior)
    stats = dict(candidates["stats"], rescored=len(candidates["pairs"]), reused=len(reuse) + len(reused_rejections),
                 compact_rejections=len(rejected), collapsed_mentions=len(collapsed))

    # reviewed pairs keep the investigator's outcome; the algorithm's view is kept beside it
    must_pairs = {pair_key(*pair): opid for pair, opid in must}
    cannot_pairs = {pair_key(a, b) for a, b in cannot}
    for key in list(rejected):
        if key in must_pairs:
            a, b = key.split("|")
            if a in parties and b in parties:
                scored[key] = _full_decision(parties[a], parties[b], p, usage, calibrator)
                del rejected[key]
    for key, d in scored.items():
        if key in must_pairs or key in cannot_pairs:
            d.update(algorithm_outcome=d["outcome"], algorithm_rule=d["rule"],
                     algorithm_explanation=d["explanation"], rule="INVESTIGATOR_DECISION")
            if key in must_pairs:
                d.update(outcome="VERIFIED_ASSOCIATION", decision="MERGE", reviewed_by_operation=must_pairs[key],
                         explanation="Accepted or merged by an investigator.")
            else:
                d.update(outcome="REJECTED_MATCH", decision="NO_MATCH",
                         explanation="Rejected or split apart by an investigator.")

    # 7. clustering
    clusters = _Clusters(units, cannot)
    review, constraint_conflicts, transitive = [], [], []
    for (a, b), opid in must:
        if not clusters.union(a, b):
            constraint_conflicts.append({"kind": "CONSTRAINT_CONFLICT", "units": [a, b], "operation_id": opid,
                                         "explanation": "A merge conflicts with a later split; not applied."})
    for member, representative in sorted(collapsed.items()):
        clusters.union(member, representative)
    conflict_partners = defaultdict(set)
    for d in scored.values():
        if d["outcome"] == "CONFLICTING_EVIDENCE":
            a, b = d["pair"]
            conflict_partners[a].add(b)
            conflict_partners[b].add(a)
    decisions = sorted(scored.values(), key=lambda d: (-d["model_posterior"], d["pair"]))
    for d in decisions:
        if d["outcome"] != "HIGH_CONFIDENCE_CANDIDATE":
            continue
        a, b = d["pair"]
        if clusters.find(a) == clusters.find(b):
            continue
        conflict = _cluster_conflict(clusters, parties, conflict_partners, a, b, p)
        if conflict or clusters.blocked(a, b):
            d.update(algorithm_outcome=d["outcome"], algorithm_rule=d["rule"], algorithm_explanation=d["explanation"],
                     outcome="AMBIGUOUS_MATCH", decision="REVIEW", rule="TRANSITIVE_CONSISTENCY_CHECK",
                     explanation=("Would merge entities whose members' names conflict, or that an investigator "
                                  "split apart; held for review instead of merging transitively "
                                  f"({conflict or 'cannot-link constraint'})."))
            transitive.append({"pair": d["pair"], "reason": conflict or "cannot-link constraint"})
            continue
        clusters.union(a, b)
    report(0.85, "clusters formed")

    # identifier variants that may be the same identifier (never auto-merged)
    by_digits = defaultdict(list)
    for unit, item in identifiers.items():
        if item["identifier_type"] == "PHONE":
            digits = re.sub(r"\D", "", item["value"])
            if len(digits) >= 10:
                by_digits[digits[-10:]].append(unit)
    for digits, group in sorted(by_digits.items()):
        group = sorted(group)
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if clusters.find(a) == clusters.find(b):
                    continue
                both_cc = identifiers[a]["value"].startswith("+") and identifiers[b]["value"].startswith("+")
                if not both_cc:
                    review.append({"kind": "POSSIBLE_SAME_IDENTIFIER", "units": [a, b],
                                   "explanation": "Same last ten digits; one value lacks a country code.",
                                   "probability": None, "outcome": "AMBIGUOUS_MATCH"})

    # 8. entities, stable ids, lineage
    member_lists = defaultdict(list)
    for unit in units:
        member_lists[clusters.find(unit)].append(unit)
    member_lists = {root: sorted(m) for root, m in member_lists.items()}
    ids = _stable_ids(case_id, member_lists, parties, identifiers, previous)
    assignment = {u: ids[root] for root, members in member_lists.items() for u in members}
    person_of_identifier = defaultdict(set)
    for root, members in member_lists.items():
        for u in members:
            if u in parties:
                for ident in parties[u]["identifiers"]:
                    person_of_identifier[ident].add(ids[root])
    links_by_entity = defaultdict(list)
    for d in scored.values():
        if d["outcome"] == "HIGH_CONFIDENCE_CANDIDATE" and assignment[d["pair"][0]] == assignment[d["pair"][1]]:
            links_by_entity[assignment[d["pair"][0]]].append(d)
    collapsed_by_entity = defaultdict(int)
    for member in collapsed:
        collapsed_by_entity[assignment[member]] += 1
    corrections = _corrections(actions, assignment)
    disputes = _disputes(actions, assignment)
    entities = []
    for root, members in sorted(member_lists.items(), key=lambda kv: ids[kv[0]]):
        eid = ids[root]
        party_members = [u for u in members if u in parties]
        if party_members:
            entities.append(_party_profile(eid, party_members, parties, links_by_entity.get(eid, []), assignment,
                                           person_of_identifier, must, p, corrections.get(eid), disputes.get(eid),
                                           collapsed_by_entity.get(eid, 0)))
        else:
            entities.append(_identifier_profile(eid, members, identifiers, person_of_identifier, must, usage))
    _versioning(entities, previous, run_version)

    # review queue: one item per (kind, entity pair); every supporting mention pair is listed
    for d in decisions:
        a, b = d["pair"]
        if assignment[a] == assignment[b]:
            continue
        base = {"units": [a, b], "entity_ids": [assignment[a], assignment[b]], "probability": d["model_posterior"],
                "model_posterior": d["model_posterior"], "features": d["features"], "explanation": d["explanation"],
                "outcome": d["outcome"], "feature_digest": d["feature_digest"]}
        if d["outcome"] == "AMBIGUOUS_MATCH":
            review.append({"kind": "POSSIBLE_MATCH", **base})
        elif d["outcome"] == "CONFLICTING_EVIDENCE":
            strong = bool(_classes(set(parties[a]["identifiers"]) & set(parties[b]["identifiers"]))
                          ["strong_identifier"])
            review.append({"kind": "SHARED_IDENTIFIER_CONFLICT" if strong else "SHARED_INFRASTRUCTURE",
                           "blocking": strong, **base})
    review.extend(constraint_conflicts)
    for item in review:
        item.setdefault("entity_ids", [assignment[u] for u in item["units"]])
    grouped = {}
    for item in sorted(review, key=lambda r: (-(r.get("probability") or 0), r["units"])):
        key = (item["kind"], tuple(sorted(set(item["entity_ids"]))))
        if key in grouped:
            grouped[key]["supporting_pairs"].append(item["units"])
            continue
        grouped[key] = {**item, "entity_ids": sorted(set(item["entity_ids"])), "supporting_pairs": [item["units"]]}
    review = list(grouped.values())
    for item in review:
        item["review_id"] = f"ERR-{_uid(case_id, item['kind'], *item['entity_ids'])}"
    review.sort(key=lambda r: r["review_id"])

    shared = []
    for ident, owners in sorted(person_of_identifier.items()):
        if len(owners) > 1:
            shared.append({"identifier": ident, "identifier_entity_id": assignment.get(ident),
                           "entity_ids": sorted(owners), "interpretation": "SHARED_IDENTIFIER_NOT_SHARED_IDENTITY",
                           "usage_pattern": usage.get(ident, {}).get("pattern"),
                           "periods": usage.get(ident, {}).get("periods", []),
                           "identifier_class": ("STRONG" if unit_type(ident) in STRONG else
                                                "DEVICE" if unit_type(ident) in DEVICE else "NETWORK")})
    conflicts = _conflicts(entities, shared, transitive, constraint_conflicts, external_conflicts or [], assignment,
                           decisions)
    relationships = _relationships(entities, scored, assignment, must, disputes)
    counts, outcome_counts = defaultdict(int), defaultdict(int)
    for e in entities:
        counts[e["entity_type"]] += 1
    for d in decisions:
        outcome_counts[d["outcome"]] += 1
    record_digest = sha256_text("\n".join(f"{r['record_id']}:{r['provenance']['row_sha256']}" for r in records
                                          if r["case_id"] == case_id and not r["quality"].get("duplicate_of")))
    candidate_entities = [{"candidate_entity_id": f"CND-{_uid(case_id, *item['entity_ids'])}",
                           "would_merge": item["entity_ids"], "review_id": item["review_id"],
                           "status": "CANDIDATE_NOT_RESOLVED"} for item in review if item["kind"] == "POSSIBLE_MATCH"]
    evidence_requests = [{"action_id": a["action_id"], "entity_ids": a["payload"].get("entity_ids", []),
                          "description": a["reason"], "requested_by": a["reviewer"], "at": a["at"],
                          "gap": a["payload"].get("gap")} for a in actions if a["kind"] == "REQUEST_EVIDENCE"]
    report(1.0, "entities assembled")
    return {
        "er_version": ER_VERSION, "decision_policy_version": DECISION_POLICY_VERSION, "case_id": case_id,
        "parameters": p,
        "input": {"record_digest": record_digest,
                  "operations_digest": sha256_text(canonical_json(sorted(o["operation_id"] for o in operations)
                                                                  + sorted(a["action_id"] for a in actions))),
                  "records": sum(1 for r in records if r["case_id"] == case_id
                                 and not r["quality"].get("duplicate_of")),
                  "party_mentions": len(parties), "identifier_units": len(identifiers)},
        "entities": entities, "assignments": dict(sorted(assignment.items())),
        "pair_decisions": sorted(decisions, key=lambda d: d["pair"]), "review_queue": review,
        "rejected_pairs": [[*k.split("|"), v] for k, v in sorted(rejected.items())],
        "collapsed_mentions": dict(sorted(collapsed.items())),  # member -> representative (identical signature)
        "shared_identifiers": shared,
        "identifier_usage": {u: {k: v for k, v in info.items() if k != "group_of"}
                             for u, info in usage.items() if info["groups"] > 1},
        "candidate_entities": candidate_entities, "relationships": relationships, "conflicts": conflicts,
        "evidence_requests": evidence_requests, "mention_digests": digests,
        "candidate_generation": {**stats, "exclusions": candidates["exclusions"]},
        "operations": {"applied": applied_ops, "undone": undone_ops},
        "summary": {"entities": len(entities), "by_type": dict(sorted(counts.items())),
                    "pairs_evaluated": len(decisions), "auto_merges": outcome_counts["HIGH_CONFIDENCE_CANDIDATE"],
                    "outcomes": dict(sorted(outcome_counts.items())), "review_items": len(review),
                    "shared_identifiers": len(shared), "conflicts": len(conflicts),
                    "incremental": dirty is not None, "rescored_pairs": stats["rescored"],
                    "collapsed_mentions": len(collapsed),
                    "reused_pairs": stats["reused"]},
        "calibration": calibrator.describe() if calibrator is not None else {"method": "UNCALIBRATED"},
        "limitations": sorted(set(limitations)) + [
            "model_posterior uses documented, not data-fitted, m/u parameters; it is not a calibrated probability "
            "unless a calibration is reported. See docs/testing/M05_BENCHMARK_REPORT.md for measured precision, "
            "recall and false merge rate on labeled synthetic data.",
            "An entity profile groups source mentions; it does not establish a real-world identity."],
    }


_PARALLEL_STATE = {}


def _score_chunk(bounds):
    start, end = bounds
    st = _PARALLEL_STATE
    out = []
    for (a, b), keys in st["ordered"][start:end]:
        if st["parties"][a]["entity_type"] == st["parties"][b]["entity_type"]:
            out.append((a, b, keys, score_pair(st["parties"][a], st["parties"][b], st["p"], st["usage"],
                                               st["calibrator"])))
    return out


def _score_parallel(ordered, parties, p, usage, calibrator, workers, stop, report):
    """Bounded multi-process scoring (fork; Linux). Chunks are merged in order, so output is identical to serial."""
    import multiprocessing

    _PARALLEL_STATE.update(ordered=ordered, parties=parties, p=p, usage=usage, calibrator=calibrator)
    size = max(5_000, len(ordered) // (workers * 8))
    bounds = [(i, min(i + size, len(ordered))) for i in range(0, len(ordered), size)]
    results = []
    try:
        with multiprocessing.get_context("fork").Pool(min(workers, 16)) as pool:
            for n, chunk in enumerate(pool.imap(_score_chunk, bounds)):
                stop()
                report(0.3 + 0.5 * (n + 1) / len(bounds), "scoring candidate pairs (parallel)")
                results.extend(chunk)
    finally:
        _PARALLEL_STATE.clear()
    return results


def _full_decision(a, b, p, usage, calibrator):
    """Full feature-level decision for a pair the fast path would reject (used when a reviewer linked it)."""
    d = score_pair(a, b, p, usage, calibrator)
    if not d.get("compact"):
        return d
    sim, level = name_similarity(a["name"], b["name"], a["entity_type"] == "ORGANIZATION")
    return {"pair": d["pair"], "outcome": "REJECTED_MATCH", "decision": "NO_MATCH", "rule": d["rule"],
            "model_posterior": d["model_posterior"], "probability": d["model_posterior"],
            "probability_basis": "MODEL_POSTERIOR_UNCALIBRATED", "calibrated_probability": None, "match_weight": None,
            "features": [{"feature": "name", "level": level, "similarity": sim,
                          "scores": name_features(a["name"], b["name"])}],
            "matching_attributes": [], "conflicting_attributes": ["name"], "excluded_identifiers": [],
            "method": "FELLEGI_SUNTER(dfap.linkage formulation)", "explanation": "Names disagree and nothing is shared.",
            "evidence_refs": [a["ref"], b["ref"]], "feature_digest": "compact"}


def _mention_digests(parties, usage):
    """Change detector for incremental resolution: a mention is dirty if its data or identifier usage changed."""
    out = {}
    for mid, m in parties.items():
        ctx = [[u, usage.get(u, {}).get("pattern"), usage.get(u, {}).get("group_of", {}).get(mid)]
               for u in m["identifiers"]]
        out[mid] = sha256_text(canonical_json([m["name"], m["identifiers"], m["occurred_at"], ctx]))[:20]
    return out


def _stable_ids(case_id, member_lists, parties, identifiers, previous):
    """Keep an entity's id when it continues a previous entity (it holds most of that entity's members)."""
    prev_assign = (previous or {}).get("assignments", {})
    prev_sizes = defaultdict(int)
    for eid in prev_assign.values():
        prev_sizes[eid] += 1
    ids, taken = {}, set()
    for root, members in sorted(member_lists.items(), key=lambda kv: (-len(kv[1]), kv[1][0])):
        first_party = next((u for u in members if u in parties), None)
        kind = parties[first_party]["entity_type"] if first_party else identifiers[members[0]]["entity_type"]
        votes = defaultdict(int)
        for u in members:
            if u in prev_assign:
                votes[prev_assign[u]] += 1
        chosen = None
        for eid, n in sorted(votes.items(), key=lambda kv: (-kv[1], kv[0])):
            if eid not in taken and n * 2 > prev_sizes[eid]:
                chosen = eid
                break
        new_id = chosen or entity_id(case_id, kind, members[0])
        if new_id in taken:
            new_id = f"ENT-{_uid(case_id, 'entity', kind, *members)}"
        ids[root] = new_id
        taken.add(new_id)
    return ids


def _versioning(entities, previous, run_version):
    prev = {e["entity_id"]: e for e in (previous or {}).get("entities", [])}
    prev_assign = (previous or {}).get("assignments", {})
    for e in entities:
        members = e.get("mention_ids") or e.get("units")
        digest = sha256_text(canonical_json([members, e.get("canonical_name") or e.get("canonical_value"),
                                             e["status"], e.get("verification_status")]))[:20]
        old = prev.get(e["entity_id"])
        predecessors = sorted({prev_assign[u] for u in members if u in prev_assign})
        if old is None:
            e["entity_version"], e["created_in_run"], e["modified_in_run"] = 1, run_version, run_version
            change = "MERGED" if len(predecessors) > 1 else ("SPLIT_OR_RENAMED" if predecessors else "CREATED")
        else:
            changed = old.get("content_digest") != digest
            e["entity_version"] = old.get("entity_version", 1) + (1 if changed else 0)
            e["created_in_run"] = old.get("created_in_run", run_version)
            e["modified_in_run"] = run_version if changed else old.get("modified_in_run", run_version)
            change = ("MERGED" if len(predecessors) > 1 else "UPDATED") if changed else "UNCHANGED"
        e["lineage"] = {"change": change, "predecessors": predecessors}
        e["content_digest"] = digest


def _corrections(actions, assignment):
    out = defaultdict(dict)
    for a in sorted(actions, key=lambda x: (x["at"], x["action_id"])):
        if a["kind"] == "CORRECT_ATTRIBUTE" and a["payload"].get("anchor_unit") in assignment:
            out[assignment[a["payload"]["anchor_unit"]]][a["payload"]["attribute"]] = {
                "value": a["payload"]["value"], "action_id": a["action_id"], "reviewer": a["reviewer"]}
    return out


def _disputes(actions, assignment):
    out = defaultdict(list)
    for a in sorted(actions, key=lambda x: (x["at"], x["action_id"])):
        if a["kind"] != "DISPUTE":
            continue
        targets = sorted({assignment[u] for u in a["payload"].get("units", []) if u in assignment})
        for eid in targets:
            out[eid].append({"action_id": a["action_id"], "reason": a["reason"], "reviewer": a["reviewer"],
                             "units": a["payload"]["units"]})
    return out


def _canonical_name(mentions, correction):
    """Documented rule: investigator correction > most frequent > full form > source reliability > longest."""
    if correction and "canonical_name" in correction:
        return correction["canonical_name"]["value"], "INVESTIGATOR_CORRECTION"
    names = defaultdict(lambda: {"count": 0, "reliability": 0})
    for m in mentions:
        entry = names[m["name"]]
        entry["count"] += 1
        entry["reliability"] = max(entry["reliability"], SOURCE_RELIABILITY.get(m["domain"], 0))

    def key(item):
        name, info = item
        full = all(len(t) > 1 for t in fold(name).split())
        return (-info["count"], not full, -info["reliability"], -len(name), name)

    return sorted(names.items(), key=key)[0][0], "MOST_FREQUENT_FULL_FORM_THEN_SOURCE_RELIABILITY"


def _party_profile(eid, members, parties, entity_links, assignment, person_of_identifier, must, p,
                   correction=None, disputes=None, collapsed=0):
    mentions = [parties[u] for u in members]
    names = defaultdict(int)
    for m in mentions:
        names[m["name"]] += 1
    canonical, rule = _canonical_name(mentions, correction)
    linked = sorted({i for m in mentions for i in m["identifiers"]})
    member_set = set(members)
    links = [{"pair": d["pair"], "method": d["method"], "rule": d["rule"], "probability": d["model_posterior"],
              "model_posterior": d["model_posterior"], "probability_basis": d["probability_basis"],
              "features": d["features"]} for d in sorted(entity_links, key=lambda d: d["pair"])[:2000]]
    manual = [{"pair": list(pair), "method": "INVESTIGATOR_MERGE", "operation_id": opid}
              for pair, opid in must if pair[0] in member_set and pair[1] in member_set]
    contradictions = []
    first_by_name = {}
    for m in mentions:
        first_by_name.setdefault(m["name"], m)
    distinct = sorted(first_by_name)[:300]
    for i, a in enumerate(distinct):
        for b in distinct[i + 1:]:
            sim, level = name_similarity(a, b, mentions[0]["entity_type"] == "ORGANIZATION")
            if level == "DISAGREE" and sim < p["name_conflict_jw"]:
                contradictions.append({"mentions": [first_by_name[a]["unit"], first_by_name[b]["unit"]],
                                       "names": [a, b], "similarity": sim,
                                       "note": "Kept together only by investigator decision."})
    times = [m["occurred_at"] for m in mentions if m["occurred_at"]]
    posteriors = [l["model_posterior"] for l in links]
    identifier_values = defaultdict(lambda: defaultdict(int))
    for m in mentions:
        for i in m["identifiers"]:
            identifier_values[unit_type(i)][i.split(":", 2)[2]] += 1
    verification = "DISPUTED" if disputes else ("INVESTIGATOR_VERIFIED" if manual else "UNVERIFIED")
    status = "CONTRADICTED" if contradictions else ("RESOLVED" if len(members) > 1 else "SINGLE_MENTION")
    return {
        "entity_id": eid, "case_id": mentions[0]["ref"]["case_id"], "entity_type": mentions[0]["entity_type"],
        "canonical_name": canonical,
        "canonical_attributes": {"name": canonical, "name_rule": rule,
                                 "identifiers": {t: sorted(v, key=lambda x: (-v[x], x))[0]
                                                 for t, v in sorted(identifier_values.items())}},
        "alternative_attributes": {"names": sorted(n for n in names if n != canonical),
                                   "identifiers": {t: sorted(v) for t, v in sorted(identifier_values.items())}},
        "name_variants": dict(sorted(names.items())), "mention_ids": members,
        "mentions": [{"mention_id": m["unit"], "name": m["name"], "role": m["role"], "domain": m["domain"],
                      "occurred_at": m["occurred_at"], **m["ref"]} for m in mentions],
        "identifiers": [{"unit": i, "entity_id": assignment.get(i),
                         "shared_with": sorted(person_of_identifier[i] - {eid})} for i in linked],
        "evidence_ids": sorted({m["ref"]["evidence_id"] for m in mentions}),
        "domains": sorted({m["domain"] for m in mentions}),
        "first_seen": min(times) if times else None, "last_seen": max(times) if times else None,
        "match_links": links + manual + ([{"method": "IDENTICAL_MENTION_SIGNATURE",
                                            "rule": "IDENTICAL_NAME_AND_IDENTIFIERS", "collapsed_mentions": collapsed}]
                                          if collapsed else []),
        "confidence": {"method": "MIN_LINK_POSTERIOR" if links else ("INVESTIGATOR" if manual else (
            "IDENTICAL_MENTION_SIGNATURE" if collapsed else "SINGLE_MENTION")),
                       "min_link_probability": min(posteriors) if posteriors else None,
                       "basis": "MODEL_POSTERIOR_UNCALIBRATED" if links else None},
        "contradictions": contradictions, "disputes": disputes or [],
        "status": status, "resolution_status": status, "verification_status": verification,
    }


def _identifier_profile(eid, members, identifiers, person_of_identifier, must, usage):
    items = [identifiers[u] for u in members]
    variants = defaultdict(int)
    for item in items:
        for raw, count in item["raw_variants"].items():
            variants[raw] += count
    times = [t for item in items for t in (item["first_seen"], item["last_seen"]) if t]
    owners = sorted({e for u in members for e in person_of_identifier.get(u, ())})
    manual = [{"pair": list(pair), "method": "INVESTIGATOR_MERGE", "operation_id": opid}
              for pair, opid in must if pair[0] in members and pair[1] in members]
    patterns = sorted({usage[u]["pattern"] for u in members if u in usage and usage[u]["groups"] > 1})
    status = "SHARED_IDENTIFIER" if len(owners) > 1 else "RESOLVED"
    return {
        "entity_id": eid, "case_id": items[0]["refs"][0]["case_id"], "entity_type": items[0]["entity_type"],
        "identifier_type": items[0]["identifier_type"],
        "canonical_value": items[0]["value"], "units": members, "values": sorted({i["value"] for i in items}),
        "canonical_attributes": {"value": items[0]["value"], "value_rule": "NORMALIZED_VALUE_OF_FIRST_UNIT"},
        "alternative_attributes": {"values": sorted({i["value"] for i in items}), "raw_variants": sorted(variants)},
        "raw_variants": dict(sorted(variants.items())),
        "normalization_statuses": sorted({s for i in items for s in i["statuses"]}),
        "duplicate_records": sum(variants.values()) - 1 if sum(variants.values()) > 1 else 0,
        "source_refs": [r for item in items for r in item["refs"]],
        "evidence_ids": sorted({r["evidence_id"] for item in items for r in item["refs"]}),
        "domains": sorted({d for item in items for d in item["domains"]}),
        "first_seen": min(times) if times else None, "last_seen": max(times) if times else None,
        "linked_party_entities": owners, "shared": len(owners) > 1, "usage_patterns": patterns,
        "ownership": "NOT_ESTABLISHED",
        "match_links": [{"method": "EXACT_NORMALIZED_IDENTIFIER", "raw_variants": len(variants)}] + manual,
        "confidence": {"method": "EXACT_NORMALIZED_IDENTIFIER" if not manual else "INVESTIGATOR"},
        "status": status, "resolution_status": status,
        "verification_status": "INVESTIGATOR_VERIFIED" if manual else "UNVERIFIED",
    }


def _conflicts(entities, shared, transitive, constraint_conflicts, external, assignment, decisions):
    out = []
    for e in entities:
        if e.get("contradictions"):
            out.append({"kind": "INCOMPATIBLE_ATTRIBUTES", "entity_ids": [e["entity_id"]],
                        "detail": f"{len(e['contradictions'])} disagreeing name pair(s) inside one entity"})
        for d in e.get("disputes", []):
            out.append({"kind": "DISPUTED_ASSOCIATION", "entity_ids": [e["entity_id"]], "detail": d["reason"][:300],
                        "action_id": d["action_id"]})
        posts = [l["model_posterior"] for l in e.get("match_links", []) if l.get("model_posterior") is not None]
        if posts and min(posts) < 0.99 and len(e.get("mention_ids", [])) > 2:
            out.append({"kind": "POTENTIAL_INCORRECT_MERGE", "entity_ids": [e["entity_id"]],
                        "detail": "entity is held together by a link with model posterior below 0.99"})
    for s in shared:
        sequential = s["usage_pattern"] == "SEQUENTIAL_POSSIBLE_REASSIGNMENT"
        out.append({"kind": "REASSIGNED_IDENTIFIER" if sequential else "SHARED_IDENTIFIER",
                    "entity_ids": s["entity_ids"], "identifier": s["identifier"], "periods": s.get("periods", []),
                    "detail": f"{s['identifier_class']} identifier used by {len(s['entity_ids'])} entities "
                              f"({s['usage_pattern']})"})
        out.append({"kind": "CONFLICTING_OWNERSHIP", "entity_ids": s["entity_ids"], "identifier": s["identifier"],
                    "detail": "different named users of one identifier; ownership is not established"})
        if sequential:
            out.append({"kind": "CONTRADICTORY_TIMESTAMPS", "entity_ids": s["entity_ids"],
                        "identifier": s["identifier"], "periods": s.get("periods", []),
                        "detail": "non-overlapping usage periods by different names"})
    for t in transitive:
        out.append({"kind": "TRANSITIVE_MERGE_REFUSED", "entity_ids": sorted({assignment[u] for u in t["pair"]}),
                    "detail": t["reason"]})
    for c in constraint_conflicts:
        out.append({"kind": "CONSTRAINT_CONFLICT", "entity_ids": sorted({assignment[u] for u in c["units"]}),
                    "detail": c["explanation"]})
    for x in external:
        ents = sorted({assignment[u] for u in x["units"] if u in assignment})
        if ents:
            out.append({"kind": x["kind"], "entity_ids": ents, "detail": x["detail"], "source": x.get("source")})
    dup = defaultdict(list)
    for e in entities:
        if e["entity_type"] == "PERSON":
            dup[fold(e["canonical_name"])].append(e["entity_id"])
    for name, ids in sorted(dup.items()):
        if len(ids) > 1:
            out.append({"kind": "DUPLICATE_PROFILE_CANDIDATES", "entity_ids": sorted(ids),
                        "detail": "several person entities share a canonical name; not merged without evidence"})
    weak = defaultdict(int)
    for d in decisions:
        if d["outcome"] == "INSUFFICIENT_EVIDENCE":
            weak[tuple(sorted({assignment[u] for u in d["pair"]}))] += 1
    for ents, n in sorted(weak.items())[:500]:
        if len(ents) == 2:
            out.append({"kind": "WEAK_EVIDENCE_ONLY", "entity_ids": list(ents),
                        "detail": f"{n} candidate pair(s) supported only by weak evidence"})
    for c in out:
        c["conflict_id"] = "ERC-" + _uid(c["kind"], *c["entity_ids"], c.get("identifier") or "",
                                         str(c.get("detail"))[:80])
    return sorted(out, key=lambda c: c["conflict_id"])


def _relationships(entities, scored, assignment, must, disputes):
    """Separate layers: observed attributions, inferred links, verified links, disputed associations."""
    observed, inferred, verified, disputed = [], [], [], []
    for e in entities:
        if e["entity_type"] != "PERSON":
            continue
        for ident in e.get("identifiers", []):
            observed.append({"kind": "USES_IDENTIFIER", "source": e["entity_id"], "target": ident["entity_id"],
                             "status": "OBSERVED_IN_SOURCE", "identifier": ident["unit"],
                             "shared": bool(ident["shared_with"])})
    for d in scored.values():
        a, b = d["pair"]
        if d["outcome"] == "HIGH_CONFIDENCE_CANDIDATE" and assignment.get(a) == assignment.get(b):
            inferred.append({"kind": "SAME_ENTITY_LINK", "pair": d["pair"], "entity_id": assignment[a],
                             "rule": d["rule"], "model_posterior": d["model_posterior"], "status": "INFERRED"})
    for (a, b), opid in must:
        verified.append({"kind": "SAME_ENTITY_LINK", "pair": [a, b], "entity_id": assignment.get(a),
                         "operation_id": opid,
                         "status": "VERIFIED_IN_FUSION_REVIEW" if str(opid).startswith("FUSION:")
                         else "VERIFIED_BY_INVESTIGATOR"})
    for eid, items in sorted(disputes.items()):
        for item in items:
            disputed.append({"kind": "DISPUTED_ASSOCIATION", "entity_id": eid, "units": item["units"],
                             "action_id": item["action_id"], "reason": item["reason"][:300], "status": "DISPUTED"})
    return {"observed": observed[:100_000], "inferred": sorted(inferred, key=lambda r: r["pair"]),
            "verified": verified, "disputed": disputed}
