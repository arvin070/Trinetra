"""Deterministic core of the Digital Footprint Fusion Agent.

Input: normalized ``trinetra.evidence.v1`` records of one case plus the
investigator review decisions recorded for that case. Output: a versionable
fusion document. The function is pure: the same records, reviews and
parameters always produce byte-identical output.

Reused DFAP components:
* ``dfap.m3.fusion.dempster_shafer_combine`` combines independent evidence
  masses into belief / disbelief / uncertainty / conflict.
* ``dfap.linkage._jaro_winkler_sim`` scores name and address similarity.

Semantics (never blurred):
* CONFIRMED  — the relationship is stated by a source record (co-attribution
  in one record, an observed interaction, the same normalized identifier in
  several sources). It does not assert that two people are the same.
* INFERRED   — combined evidence belief above the acceptance threshold with
  low conflict. Reported beside, never merged into, confirmed footprints.
* CANDIDATE  — insufficient or competing evidence; investigator review needed.
* REJECTED   — evaluated and not supported; the explanation is kept.
* CONTRADICTED — sources disagree; both hypotheses are preserved.
"""
from __future__ import annotations

import ipaddress
import math
import uuid
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from dfap.linkage import _jaro_winkler_sim as jaro_winkler
from dfap.m3.fusion import dempster_shafer_combine
from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA, canonical_json, sha256_text

FUSION_VERSION = "trinetra.fusion.v1"

STRONG = {"PHONE", "EMAIL", "ACCOUNT", "SOCIAL_HANDLE", "IMEI", "IMSI"}
DEVICE = {"DEVICE_ID", "MAC_ADDRESS"}
WEAK = {"IP_ADDRESS", "CELL_ID", "HOSTNAME", "USERNAME"}
NON_IDENTITY = {"MESSAGE_ID"}
IDENTITY_BEARING = STRONG | DEVICE

INTERACTION = {"CDR": "CALLED", "IPDR": "CONNECTED_TO", "FINANCIAL": "TRANSFERRED_TO", "SOCIAL": "INTERACTED_WITH",
               "EMAIL": "EMAILED", "NETWORK_LOG": "CONNECTED_TO", "DEVICE_LOG": "ACCESSED",
               "CASE_EVIDENCE": "ASSOCIATED_WITH"}

DEFAULT_PARAMETERS = {
    "temporal_window_seconds": 900,
    "accept_belief": 0.75,
    "candidate_belief": 0.40,
    "max_conflict": 0.30,
    "competing_margin": 0.10,
    "name_match_jw": 0.90,
    "name_conflict_jw": 0.60,
    "name_group_jw": 0.85,
    "max_pairs_per_identifier": 200,
}


def _cid(case_id: str, kind: str, *keys: str) -> str:
    return f"COR-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join((case_id, kind, *sorted(keys)))).hex[:20].upper()}"


def _fid(case_id: str, key: str) -> str:
    return f"FPR-{uuid.uuid5(NAMESPACE_TRINETRA, f'{case_id}|footprint|{key}').hex[:20].upper()}"


def _ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def strength(kind: str) -> str:
    if kind in STRONG:
        return "STRONG"
    if kind in DEVICE:
        return "DEVICE"
    if kind in WEAK:
        return "WEAK"
    return "NON_IDENTITY"


def identifier_key(identifier: dict, record: dict) -> str:
    if identifier["type"] == "SOCIAL_HANDLE":
        platform = str(record.get("attributes", {}).get("platform") or "?").strip().lower() or "?"
        return f"SOCIAL_HANDLE:{platform}:{identifier['value']}"
    return f"{identifier['type']}:{identifier['value']}"


def ref(record: dict, field: str | None = None) -> dict:
    out = {"case_id": record["case_id"], "evidence_id": record["evidence_id"], "record_id": record["record_id"],
           "row_sha256": record["provenance"]["row_sha256"]}
    if field:
        out["field"] = field
    return out


def _mass(link: float, nolink: float, label: str, explanation: str):
    link, nolink = round(link, 4), round(nolink, 4)
    return {"feature": label, "mass_link": link, "mass_no_link": nolink,
            "mass_uncertain": round(1 - link - nolink, 4), "explanation": explanation}


