"""Module 05 labeled evaluation and scale benchmark for the Entity Resolution Agent.

``generate_extended`` builds on ``evaluation.generate`` (which is kept unchanged for the existing
safety tests) and adds the remaining hard cases:

* correct matches with name noise (spelling, initials, reordering, lower case, transliteration)
* deliberately incorrect matches: namesakes, households sharing a handset, joint/shared financial
  accounts, unrelated people behind one NAT address, reassigned phone numbers
* ambiguous matches: initial-only names without shared identifiers
* duplicate records (exact repeated rows, de-duplicated by ingestion)
* missing evidence: rows without a party name or without identifiers
* contradictory evidence: a person's own phone recorded under another person's name

Every identifier is fabricated (reserved +1-555 numbers, example.test mail, RFC 5737 / RFC 1918
addresses). Ground truth travels in ``synthetic_truth_id``, which the resolver never reads.

``synthetic_records`` produces ``trinetra.evidence.v1``-shaped records directly (no database) so the
resolver core can be timed at 1k-1M records; values are pre-normalized, so it measures resolution,
not ingestion.
"""
from __future__ import annotations

import csv
import hashlib
import io
import random
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

from dfap.trinetra.fusion.calibration import PlattCalibrator, brier, expected_calibration_error
from dfap.trinetra.resolution.evaluation import FIRST, LAST, _variant, evaluate

_SYL_A = ["ka", "ri", "mo", "sa", "de", "lu", "na", "vi", "to", "pe", "ha", "zu", "ne", "ba", "go", "li", "ru", "fa",
          "ji", "so", "me", "da", "ki", "yo", "te", "wa", "ro", "chi", "an", "el"]
_SYL_B = ["ran", "vik", "dor", "lin", "mar", "sen", "tal", "bek", "nor", "pul", "ras", "ven", "gil", "hom", "jas",
          "kor", "lem", "mit", "nas", "ovr", "pez", "quin", "rud", "sol", "tum", "urb", "vel", "wyn", "yar", "zed"]
_TRANSLIT = {"Sharma": "Sharmaa", "Iyer": "Iyyer", "Shah": "Shaah", "Rao": "Raao", "Das": "Daas", "Nair": "Naair"}


def _name_pool(rng, n):
    """Unique fabricated (first, last) pairs; the 30x30 real-name pool is used first."""
    names = [(f, l) for f in FIRST for l in LAST]
    rng.shuffle(names)
    if n <= len(names) * 0.8:
        return names[:n]
    seen, out = set(names), list(names)
    while len(out) < n:
        first = (rng.choice(_SYL_A) + rng.choice(_SYL_B)).capitalize()
        last = (rng.choice(_SYL_A) + rng.choice(_SYL_B) + rng.choice(["", "a", "i", "o"])).capitalize()
        if (first, last) not in seen:
            seen.add((first, last))
            out.append((first, last))
    return out[:n]


def _variant_ext(rng, first, last):
    if last in _TRANSLIT and rng.random() < 0.15:
        return f"{first} {_TRANSLIT[last]}"
    return _variant(rng, first, last)


