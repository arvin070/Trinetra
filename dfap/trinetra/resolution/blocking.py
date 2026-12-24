"""Case-scoped candidate generation (blocking) for party mentions.

Comparing every pair of mentions is quadratic, so candidate pairs come only
from blocking keys. Each strategy is configurable; every emitted pair carries
the keys that produced it, and every exclusion is recorded with its criterion
(never silently dropped).

Strategies (``DEFAULT_STRATEGIES``):
* ``identifier``   exact identifier key: mentions attributed with the same normalized identifier
* ``name_prefix``  composite key: surname prefix (4) + first-name initial
* ``sorted_tokens`` composite key: sorted name tokens, first 6 characters (catches reordered names)
* ``phonetic``     Soundex of the surname + first initial (spelling and transliteration variants)
* ``token``        rare-token index: any shared name token occurring in at most ``token_max_df`` mentions
* ``sorted_neighbourhood`` window over mentions sorted by folded name, applied *inside* any block that
  exceeds ``max_block_size`` instead of truncating it (bounded work, recorded as such)

Optional ``time_window_days``: when set, pairs whose observation times are further apart
are excluded with the criterion recorded (off by default: identity does not expire).
Incremental mode: ``dirty`` restricts emitted pairs to those touching at least one changed mention.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from dfap.trinetra.resolution.similarity import fold, soundex, transliteration_key

DEFAULT_STRATEGIES = ("identifier", "name_prefix", "sorted_tokens", "phonetic", "token")
DEFAULT_BLOCKING = {"strategies": list(DEFAULT_STRATEGIES), "max_block_size": 200, "neighbourhood_window": 20,
                    "token_max_df": 50, "time_window_days": None, "max_pairs": 5_000_000}


def _keys(mention: dict, strategies) -> list[tuple]:
    kind = mention["entity_type"]
    name = fold(mention["name"])
    tokens = name.split()
    keys = []
    if tokens:
        if "name_prefix" in strategies:
            keys.append((kind, "name_prefix", tokens[-1][:4], tokens[0][:1]))
        if "sorted_tokens" in strategies:
            keys.append((kind, "sorted_tokens", "".join(sorted(tokens))[:6]))
        if "phonetic" in strategies:
            sx = soundex(transliteration_key(tokens[-1]))
            if sx:
                keys.append((kind, "phonetic", sx, tokens[0][:1]))
    if "identifier" in strategies:
        for ident in mention["identifiers"]:
            keys.append((kind, "identifier", ident))
    return keys


def _ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def generate_candidates(parties: dict, config: dict | None = None, dirty: set | None = None,
                        should_stop=None) -> dict:
    """Return {"pairs": {(a, b): [keys...]}, "exclusions": [...], "stats": {...}}."""
    cfg = {**DEFAULT_BLOCKING, **(config or {})}
    strategies = set(cfg["strategies"])
    blocks = defaultdict(list)
    for unit in sorted(parties):
        for key in _keys(parties[unit], strategies):
            blocks[key].append(unit)
    if "token" in strategies:
        index = defaultdict(list)
        for unit in sorted(parties):
            mention = parties[unit]
            for token in set(fold(mention["name"]).split()):
                if len(token) > 2:
                    index[(mention["entity_type"], token)].append(unit)
        for (kind, token), members in index.items():
            if 1 < len(members) <= cfg["token_max_df"]:
                blocks[(kind, "token", token)] = members
    pairs: dict[tuple, list] = {}
    exclusions, compared_blocks, neighbourhood = [], 0, 0
    window = cfg["time_window_days"]
    time_excluded = 0
    limit_hit = False

    def add(a, b, key):
        nonlocal time_excluded, limit_hit
        if a == b:
            return
        pair = (a, b) if a < b else (b, a)
        if dirty is not None and pair[0] not in dirty and pair[1] not in dirty:
            return
        if pair in pairs:
            if len(pairs[pair]) < 6:
                pairs[pair].append(key)
            return
        if window is not None:
            ta, tb = _ts(parties[pair[0]]["occurred_at"]), _ts(parties[pair[1]]["occurred_at"])
            if ta and tb and abs((ta - tb).total_seconds()) > window * 86400:
                time_excluded += 1
                return
        if len(pairs) >= cfg["max_pairs"]:
            limit_hit = True
            return
        pairs[pair] = [key]

    for key in sorted(blocks, key=lambda k: tuple(map(str, k))):
        if should_stop:
            should_stop()
        members = blocks[key]
        label = f"{key[1]}:{key[2]}"
        if len(members) > cfg["max_block_size"]:
            # Oversized block: compare only within a sliding window over folded-name order.
            ordered = sorted(members, key=lambda u: (fold(parties[u]["name"]), u))
            w = cfg["neighbourhood_window"]
            for i, a in enumerate(ordered):
                for b in ordered[i + 1:i + 1 + w]:
                    add(a, b, label + "~window")
            neighbourhood += 1
            exclusions.append({"criterion": "OVERSIZED_BLOCK_SORTED_NEIGHBOURHOOD", "key": label,
                               "members": len(members), "window": w,
                               "explanation": f"Block of {len(members)} mentions compared only within a window of "
                                              f"{w} by name order; pairs outside the window were not scored."})
            continue
        compared_blocks += 1
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                add(a, b, label)
    if time_excluded:
        exclusions.append({"criterion": "TIME_WINDOW", "pairs": time_excluded, "window_days": window,
                           "explanation": f"{time_excluded} candidate pair(s) observed more than {window} days apart "
                                          "were not scored (configured time-window constraint)."})
    if limit_hit:
        exclusions.append({"criterion": "MAX_PAIRS", "limit": cfg["max_pairs"],
                           "explanation": "Candidate pair limit reached; further pairs were not scored."})
    stats = {"mentions": len(parties), "blocks": len(blocks), "blocks_compared_fully": compared_blocks,
             "blocks_windowed": neighbourhood, "candidate_pairs": len(pairs),
             "all_pairs": len(parties) * (len(parties) - 1) // 2, "strategies": sorted(strategies),
             "incremental": dirty is not None}
    stats["reduction_ratio"] = round(1 - len(pairs) / stats["all_pairs"], 6) if stats["all_pairs"] else 0.0
    return {"pairs": pairs, "exclusions": exclusions, "stats": stats, "config": cfg}
