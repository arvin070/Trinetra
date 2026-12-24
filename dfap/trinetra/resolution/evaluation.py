"""Labeled synthetic evaluation for the Entity Resolution Agent.

The generator fabricates people (reserved +1-555 numbers, example.test mail,
RFC 5737 addresses) and writes CDR, banking, social and e-mail sources with
realistic name noise. Hard negatives model the errors that cause false
merges: different people with identical names, households sharing a handset
and IP address, and reassigned phone numbers. Ground truth travels in a
``synthetic_truth_id`` column that the resolver never reads (it only uses
normalized identifiers and names).
"""
from __future__ import annotations

import csv
import io
import random
import tempfile
from datetime import datetime, timedelta, timezone
from itertools import combinations
from pathlib import Path

FIRST = ["Asha", "Vikram", "Meera", "Rahul", "Priya", "Arjun", "Kavya", "Rohan", "Anita", "Suresh", "Divya",
         "Karan", "Neha", "Manoj", "Lakshmi", "Imran", "Fatima", "George", "Elena", "Tomas", "Ines", "Kenji",
         "Aiko", "Omar", "Sara", "Daniel", "Grace", "Hugo", "Lina", "Victor"]
LAST = ["Rao", "Iyer", "Shah", "Menon", "Das", "Kapoor", "Nair", "Reddy", "Bose", "Khan", "Pereira", "Silva",
        "Okafor", "Novak", "Tanaka", "Haddad", "Larsen", "Moreau", "Fischer", "Costa", "Varga", "Lindqvist",
        "Mbeki", "Petrov", "Quinn", "Duarte", "Hale", "Ortiz", "Sato", "Walsh"]


def _variant(rng, first, last):
    kind = rng.choices(["exact", "lower", "initial", "swap", "typo"], [5, 2, 2, 1, 1])[0]
    if kind == "lower":
        return f"{first} {last}".lower()
    if kind == "initial":
        return f"{first[0]}. {last}"
    if kind == "swap":
        return f"{last} {first}"
    if kind == "typo" and len(last) > 3:
        i = rng.randrange(1, len(last) - 2)
        return f"{first} {last[:i]}{last[i + 1]}{last[i]}{last[i + 2:]}"
    return f"{first} {last}"