def _combine(features: list[dict]) -> dict:
    masses = [(f["mass_link"], f["mass_no_link"], f["mass_uncertain"]) for f in features]
    combined = dempster_shafer_combine(masses)
    return {"method": "DEMPSTER_SHAFER(dfap.m3.fusion)",
            "belief": round(combined["belief_anomalous"], 4),  # hypothesis A = "linked"
            "disbelief": round(combined["belief_normal"], 4),
            "uncertainty": round(combined["uncertainty"], 4),
            "conflict": round(combined["conflict"], 4)}


def _decide(confidence: dict, p: dict) -> str:
    if confidence["belief"] >= p["accept_belief"] and confidence["conflict"] <= p["max_conflict"]:
        return "INFERRED"
    if confidence["belief"] >= p["candidate_belief"]:
        return "CANDIDATE"  # includes strong-but-conflicted evidence, which is never auto-accepted
    return "REJECTED"


def _name_groups(names: list[tuple[str, dict]], threshold: float) -> list[dict]:
    """Greedy grouping of name observations by Jaro-Winkler similarity (deterministic order)."""
    groups: list[dict] = []
    for value, source in sorted(names, key=lambda x: (x[0].lower(), x[1]["record_id"])):
        for group in groups:
            if jaro_winkler(value, group["representative"]) >= threshold:
                group["variants"].add(value)
                group["refs"].append(source)
                break
        else:
            groups.append({"representative": value, "variants": {value}, "refs": [source]})
    return groups


def _best_name_similarity(a: set, b: set) -> float | None:
    if not a or not b:
        return None
    return max(jaro_winkler(x, y) for x in a for y in b)