def build_people(seed: int, people: int):
    rng = random.Random(seed)
    persons = []
    for i, (first, last) in enumerate(_name_pool(rng, people)):
        persons.append({"id": f"P{i:06d}", "first": first, "last": last,
                        "phones": [f"+1555{rng.randrange(10**6, 10**7)}" for _ in range(rng.choice([1, 1, 2]))],
                        "email": f"{first.lower()}.{last.lower()}{i}@example.test",
                        "account": f"ACC{rng.randrange(10**7, 10**8)}", "handle": f"{first.lower()}_{last.lower()}{i}",
                        "imei": f"35{rng.randrange(10**12, 10**13)}",
                        "ip": f"198.{51 + (i // 62500) % 4}.{(i // 250) % 250}.{i % 250 + 1}"})
    k = max(1, people // 20)
    extras = []
    for j in range(k):  # namesakes: same name, nothing shared
        twin = persons[(j * 7) % people]
        extras.append({**twin, "id": f"N{j:06d}", "phones": [f"+1555{rng.randrange(10**6, 10**7)}"],
                       "email": f"{twin['first'].lower()}.{twin['last'].lower()}.alt{j}@example.test",
                       "account": f"ACC{rng.randrange(10**7, 10**8)}", "handle": f"{twin['handle']}_alt{j}",
                       "imei": f"35{rng.randrange(10**12, 10**13)}", "ip": f"203.0.113.{j % 250 + 1}"})
    for j in range(k):  # households: shared handset and IP, different names
        a, b = persons[(1 + j * 11) % people], persons[(2 + j * 11) % people]
        if a is not b:
            b["imei"], b["ip"] = a["imei"], a["ip"]
    for j in range(k):  # joint / shared financial account, different names
        a, b = persons[(3 + j * 13) % people], persons[(4 + j * 13) % people]
        if a is not b:
            b["shared_account"] = a["account"]
    for j in range(k):  # NAT: three unrelated people behind one private address
        for t in range(3):
            persons[(5 + j * 17 + t * 3) % people]["ip"] = f"10.77.{j // 250}.{j % 250 + 1}"
    for j in range(max(1, k // 2)):  # reassigned numbers: later subscriber, dissimilar name
        donor = persons[-(j + 1)]
        first, last = FIRST[(j * 7 + 3) % len(FIRST)], LAST[(j * 11 + 5) % len(LAST)]
        extras.append({"id": f"R{j:06d}", "first": first, "last": last, "phones": [donor["phones"][0]],
                       "email": f"reassigned{j}@example.test", "account": f"ACC{rng.randrange(10**7, 10**8)}",
                       "handle": f"newsub{j}", "imei": f"35{rng.randrange(10**12, 10**13)}",
                       "ip": f"192.0.2.{j % 250 + 10}", "late": True})
    for j in range(k):  # ambiguous: initial-only aliases, flagged per person
        persons[(6 + j * 19) % people]["initial_alias"] = True
    for j in range(max(1, k // 2)):  # contradictory: own phone recorded under someone else's name
        persons[(8 + j * 23) % people]["wrong_name"] = persons[(9 + j * 29) % people]
    return rng, persons + extras


def _rows(rng, persons):
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    cdr, bank, social, mail = [], [], [], []
    for p in persons:
        offset = timedelta(days=45) if p.get("late") else timedelta()
        name = lambda p=p: _variant_ext(rng, p["first"], p["last"])  # noqa: E731
        for _ in range(rng.choice([2, 3])):
            when = base + offset + timedelta(hours=rng.randrange(0, 600))
            caller = "" if rng.random() < 0.05 else name()  # missing evidence
            cdr.append([when.isoformat(), rng.choice(p["phones"]), f"+1555{rng.randrange(10**6, 10**7)}",
                        rng.randrange(5, 600), caller, p["imei"], p["id"]])
        if p.get("wrong_name"):
            other = p["wrong_name"]
            cdr.append([(base + timedelta(hours=rng.randrange(0, 600))).isoformat(), p["phones"][0], "+15550000001",
                        30, f"{other['first']} {other['last']}", p["imei"], p["id"]])
        for _ in range(rng.choice([1, 2])):
            when = base + offset + timedelta(hours=rng.randrange(0, 600))
            phone = p["phones"][0] if rng.random() < 0.5 else ""
            bank.append([when.isoformat(), p.get("shared_account") or p["account"],
                         f"ACC{rng.randrange(10**7, 10**8)}", rng.randrange(100, 90000), "INR",
                         "" if rng.random() < 0.03 else name(), p["ip"], phone, p["id"]])
        when = base + offset + timedelta(hours=rng.randrange(0, 600))
        display = f"{p['first'][0]}. {p['last']}" if p.get("initial_alias") else name()
        social.append([when.isoformat(), "@" + p["handle"], "@news_desk", "X", display,
                       p["phones"][0] if rng.random() < 0.7 else "", p["ip"], p["id"]])
        when = base + offset + timedelta(hours=rng.randrange(0, 600))
        mail.append([when.isoformat(), f"{name()} <{p['email']}>", "ops@example.test",
                     f"<{p['id']}-{rng.randrange(10**9)}@example.test>", p["ip"], p["id"]])
    for row in cdr[: max(1, len(cdr) // 50)]:  # exact duplicate rows
        cdr.append(list(row))
    return cdr, bank, social, mail


def _csv(header, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def generate_extended(seed: int = 7, people: int = 60) -> dict[str, bytes]:
    rng, persons = build_people(seed, people)
    cdr, bank, social, mail = _rows(rng, persons)
    return {
        "x_cdr.csv": _csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei",
                           "synthetic_truth_id"], cdr),
        "x_bank.csv": _csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name", "ip",
                            "registered_mobile", "synthetic_truth_id"], bank),
        "x_social.csv": _csv(["timestamp", "user_handle", "target_handle", "platform", "display_name", "phone", "ip",
                              "synthetic_truth_id"], social),
        "x_mail.csv": _csv(["sent_at", "from", "to", "message_id", "sender_ip", "synthetic_truth_id"], mail),
    }


# --------------------------------------------------------------------------- direct records (scale)
def synthetic_records(seed: int, people: int, case_id: str = "CASE-BENCH", evidence_prefix: str = "EVD-BENCH"):
    """Pre-normalized trinetra.evidence.v1-shaped records for timing the resolver core without a database."""
    rng, persons = build_people(seed, people)
    cdr, bank, social, mail = _rows(rng, persons)
    records, seen = [], {}

    def add(domain, index, when, idents, names, truth, attributes=None):
        content = (domain, when, tuple(sorted((i[0], i[1], i[3]) for i in idents)), tuple(names))
        evidence = f"{evidence_prefix}-{domain}"
        rid = f"REC-{domain}-{index:08d}"
        row_sha = hashlib.sha256(f"{evidence}|{index}|{content}".encode()).hexdigest()
        dup = seen.get(content)
        seen.setdefault(content, rid)
        records.append({
            "record_id": rid, "case_id": case_id, "evidence_id": evidence, "domain": domain, "occurred_at": when,
            "identifiers": [{"type": t, "value": v, "original": v, "field": f, "role": r, "status": "OK"}
                            for t, v, f, r in idents if v],
            "names": [{"type": "PERSON_NAME", "value": n, "role": "ACTOR", "field": "name", "note": None}
                      for n in names if n],
            "attributes": attributes or {}, "raw_fields": {"synthetic_truth_id": truth},
            "quality": {"duplicate_of": dup}, "provenance": {"row_sha256": row_sha}})

    for i, r in enumerate(cdr):
        add("CDR", i, r[0], [("PHONE", r[1], "caller_number", "ACTOR"), ("PHONE", r[2], "receiver_number", "TARGET"),
                            ("IMEI", r[5], "imei", "ACTOR")], [r[4]], r[6])
    for i, r in enumerate(bank):
        add("FINANCIAL", i, r[0], [("ACCOUNT", r[1], "from_account", "ACTOR"), ("ACCOUNT", r[2], "to_account", "TARGET"),
                                  ("IP_ADDRESS", r[6], "source_ip", "ACTOR"), ("PHONE", r[7], "phone", "ACTOR")],
            [r[5]], r[8])
    for i, r in enumerate(social):
        add("SOCIAL", i, r[0], [("SOCIAL_HANDLE", r[1].lstrip("@").lower(), "account_handle", "ACTOR"),
                               ("SOCIAL_HANDLE", r[2].lstrip("@").lower(), "target_handle", "TARGET"),
                               ("PHONE", r[5], "phone", "ACTOR"), ("IP_ADDRESS", r[6], "source_ip", "ACTOR")],
            [r[4]], r[7], {"platform": "X"})
    for i, r in enumerate(mail):
        display, addr = r[1].split(" <")
        add("EMAIL", i, r[0], [("EMAIL", addr.rstrip(">").lower(), "sender", "ACTOR"),
                              ("EMAIL", r[2], "recipients", "TARGET"), ("IP_ADDRESS", r[4], "source_ip", "ACTOR")],
            [display], r[5])
    return records


# --------------------------------------------------------------------------- metrics
def evaluate_extended(output: dict, records: list[dict]) -> dict:
    """Extended metrics; ``evaluate`` (precision, recall, false merges) is reused unchanged."""
    base = evaluate(output, records)
    truth_of_record = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id") for r in records}
    mention_truth, mention_entity = {}, {}
    for e in output["entities"]:
        if e["entity_type"] != "PERSON":
            continue
        for m in e["mentions"]:
            if m["role"] == "ACTOR":
                mention_truth[m["mention_id"]] = truth_of_record[m["record_id"]]
                mention_entity[m["mention_id"]] = e["entity_id"]
    by_truth = defaultdict(list)
    for m, t in mention_truth.items():
        by_truth[t].append(m)
    scored = {tuple(sorted(d["pair"])): d for d in output["pair_decisions"]}
    for a, b, posterior in output.get("rejected_pairs", []):
        scored.setdefault(tuple(sorted((a, b))), {"pair": [a, b], "outcome": "REJECTED_MATCH",
                                                  "model_posterior": posterior})
    rep = output.get("collapsed_mentions", {})  # identical mentions are scored through one representative
    true_pairs = covered = 0
    for t, mids in by_truth.items():
        for a, b in combinations(sorted(mids), 2):
            true_pairs += 1
            ra, rb = rep.get(a, a), rep.get(b, b)
            if ra == rb or tuple(sorted((ra, rb))) in scored or mention_entity[a] == mention_entity[b]:
                covered += 1
    multi = [t for t, mids in by_truth.items() if len(mids) > 1]
    split_people = sum(1 for t in multi if len({mention_entity[m] for m in by_truth[t]}) > 1)
    labels, posteriors = [], []
    confusion = defaultdict(lambda: {"true_pairs": 0, "false_pairs": 0})
    for (a, b), d in scored.items():
        if a in mention_truth and b in mention_truth:
            same = mention_truth[a] == mention_truth[b]
            labels.append(int(same))
            posteriors.append(d["model_posterior"])
            confusion[d.get("algorithm_outcome", d["outcome"])]["true_pairs" if same else "false_pairs"] += 1
    hard = defaultdict(int)
    for e in output["entities"]:
        if e["entity_type"] != "PERSON":
            continue
        truths = {mention_truth.get(m["mention_id"]) for m in e["mentions"] if m["mention_id"] in mention_truth}
        if len(truths) > 1:
            for t in truths:
                hard[t[0]] += 1
    p = base["pairs"]
    gen = output.get("candidate_generation", {})
    return {**base,
            "false_split_rate": round(p["false_negative"] / (p["true_positive"] + p["false_negative"]), 4)
            if p["true_positive"] + p["false_negative"] else 0.0,
            "person_split_rate": round(split_people / len(multi), 4) if multi else 0.0,
            "candidate_generation_recall": round(covered / true_pairs, 4) if true_pairs else 1.0,
            "candidate_pairs": gen.get("candidate_pairs"), "all_pairs": gen.get("all_pairs"),
            "reduction_ratio": gen.get("reduction_ratio"),
            "outcome_confusion": {k: dict(v) for k, v in sorted(confusion.items())},
            "posterior_brier": round(brier(posteriors, labels), 4) if labels else None,
            "posterior_ece": round(expected_calibration_error(posteriors, labels), 4) if labels else None,
            "false_merges_by_truth_prefix": dict(sorted(hard.items())),
            "_labels": labels, "_posteriors": posteriors}


def run_extended(seed: int = 7, people: int = 60, workdir: str | None = None, measure_memory: bool = True) -> dict:
    """End-to-end on the ingestion engine with the LDRM mock adapters (appropriate only for synthetic data)."""
    import tracemalloc

    from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
    from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
    from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
    from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
    from dfap.trinetra.config import TrinetraSettings
    from dfap.trinetra.evidence.engine import UniversalIngestionEngine
    from dfap.trinetra.ingestion import AdmissionGrant
    from dfap.trinetra.resolution.service import EntityResolutionService

    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        case = "CASE-2026-001"
        repo = SQLiteRepository(Path(tmp) / "eval.sqlite")
        grants = {}
        engine = UniversalIngestionEngine(auth=MockAuthAdapter(tokens={"eval-token": "inv-001"}),
                                          cases=MockCaseAdapter(), repository=repo, audit=JournalAuditAdapter(repo),
                                          grant_lookup=grants.get, settings=TrinetraSettings(data_dir=Path(tmp)))
        try:
            for name, raw in generate_extended(seed, people).items():
                grants[name] = AdmissionGrant(name, case, name, hashlib.sha256(raw).hexdigest(), "AUTO", "SYNTHETIC",
                                              "synthetic evaluation", "legal-001",
                                              datetime.now(timezone.utc) + timedelta(hours=1))
                assert engine.submit(credential="eval-token", case_id=case, source_name=name, raw=raw,
                                     grant_id=name, wait=True)["status"].startswith("COMPLETED")
            service = EntityResolutionService(engine)
            if measure_memory:
                tracemalloc.start()
            start = time.perf_counter()
            output = service.resolve(credential="eval-token", case_id=case, mode="full")
            seconds = time.perf_counter() - start
            peak = tracemalloc.get_traced_memory()[1] if measure_memory else None
            if measure_memory:
                tracemalloc.stop()
            metrics = evaluate_extended(output, engine.case_records(case, include_duplicates=True))
            metrics.update(seed=seed, people_generated=people, seconds=round(seconds, 3),
                           peak_python_memory_bytes=peak, records=output["input"]["records"],
                           mentions=output["input"]["party_mentions"], summary=output["summary"])
            return metrics
        finally:
            engine.shutdown()
            repo.connection.close()


def calibration_study(train=(3, 5, 7), test=(11, 13), people: int = 60) -> dict:
    """Is model_posterior calibrated? Fit Platt on training seeds, measure on held-out seeds."""
    tr = [run_extended(s, people, measure_memory=False) for s in train]
    te = [run_extended(s, people, measure_memory=False) for s in test]
    xs = [x for m in tr for x in m["_posteriors"]]
    ys = [y for m in tr for y in m["_labels"]]
    calibrator = PlattCalibrator.fit(xs, ys, f"synthetic ER benchmark seeds {list(train)} ({people} people)")
    hx = [x for m in te for x in m["_posteriors"]]
    hy = [y for m in te for y in m["_labels"]]
    return {"calibrator": calibrator.describe(), "held_out": calibrator.evaluate(hx, hy),
            "train_seeds": list(train), "test_seeds": list(test)}