def generate(seed: int = 7, people: int = 60) -> dict[str, bytes]:
    rng = random.Random(seed)
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    persons = []
    used_names = set()
    for i in range(people):
        while True:
            first, last = rng.choice(FIRST), rng.choice(LAST)
            if (first, last) not in used_names:
                used_names.add((first, last))
                break
        persons.append({"id": f"P{i:03d}", "first": first, "last": last,
                        "phones": [f"+1555{rng.randrange(10**6, 10**7)}" for _ in range(rng.choice([1, 1, 2]))],
                        "email": f"{first.lower()}.{last.lower()}{i}@example.test",
                        "account": f"ACC{rng.randrange(10**6, 10**7)}", "handle": f"{first.lower()}_{last.lower()}{i}",
                        "imei": f"35{rng.randrange(10**12, 10**13)}", "ip": f"198.51.{i // 250}.{i % 250 + 1}"})
    # Hard negative 1: namesakes — a different person with an identical name and no shared identifiers.
    for j in range(min(6, people // 10)):
        twin = dict(persons[j * 3])
        persons.append({**twin, "id": f"N{j:03d}", "phones": [f"+1555{rng.randrange(10**6, 10**7)}"],
                        "email": f"{twin['first'].lower()}.{twin['last'].lower()}.alt{j}@example.test",
                        "account": f"ACC{rng.randrange(10**6, 10**7)}", "handle": f"{twin['handle']}_alt",
                        "imei": f"35{rng.randrange(10**12, 10**13)}", "ip": f"203.0.113.{j + 1}"})
    # Hard negative 2: households share a handset and IP address (different names).
    for j in range(min(8, people // 8)):
        a, b = persons[1 + j * 2], persons[2 + j * 2]
        b["imei"], b["ip"] = a["imei"], a["ip"]
    # Hard negative 3: reassigned numbers — a later subscriber with a dissimilar name.
    reassigned = []
    for j in range(min(4, people // 15)):
        donor = persons[-(j + 1) - 6]
        reassigned.append({"id": f"R{j:03d}", "first": FIRST[(j * 7) % len(FIRST)], "last": LAST[(j * 11 + 3) % len(LAST)],
                           "phones": [donor["phones"][0]], "email": f"reassigned{j}@example.test",
                           "account": f"ACC{rng.randrange(10**6, 10**7)}", "handle": f"newsub{j}",
                           "imei": f"35{rng.randrange(10**12, 10**13)}", "ip": f"192.0.2.{j + 10}", "late": True})
    persons += reassigned

    cdr, bank, social, mail = [], [], [], []
    for p in persons:
        offset = timedelta(days=30) if p.get("late") else timedelta()
        for k in range(rng.choice([2, 3])):
            when = base + offset + timedelta(hours=rng.randrange(0, 600))
            cdr.append([when.isoformat(), rng.choice(p["phones"]), f"+1555{rng.randrange(10**6, 10**7)}",
                        rng.randrange(5, 600), _variant(rng, p["first"], p["last"]), p["imei"], p["id"]])
        for k in range(rng.choice([1, 2])):
            when = base + offset + timedelta(hours=rng.randrange(0, 600))
            phone = p["phones"][0] if rng.random() < 0.5 else ""
            bank.append([when.isoformat(), p["account"], f"ACC{rng.randrange(10**6, 10**7)}",
                         rng.randrange(100, 90000), "INR", _variant(rng, p["first"], p["last"]), p["ip"], phone,
                         p["id"]])
        when = base + offset + timedelta(hours=rng.randrange(0, 600))
        social.append([when.isoformat(), "@" + p["handle"], "@news_desk", "X", _variant(rng, p["first"], p["last"]),
                       p["phones"][0] if rng.random() < 0.7 else "", p["ip"], p["id"]])
        when = base + offset + timedelta(hours=rng.randrange(0, 600))
        mail.append([when.isoformat(), f"{_variant(rng, p['first'], p['last'])} <{p['email']}>", "ops@example.test",
                     f"<{p['id']}-{rng.randrange(10**8)}@example.test>", p["ip"], p["id"]])

    def to_csv(header, rows):
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        return buffer.getvalue().encode()

    return {
        "eval_cdr.csv": to_csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei",
                                "synthetic_truth_id"], cdr),
        "eval_bank.csv": to_csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                                 "ip", "registered_mobile", "synthetic_truth_id"], bank),
        "eval_social.csv": to_csv(["timestamp", "user_handle", "target_handle", "platform", "display_name", "phone",
                                   "ip", "synthetic_truth_id"], social),
        "eval_mail.csv": to_csv(["sent_at", "from", "to", "message_id", "sender_ip", "synthetic_truth_id"], mail),
    }


def evaluate(output: dict, records: list[dict]) -> dict:
    truth_of_record = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id") for r in records}
    persons = [e for e in output["entities"] if e["entity_type"] == "PERSON"]
    mention_entity, mention_truth = {}, {}
    for entity in persons:
        for m in entity["mentions"]:
            if m["role"] != "ACTOR":
                continue
            mention_entity[m["mention_id"]] = entity["entity_id"]
            mention_truth[m["mention_id"]] = truth_of_record[m["record_id"]]
    review_pairs = {frozenset(item["entity_ids"]) for item in output["review_queue"]
                    if item["kind"] == "POSSIBLE_MATCH" and len(item["entity_ids"]) == 2}
    tp = fp = fn = tn = covered = 0
    hard_negative_merges = 0
    mentions = sorted(mention_entity)
    for a, b in combinations(mentions, 2):
        same_truth = mention_truth[a] == mention_truth[b]
        merged = mention_entity[a] == mention_entity[b]
        if same_truth and merged:
            tp += 1
        elif same_truth:
            fn += 1
            if frozenset((mention_entity[a], mention_entity[b])) in review_pairs:
                covered += 1
        elif merged:
            fp += 1
            if mention_truth[a][0] in "NR" or mention_truth[b][0] in "NR":
                hard_negative_merges += 1
        else:
            tn += 1
    clusters = {}
    for m, e in mention_entity.items():
        clusters.setdefault(e, set()).add(mention_truth[m])
    multi = [c for e, c in clusters.items() if sum(1 for x in mention_entity.values() if x == e) > 1]
    impure = sum(1 for c in multi if len(c) > 1)
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    return {
        "party_mentions": len(mentions), "true_people": len(set(mention_truth.values())),
        "predicted_person_entities": len(clusters),
        "pairs": {"true_positive": tp, "false_positive": fp, "false_negative": fn, "true_negative": tn},
        "precision": round(precision, 4), "recall_auto_merge": round(recall, 4),
        "f1": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0,
        "pairwise_false_merge_rate": round(fp / (fp + tn), 6) if fp + tn else 0.0,
        "cluster_false_merge_rate": round(impure / len(multi), 4) if multi else 0.0,
        "recall_including_review_queue": round((tp + covered) / (tp + fn), 4) if tp + fn else 1.0,
        "hard_negative_false_merges": hard_negative_merges,
        "review_items": len(output["review_queue"]),
        "shared_identifiers_flagged": len(output["shared_identifiers"]),
    }


def run_synthetic_evaluation(seed: int = 7, people: int = 60, workdir: str | None = None) -> dict:
    """End-to-end: ingest generated sources through the engine, resolve, score against labels.

    Uses the LDRM *mock* identity and case adapters, which is appropriate only
    because every input is synthetic.
    """
    from datetime import timedelta as _td
    import hashlib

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
        audit = JournalAuditAdapter(repo)
        grants = {}
        engine = UniversalIngestionEngine(auth=MockAuthAdapter(tokens={"eval-token": "inv-001"}),
                                          cases=MockCaseAdapter(), repository=repo, audit=audit,
                                          grant_lookup=grants.get, settings=TrinetraSettings(data_dir=Path(tmp)))
        try:
            jobs = {}
            for name, raw in generate(seed, people).items():
                grants[name] = AdmissionGrant(name, case, name, hashlib.sha256(raw).hexdigest(), "AUTO", "SYNTHETIC",
                                              "synthetic evaluation", "legal-001",
                                              datetime.now(timezone.utc) + _td(hours=1))
                jobs[name] = engine.submit(credential="eval-token", case_id=case, source_name=name, raw=raw,
                                           grant_id=name, wait=True)["status"]
            service = EntityResolutionService(engine)
            output = service.resolve(credential="eval-token", case_id=case)
            metrics = evaluate(output, engine.case_records(case))
            metrics.update(seed=seed, people_generated=people, ingestion=jobs, er_version=output["er_version"],
                           summary=output["summary"])
            return metrics
        finally:
            engine.shutdown()
            repo.connection.close()