class _UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def fuse(case_id: str, records: list[dict], reviews: dict | None = None, parameters: dict | None = None) -> dict:
    p = {**DEFAULT_PARAMETERS, **(parameters or {})}
    reviews = reviews or {}
    records = sorted((r for r in records if r["case_id"] == case_id and not r["quality"].get("duplicate_of")),
                     key=lambda r: (r["occurred_at"] or "", r["record_id"]))
    nodes: dict[str, dict] = {}
    edges: dict[str, dict] = {}
    limitations, unlinked = [], []

    def node(key, identifier, record):
        item = nodes.setdefault(key, {"key": key, "type": identifier["type"], "value": identifier["value"],
                                      "strength": strength(identifier["type"]), "observations": [],
                                      "names": [], "domains": set(), "evidence_ids": set(),
                                      "first_seen": None, "last_seen": None, "statuses": set()})
        item["observations"].append({**ref(record, identifier["field"]), "role": identifier["role"],
                                     "occurred_at": record["occurred_at"], "domain": record["domain"]})
        item["domains"].add(record["domain"])
        item["evidence_ids"].add(record["evidence_id"])
        item["statuses"].add(identifier["status"])
        when = record["occurred_at"]
        if when:
            item["first_seen"] = min(filter(None, [item["first_seen"], when]))
            item["last_seen"] = max(filter(None, [item["last_seen"], when]))
        return item

    def edge(kind, a, b, record, directed=False, extra=None):
        ends = (a, b) if directed else tuple(sorted((a, b)))
        cid = _cid(case_id, kind, *ends) if not directed else _cid(case_id, kind, f"{a}>", f"<{b}")
        item = edges.setdefault(cid, {"correlation_id": cid, "type": kind, "source": ends[0], "target": ends[1],
                                      "directed": directed, "status": "CONFIRMED", "method": "DETERMINISTIC",
                                      "source_refs": [], "first_seen": None, "last_seen": None, "count": 0,
                                      "amounts": defaultdict(Decimal)})
        item["source_refs"].append(ref(record))
        item["count"] += 1
        if record["occurred_at"]:
            item["first_seen"] = min(filter(None, [item["first_seen"], record["occurred_at"]]))
            item["last_seen"] = max(filter(None, [item["last_seen"], record["occurred_at"]]))
        amount = record.get("amount")
        if amount and amount.get("value") is not None:
            item["amounts"][amount.get("currency") or "UNKNOWN_CURRENCY"] += Decimal(amount["value"])
        if extra:
            item.update(extra)

    # 1. Observation graph: identifiers, co-attribution and interactions per record.
    for record in records:
        ids = [(identifier_key(i, record), i) for i in record["identifiers"] if i["type"] not in NON_IDENTITY]
        if not ids:
            unlinked.append({**ref(record), "reason": "record carries no usable identifier"})
            continue
        if not record["occurred_at"]:
            limitations.append(f"{record['record_id']}: no timestamp; excluded from temporal correlation")
        actor_names = [x["value"] for x in record["names"] if x["role"] == "ACTOR" and x["type"] == "PERSON_NAME"]
        for key, identifier in ids:
            item = node(key, identifier, record)
            if identifier["role"] == "ACTOR":
                for name in actor_names:
                    item["names"].append((name, ref(record, "names")))
        actors = sorted({k for k, i in ids if i["role"] == "ACTOR" and i["type"] != "CELL_ID"})
        targets = sorted({k for k, i in ids if i["role"] == "TARGET"})
        for i, a in enumerate(actors):
            for b in actors[i + 1:]:
                bearing = nodes[a]["strength"] in {"STRONG", "DEVICE"} and nodes[b]["strength"] in {"STRONG", "DEVICE"}
                edge("CO_ATTRIBUTED" if bearing else "OBSERVED_WITH", a, b, record,
                     extra={"identity_bearing": bearing,
                            "explanation": "Both identifiers are attributed to the acting party of the same "
                                           "source record. This is an observed co-occurrence, not proof of "
                                           "a single owner."})
        for a in actors:
            if nodes[a]["strength"] == "WEAK" and any(nodes[x]["strength"] != "WEAK" for x in actors):
                continue  # interactions are attributed to the strongest actor identifiers
            for b in targets:
                if a != b:
                    edge(INTERACTION[record["domain"]], a, b, record, directed=True,
                         extra={"identity_bearing": False,
                                "explanation": f"Source record observes {INTERACTION[record['domain']].lower()} "
                                               "from the actor identifier to the target identifier."})

    correlations = []
    for item in edges.values():
        item["amounts"] = {k: format(v.normalize(), "f") for k, v in sorted(item["amounts"].items())}
        item["confidence"] = {"method": "OBSERVED_IN_SOURCE", "belief": None}
        correlations.append(item)

    # 2. Cross-source identifier correlation and consistency.
    for key, item in sorted(nodes.items()):
        if len(item["evidence_ids"]) >= 2 and item["strength"] in {"STRONG", "DEVICE"}:
            correlations.append({
                "correlation_id": _cid(case_id, "SAME_IDENTIFIER_ACROSS_SOURCES", key),
                "type": "SAME_IDENTIFIER_ACROSS_SOURCES", "source": key, "target": key, "directed": False,
                "status": "CONFIRMED", "method": "EXACT_NORMALIZED_IDENTIFIER", "identity_bearing": False,
                "source_refs": [{k: o[k] for k in ("case_id", "evidence_id", "record_id", "row_sha256")}
                                for o in item["observations"]],
                "count": len(item["observations"]), "first_seen": item["first_seen"], "last_seen": item["last_seen"],
                "domains": sorted(item["domains"]), "confidence": {"method": "EXACT_MATCH", "belief": None},
                "explanation": f"The normalized identifier {key} occurs in {len(item['evidence_ids'])} separate "
                               f"evidence sources ({', '.join(sorted(item['domains']))}).",
            })

    # 3. Contradictions: one strong identifier, dissimilar actor names in different records.
    contested = set()
    for key, item in sorted(nodes.items()):
        if item["strength"] != "STRONG" or len(item["names"]) < 2:
            continue
        groups = _name_groups(item["names"], p["name_group_jw"])
        if len(groups) < 2:
            continue
        dissimilar = any(jaro_winkler(g1["representative"], g2["representative"]) < p["name_conflict_jw"]
                         for i, g1 in enumerate(groups) for g2 in groups[i + 1:])
        if not dissimilar:
            continue
        contested.add(key)
        cid = _cid(case_id, "IDENTIFIER_ATTRIBUTION_CONFLICT", key)
        correlations.append({
            "correlation_id": cid, "type": "IDENTIFIER_ATTRIBUTION_CONFLICT", "source": key, "target": key,
            "directed": False, "status": "CONTRADICTED", "method": "NAME_DISAGREEMENT_JARO_WINKLER",
            "identity_bearing": False,
            "source_refs": [r for g in groups for r in g["refs"]], "count": len(item["names"]),
            "name_groups": [{"representative": g["representative"], "variants": sorted(g["variants"]),
                             "record_ids": sorted({r["record_id"] for r in g["refs"]})} for g in groups],
            "hypotheses": [
                {"hypothesis": "SHARED_OR_REASSIGNED_IDENTIFIER",
                 "meaning": "Different people used this identifier; do not join their footprints."},
                {"hypothesis": "ALIAS_OR_RECORDING_ERROR",
                 "meaning": "One person appears under different names; footprints may be joined after review."}],
            "confidence": {"method": "NOT_RESOLVED_AUTOMATICALLY", "belief": None},
            "review_required": True,
            "explanation": f"{key} is attributed to dissimilar names across records "
                           f"({'; '.join(g['representative'] for g in groups)}). Both hypotheses are preserved; "
                           "the identifier is not used to join footprints unless an investigator accepts the "
                           "alias hypothesis.",
        })

    # 4. Probabilistic identifier correlation (possible same identifier written differently).
    by_type = defaultdict(list)
    for key, item in nodes.items():
        by_type[item["type"]].append(item)
    neighbours = defaultdict(set)
    for item in edges.values():
        if item.get("identity_bearing"):
            neighbours[item["source"]].add(item["target"])
            neighbours[item["target"]].add(item["source"])
    candidate_pairs = {}

    def consider(a, b, feature):
        pair = tuple(sorted((a["key"], b["key"])))
        candidate_pairs.setdefault(pair, []).append(feature)

    blocks = defaultdict(list)
    for item in by_type["PHONE"]:
        digits = "".join(ch for ch in item["value"] if ch.isdigit())
        if len(digits) >= 10:
            blocks[("PHONE", digits[-10:])].append(item)
    for item in by_type["ACCOUNT"]:
        digits = "".join(ch for ch in item["value"] if ch.isdigit())
        if len(digits) >= 6:
            blocks[("ACCOUNT", digits)].append(item)
    for item in by_type["SOCIAL_HANDLE"]:
        blocks[("SOCIAL_HANDLE", item["value"])].append(item)
    for item in by_type["EMAIL"]:
        local, _, domain = item["value"].partition("@")
        blocks[("EMAIL", domain, local[:3])].append(item)
    for block_key, members in sorted(blocks.items(), key=lambda kv: kv[0]):
        members = sorted(members, key=lambda m: m["key"])
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                kind = block_key[0]
                if kind == "PHONE":
                    a_cc, b_cc = a["value"].startswith("+"), b["value"].startswith("+")
                    if a_cc and b_cc:
                        consider(a, b, _mass(0.15, 0.55, "phone_country_code",
                                             "Same national digits but different country codes: usually "
                                             "different subscribers."))
                    else:
                        consider(a, b, _mass(0.70, 0.0, "phone_national_digits",
                                             "Same last ten digits; one value lacks a country code."))
                elif kind == "ACCOUNT":
                    consider(a, b, _mass(0.55, 0.05, "account_digits",
                                         "Account identifiers differ only in non-digit characters."))
                elif kind == "SOCIAL_HANDLE":
                    consider(a, b, _mass(0.35, 0.10, "handle_cross_platform",
                                         "Identical handle on different platforms; handles are not unique "
                                         "across platforms."))
                elif kind == "EMAIL":
                    sim = jaro_winkler(a["value"].split("@")[0], b["value"].split("@")[0])
                    if sim >= 0.92:
                        consider(a, b, _mass(0.45, 0.05, "email_local_part_similarity",
                                             f"Local parts are near-identical (Jaro-Winkler {sim:.3f}) on the "
                                             "same mail domain."))
    for (ka, kb), features in sorted(candidate_pairs.items()):
        a, b = nodes[ka], nodes[kb]
        shared = sorted((neighbours[ka] & neighbours[kb]) - {ka, kb})
        if shared:
            features.append(_mass(0.60, 0.0, "shared_co_attributed_identifiers",
                                  f"Both are co-attributed with {', '.join(shared[:5])}."))
        names_a, names_b = {n for n, _ in a["names"]}, {n for n, _ in b["names"]}
        sim = _best_name_similarity(names_a, names_b)
        if sim is not None and sim >= p["name_match_jw"]:
            features.append(_mass(0.50, 0.0, "actor_name_agreement",
                                  f"Attached actor names agree (Jaro-Winkler {sim:.3f})."))
        elif sim is not None and sim < p["name_conflict_jw"]:
            features.append(_mass(0.0, 0.60, "actor_name_disagreement",
                                  f"Attached actor names disagree (Jaro-Winkler {sim:.3f})."))
        confidence = _combine(features)
        status = _decide(confidence, p)
        refs = [{k: o[k] for k in ("case_id", "evidence_id", "record_id", "row_sha256")}
                for o in a["observations"] + b["observations"]]
        correlations.append({
            "correlation_id": _cid(case_id, "POSSIBLE_SAME_IDENTIFIER", ka, kb), "type": "POSSIBLE_SAME_IDENTIFIER",
            "source": ka, "target": kb, "directed": False, "status": status, "method": "PROBABILISTIC_EVIDENCE",
            "identity_bearing": True, "features": features, "confidence": confidence, "source_refs": refs,
            "count": len(refs), "review_required": status != "REJECTED",
            "explanation": _explain(status, features, confidence),
        })

    # 5. Temporal correlation of records sharing only a weak identifier across sources.
    window = p["temporal_window_seconds"]
    actor_names_by_record = {r["record_id"]: {x["value"] for x in r["names"] if x["role"] == "ACTOR"}
                             for r in records}
    for key, item in sorted(nodes.items()):
        if item["strength"] != "WEAK" or len(item["evidence_ids"]) < 2:
            continue
        obs = sorted((o for o in item["observations"] if o["occurred_at"]),
                     key=lambda o: (o["occurred_at"], o["record_id"]))
        emitted = 0
        for i, first in enumerate(obs):
            t1 = _ts(first["occurred_at"])
            for second in obs[i + 1:]:
                delta = (_ts(second["occurred_at"]) - t1).total_seconds()
                if delta > window:
                    break
                if second["evidence_id"] == first["evidence_id"]:
                    continue
                if emitted >= p["max_pairs_per_identifier"]:
                    limitations.append(f"{key}: temporal pairs truncated at {p['max_pairs_per_identifier']}")
                    break
                emitted += 1
                closeness = math.exp(-delta / window)
                features = [_mass(0.55 * closeness, 0.0, "temporal_proximity",
                                  f"Both records use {key} {int(delta)} s apart (window {window} s).")]
                if item["type"] == "IP_ADDRESS" and "/" not in item["value"]:
                    if not ipaddress.ip_address(item["value"]).is_global:
                        features.append(_mass(0.0, 0.30, "non_global_address",
                                              "Private/reserved address: frequently shared behind NAT."))
                sim = _best_name_similarity(actor_names_by_record.get(first["record_id"], set()),
                                            actor_names_by_record.get(second["record_id"], set()))
                if sim is not None and sim >= p["name_match_jw"]:
                    features.append(_mass(0.50, 0.0, "actor_name_agreement",
                                          f"Actor names in both records agree (Jaro-Winkler {sim:.3f})."))
                elif sim is not None and sim < p["name_conflict_jw"]:
                    features.append(_mass(0.0, 0.60, "actor_name_disagreement",
                                          f"Actor names in the two records disagree (Jaro-Winkler {sim:.3f})."))
                confidence = _combine(features)
                status = _decide(confidence, p)
                correlations.append({
                    "correlation_id": _cid(case_id, "TEMPORAL_CO_OCCURRENCE", first["record_id"], second["record_id"]),
                    "type": "TEMPORAL_CO_OCCURRENCE", "source": first["record_id"], "target": second["record_id"],
                    "via_identifier": key, "directed": False, "status": status, "method": "PROBABILISTIC_EVIDENCE",
                    "identity_bearing": False, "features": features, "confidence": confidence,
                    "time_delta_seconds": int(delta),
                    "source_refs": [{k: o[k] for k in ("case_id", "evidence_id", "record_id", "row_sha256")}
                                    for o in (first, second)],
                    "count": 2, "review_required": status == "CANDIDATE",
                    "explanation": _explain(status, features, confidence),
                })

    # 6. Competing hypotheses: one identifier with several comparable POSSIBLE_SAME partners.
    partners = defaultdict(list)
    for c in correlations:
        if c["type"] == "POSSIBLE_SAME_IDENTIFIER" and c["status"] in {"INFERRED", "CANDIDATE"}:
            partners[c["source"]].append(c)
            partners[c["target"]].append(c)
    for key, group in sorted(partners.items()):
        if len(group) < 2:
            continue
        top = max(c["confidence"]["belief"] for c in group)
        close = [c for c in group if top - c["confidence"]["belief"] <= p["competing_margin"]]
        if len(close) >= 2:
            group_id = _cid(case_id, "COMPETING", *[c["correlation_id"] for c in close])
            for c in close:
                c.setdefault("competing_groups", []).append(group_id)
                if c["status"] == "INFERRED":
                    c["status"], c["review_required"] = "CANDIDATE", True
                    c["explanation"] += (" Downgraded to CANDIDATE: comparable competing match for "
                                         f"{key}; the agent does not choose between them.")

    # 7. Investigator decisions (append-only; latest decision per correlation applies).
    for c in correlations:
        decision = reviews.get(c["correlation_id"])
        if decision:
            c["algorithm_status"] = c["status"]
            c["status"] = "CONFIRMED_BY_REVIEW" if decision["decision"] == "ACCEPT" else "REJECTED_BY_REVIEW"
            c["review"] = {k: decision[k] for k in ("review_id", "decision", "reviewer", "reason", "at")}
            c["review_required"] = False
    alias_accepted = {c["source"] for c in correlations
                      if c["type"] == "IDENTIFIER_ATTRIBUTION_CONFLICT" and c["status"] == "CONFIRMED_BY_REVIEW"}
    contested -= alias_accepted

    footprints = _footprints(case_id, nodes, correlations, contested)
    correlations.sort(key=lambda c: c["correlation_id"])
    identifiers = []
    for key, item in sorted(nodes.items()):
        identifiers.append({"key": key, "type": item["type"], "value": item["value"], "strength": item["strength"],
                            "domains": sorted(item["domains"]), "evidence_ids": sorted(item["evidence_ids"]),
                            "observation_count": len(item["observations"]), "first_seen": item["first_seen"],
                            "last_seen": item["last_seen"], "normalization_statuses": sorted(item["statuses"]),
                            "contested": key in contested,
                            "names": sorted({n for n, _ in item["names"]})})
    counts = defaultdict(int)
    for c in correlations:
        counts[c["status"]] += 1
    review_queue = [c["correlation_id"] for c in correlations if c.get("review_required")]
    return {
        "fusion_version": FUSION_VERSION, "case_id": case_id, "parameters": p,
        "input": {"record_count": len(records),
                  "record_digest": sha256_text("\n".join(f"{r['record_id']}:{r['provenance']['row_sha256']}"
                                                         for r in sorted(records, key=lambda r: r["record_id"]))),
                  "review_digest": sha256_text(canonical_json(sorted(reviews.items())))},
        "identifiers": identifiers, "correlations": correlations, "footprints": footprints,
        "unlinked_records": unlinked, "review_queue": review_queue,
        "summary": {"identifiers": len(identifiers), "correlations": len(correlations),
                    "footprints": len(footprints), "by_status": dict(sorted(counts.items())),
                    "review_required": len(review_queue), "contested_identifiers": sorted(contested)},
        "limitations": sorted(set(limitations)) + [
            "Correlation belief is Dempster-Shafer evidence mass, not a calibrated probability unless a "
            "calibration fitted on labeled data is reported.",
            "CONFIRMED means stated by a source record; it does not establish identity, intent or guilt."],
    }


def _explain(status, features, confidence):
    lines = "; ".join(f"{f['feature']}: {f['explanation']}" for f in features)
    verdict = {"INFERRED": "Accepted as an inferred link", "CANDIDATE": "Held for investigator review",
               "REJECTED": "Rejected"}[status]
    return (f"{verdict} (belief {confidence['belief']}, disbelief {confidence['disbelief']}, "
            f"conflict {confidence['conflict']}). Evidence: {lines}")


def _footprints(case_id, nodes, correlations, contested):
    uf = _UnionFind()
    for key, item in nodes.items():
        if item["strength"] in {"STRONG", "DEVICE"}:
            uf.find(key)
    joining = {"CONFIRMED", "CONFIRMED_BY_REVIEW"}
    for c in correlations:
        if not c.get("identity_bearing") or c["status"] not in joining:
            continue
        if c["type"] == "POSSIBLE_SAME_IDENTIFIER" and c["status"] != "CONFIRMED_BY_REVIEW":
            continue
        if c["source"] in contested or c["target"] in contested:
            continue  # a contested identifier never bridges footprints
        uf.union(c["source"], c["target"])
    members = defaultdict(list)
    for key in list(uf.parent):
        members[uf.find(key)].append(key)
    by_key = {}
    footprints = []
    for root, keys in sorted(members.items()):
        keys = sorted(keys)
        fid = _fid(case_id, keys[0])
        for k in keys:
            by_key[k] = fid
        names = defaultdict(int)
        records, domains, evidence = set(), set(), set()
        first = last = None
        for k in keys:
            item = nodes[k]
            for name, _ in item["names"]:
                names[name] += 1
            for o in item["observations"]:
                records.add(o["record_id"])
                evidence.add(o["evidence_id"])
            domains |= item["domains"]
            first = min(filter(None, [first, item["first_seen"]])) if item["first_seen"] else first
            last = max(filter(None, [last, item["last_seen"]])) if item["last_seen"] else last
        footprints.append({"footprint_id": fid, "identifiers": keys, "names": dict(sorted(names.items())),
                           "domains": sorted(domains), "evidence_ids": sorted(evidence), "record_ids": sorted(records),
                           "first_seen": first, "last_seen": last,
                           "contested_identifiers": sorted(k for k in keys if k in contested),
                           "inferred_links": [], "interactions": [], "status": "CONFIRMED_ATTRIBUTION"})
    index = {f["footprint_id"]: f for f in footprints}
    for c in correlations:
        a, b = by_key.get(c["source"]), by_key.get(c["target"])
        if c["type"] == "POSSIBLE_SAME_IDENTIFIER" and c["status"] in {"INFERRED", "CANDIDATE"} and a and b and a != b:
            for x, y in ((a, b), (b, a)):
                index[x]["inferred_links"].append({"correlation_id": c["correlation_id"], "footprint_id": y,
                                                   "status": c["status"], "belief": c["confidence"]["belief"]})
        if c.get("directed") and a:
            index[a]["interactions"].append({"correlation_id": c["correlation_id"], "type": c["type"],
                                             "counterpart": c["target"], "counterpart_footprint": b,
                                             "count": c["count"], "amounts": c.get("amounts", {})})
    for f in footprints:
        if f["contested_identifiers"]:
            f["status"] = "CONTESTED"
        elif f["inferred_links"]:
            f["status"] = "CONFIRMED_WITH_INFERRED_LINKS"
        f["inferred_links"].sort(key=lambda x: x["correlation_id"])
        f["interactions"].sort(key=lambda x: x["correlation_id"])
    return footprints


def delta(previous: dict | None, current: dict) -> dict:
    previous = previous or {"correlations": [], "footprints": []}
    old = {c["correlation_id"]: c["status"] for c in previous["correlations"]}
    new = {c["correlation_id"]: c["status"] for c in current["correlations"]}
    old_fp = {f["footprint_id"]: f["identifiers"] for f in previous["footprints"]}
    new_fp = {f["footprint_id"]: f["identifiers"] for f in current["footprints"]}
    return {
        "added_correlations": sorted(set(new) - set(old)),
        "removed_correlations": sorted(set(old) - set(new)),
        "status_changes": [{"correlation_id": k, "from": old[k], "to": new[k]}
                           for k in sorted(set(old) & set(new)) if old[k] != new[k]],
        "added_footprints": sorted(set(new_fp) - set(old_fp)),
        "removed_footprints": sorted(set(old_fp) - set(new_fp)),
        "changed_footprints": sorted(k for k in set(old_fp) & set(new_fp) if old_fp[k] != new_fp[k]),
    }
