"""Labeled synthetic evaluation and calibration for the Digital Footprint Fusion Agent.

The generator fabricates people (reserved 555 numbers, example.test mail,
RFC 5737 addresses) and writes CDR, two banking exports, social and e-mail
sources. Ground truth travels in a ``synthetic_truth_id`` column that fusion
never reads (it uses only normalized identifiers, names and timestamps).

True links the agent should find:
* the same phone written with and without a country code (CDR vs bank KYC);
* the same mailbox written without the dot in a bank record;
* the same account written ``ACC1234567`` and ``A/C1234567`` by two banks;
* the same person using the same address in a bank and a social record minutes apart.

Hard negatives that cause false correlations:
* a different subscriber with the same national digits under another country code;
* a different person whose KYC phone equals someone else's national digits;
* a namesake with a near-identical mailbox (same name, different person);
* two people behind one private (NAT) address active within the same window.

Labels: a POSSIBLE_SAME_IDENTIFIER pair is positive when both identifiers are
used as the acting party by the same single person, negative when their users
are disjoint, and unlabeled otherwise; a TEMPORAL_CO_OCCURRENCE pair is
positive when both records belong to the same person.
"""
from __future__ import annotations

import csv
import hashlib
import io
import random
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dfap.trinetra.fusion.calibration import PlattCalibrator
from dfap.trinetra.resolution.evaluation import FIRST, LAST

PROBABILISTIC = ("POSSIBLE_SAME_IDENTIFIER", "TEMPORAL_CO_OCCURRENCE")


def _csv(header, rows) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _name(rng, p):
    kind = rng.choices(["exact", "lower", "initial"], [6, 2, 1])[0]
    if kind == "lower":
        return f"{p['first']} {p['last']}".lower()
    if kind == "initial":
        return f"{p['first'][0]}. {p['last']}"
    return f"{p['first']} {p['last']}"


def generate(seed: int = 7, people: int = 60) -> dict[str, bytes]:
    rng = random.Random(seed)
    base = datetime(2026, 3, 1, tzinfo=timezone.utc)
    names, nationals, persons = set(), set(), []

    def new_person(pid, first=None, last=None, **extra):
        while first is None:
            f, l = rng.choice(FIRST), rng.choice(LAST)
            if (f, l) not in names:
                names.add((f, l))
                first, last = f, l
        while True:
            national = f"555{rng.randrange(10**6, 10**7)}"
            if national not in nationals:
                nationals.add(national)
                break
        n = len(persons)
        person = {"id": pid, "first": first, "last": last, "national": national, "cc": "+1",
                  "account": str(rng.randrange(10**6, 10**7)),
                  "local": f"{first.lower()}.{last.lower()}{n}", "handle": f"{first.lower()}_{last.lower()}{n}",
                  "imei": f"35{rng.randrange(10**12, 10**13)}", "ip": f"198.51.{n // 250}.{n % 250 + 1}",
                  "national_form": rng.random() < 0.6, "email_alt": rng.random() < 0.5,
                  "second_bank": rng.random() < 0.4, "kyc_phone": None, **extra}
        persons.append(person)
        return person

    for i in range(people):
        new_person(f"P{i:03d}")
    core = list(persons)
    # Hard negative: same national digits, different country code (different subscriber).
    for j, target in enumerate(core[: max(1, people // 10)]):
        new_person(f"C{j:03d}", national_form=False, email_alt=False, second_bank=False)
        persons[-1].update(national=target["national"], cc="+44")
    # Hard negative: KYC phone equals someone else's national digits (bank typo / reused number).
    plain = [p for p in core if not p["national_form"]]
    for j, target in enumerate(plain[: max(1, people // 10)]):
        decoy = new_person(f"K{j:03d}", national_form=False, email_alt=False, second_bank=False)
        decoy["kyc_phone"] = target["national"]
    # Hard negative: namesake with a near-identical mailbox.
    for j, target in enumerate(core[1: 1 + max(1, people // 15)]):
        twin = new_person(f"N{j:03d}", first=target["first"], last=target["last"], national_form=False,
                          email_alt=False, second_bank=False)
        digit = target["local"][-1]
        twin["local"] = target["local"][:-1] + ("7" if digit != "7" else "3")
    # Hard negative: pairs behind one private address, active in the same window.
    nat_pairs = []
    for j in range(max(1, people // 8)):
        a, b = core[-(2 * j + 1)], core[-(2 * j + 2)]
        a["ip"] = b["ip"] = f"10.20.{j}.1"
        nat_pairs.append((a, b))

    cdr, bank, bank2, social, mail = [], [], [], [], []
    anchor = {}
    for p in persons:
        start = base + timedelta(hours=rng.randrange(0, 500))
        anchor[p["id"]] = start
        for k in range(2):
            when = start + timedelta(hours=rng.randrange(1, 48))
            cdr.append([when.isoformat(), p["cc"] + p["national"], f"+1555{rng.randrange(10**6, 10**7)}",
                        rng.randrange(5, 600), _name(rng, p), p["imei"], p["id"]])
    for a, b in nat_pairs:  # put the two NAT users within minutes of each other
        anchor[b["id"]] = anchor[a["id"]] + timedelta(seconds=rng.randrange(120, 600))
    for p in persons:
        when = anchor[p["id"]]
        phone = p["kyc_phone"] or (p["national"] if p["national_form"] else "")
        domain = "example.test"
        email = f"{p['local'].replace('.', '')}@{domain}" if p["email_alt"] else ""
        bank.append([when.isoformat(), f"ACC{p['account']}", f"ACC{rng.randrange(10**6, 10**7)}",
                     rng.randrange(100, 90000), "INR", _name(rng, p), p["ip"], phone, email, p["id"]])
        social.append([(when + timedelta(seconds=rng.randrange(60, 800))).isoformat(), "@" + p["handle"],
                       "@news_desk", "X", _name(rng, p), p["ip"], p["id"]])
        mail.append([(when + timedelta(hours=rng.randrange(1, 200))).isoformat(),
                     f"{_name(rng, p)} <{p['local']}@example.test>", "ops@example.test",
                     f"<{p['id']}-{rng.randrange(10**8)}@example.test>", p["id"]])
        if p["second_bank"]:
            bank2.append([(when + timedelta(days=rng.randrange(1, 20))).isoformat(), f"A/C{p['account']}",
                          f"ACC{rng.randrange(10**6, 10**7)}", rng.randrange(100, 90000), "INR", _name(rng, p),
                          p["id"]])
    return {
        "fus_cdr.csv": _csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei",
                             "synthetic_truth_id"], cdr),
        "fus_bank.csv": _csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                              "ip", "registered_mobile", "email", "synthetic_truth_id"], bank),
        "fus_bank2.csv": _csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                               "synthetic_truth_id"], bank2),
        "fus_social.csv": _csv(["timestamp", "user_handle", "target_handle", "platform", "display_name", "ip",
                                "synthetic_truth_id"], social),
        "fus_mail.csv": _csv(["sent_at", "from", "to", "message_id", "synthetic_truth_id"], mail),
    }


def label_correlations(output: dict, records: list[dict]) -> list[dict]:
    """Attach ground truth to every probabilistic correlation that can be labeled."""
    from dfap.trinetra.fusion.core import identifier_key

    truth = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id") for r in records}
    owners = defaultdict(set)
    for r in records:
        for identifier in r["identifiers"]:
            if identifier["role"] == "ACTOR":
                owners[identifier_key(identifier, r)].add(truth[r["record_id"]])
    labeled = []
    for c in output["correlations"]:
        if c["type"] not in PROBABILISTIC:
            continue
        if c["type"] == "TEMPORAL_CO_OCCURRENCE":
            label = int(truth.get(c["source"]) == truth.get(c["target"]))
        else:
            a, b = owners.get(c["source"], set()), owners.get(c["target"], set())
            if not a or not b:
                continue
            if a == b and len(a) == 1:
                label = 1
            elif a.isdisjoint(b):
                label = 0
            else:
                continue
        labeled.append({"correlation_id": c["correlation_id"], "type": c["type"], "status": c["status"],
                        "belief": c["confidence"]["belief"], "label": label})
    return labeled


def score(output: dict, records: list[dict], labeled: list[dict]) -> dict:
    from dfap.trinetra.fusion.core import identifier_key

    def rate(n, d):
        return round(n / d, 4) if d else None

    positives = [x for x in labeled if x["label"] == 1]
    negatives = [x for x in labeled if x["label"] == 0]
    inferred = [x for x in labeled if x["status"] == "INFERRED"]
    by_type = {}
    for kind in PROBABILISTIC:
        rows = [x for x in labeled if x["type"] == kind]
        table = defaultdict(lambda: {"true": 0, "false": 0})
        for x in rows:
            table[x["status"]]["true" if x["label"] else "false"] += 1
        by_type[kind] = {"labeled": len(rows), "by_status": {k: dict(v) for k, v in sorted(table.items())}}
    truth = {r["record_id"]: r["raw_fields"].get("synthetic_truth_id") for r in records}
    owners = defaultdict(set)
    for r in records:
        for identifier in r["identifiers"]:
            if identifier["role"] == "ACTOR":
                owners[identifier_key(identifier, r)].add(truth[r["record_id"]])
    owned = [f for f in output["footprints"] if any(owners.get(k) for k in f["identifiers"])]
    impure = [f for f in owned if len(set().union(*(owners.get(k, set()) for k in f["identifiers"]))) > 1]
    impure_uncontested = [f for f in impure if f["status"] != "CONTESTED"]
    return {
        "labeled_correlations": len(labeled), "true_links": len(positives), "false_links": len(negatives),
        "inferred_precision": rate(sum(x["label"] for x in inferred), len(inferred)),
        "false_correlation_rate": rate(sum(1 for x in negatives if x["status"] == "INFERRED"), len(negatives)),
        "false_links_held_for_review": rate(sum(1 for x in negatives if x["status"] == "CANDIDATE"), len(negatives)),
        "false_links_rejected": rate(sum(1 for x in negatives if x["status"] == "REJECTED"), len(negatives)),
        "true_links_auto_inferred": rate(sum(1 for x in positives if x["status"] == "INFERRED"), len(positives)),
        "true_links_surfaced": rate(sum(1 for x in positives if x["status"] in {"INFERRED", "CANDIDATE"}),
                                    len(positives)),
        "true_links_rejected": rate(sum(1 for x in positives if x["status"] == "REJECTED"), len(positives)),
        "by_type": by_type,
        "footprints_with_actor": len(owned), "footprints_mixing_people": len(impure),
        "footprints_mixing_people_not_flagged_contested": len(impure_uncontested),
        "contradictions": sum(1 for c in output["correlations"] if c["status"] == "CONTRADICTED"),
    }


def run_synthetic_evaluation(seed: int = 7, people: int = 60, workdir: str | None = None,
                             calibrator: PlattCalibrator | None = None) -> dict:
    """End-to-end: ingest generated sources through the engine, fuse, label, score.

    Uses the LDRM *mock* identity and case adapters, which is appropriate only
    because every input is synthetic.
    """
    from dfap.ldrm_subsystem.integration.audit_adapter import JournalAuditAdapter
    from dfap.ldrm_subsystem.integration.auth_adapter import MockAuthAdapter
    from dfap.ldrm_subsystem.integration.case_adapter import MockCaseAdapter
    from dfap.ldrm_subsystem.persistence.repositories import SQLiteRepository
    from dfap.trinetra.config import TrinetraSettings
    from dfap.trinetra.evidence.engine import UniversalIngestionEngine
    from dfap.trinetra.fusion.service import FusionService
    from dfap.trinetra.ingestion import AdmissionGrant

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
                                              datetime.now(timezone.utc) + timedelta(hours=1))
                jobs[name] = engine.submit(credential="eval-token", case_id=case, source_name=name, raw=raw,
                                           grant_id=name, wait=True)["status"]
            output = FusionService(engine, calibrator=calibrator).run(credential="eval-token", case_id=case)
            records = engine.case_records(case)
            labeled = label_correlations(output, records)
            metrics = score(output, records, labeled)
            metrics.update(seed=seed, people_generated=people, ingestion=jobs,
                           fusion_version=output["fusion_version"], summary=output["summary"])
            return {"metrics": metrics, "labeled": labeled}
        finally:
            engine.shutdown()
            repo.connection.close()


def calibration_benchmark(train_seeds=(3, 5, 7), test_seeds=(11, 13), people: int = 60) -> dict:
    """Fit Platt calibration on training seeds and check it on held-out seeds."""
    train = [x for s in train_seeds for x in run_synthetic_evaluation(s, people)["labeled"]]
    test = [x for s in test_seeds for x in run_synthetic_evaluation(s, people)["labeled"]]
    calibrator = PlattCalibrator.fit([x["belief"] for x in train], [x["label"] for x in train],
                                     f"synthetic fusion benchmark seeds {list(train_seeds)} ({people} people)")
    held_out = calibrator.evaluate([x["belief"] for x in test], [x["label"] for x in test])
    return {"calibrator": calibrator.describe(), "parameters": {"a": calibrator.a, "b": calibrator.b},
            "train_seeds": list(train_seeds), "test_seeds": list(test_seeds), "held_out": held_out,
            "calibrated_curve": {f"{b / 10:.1f}": round(calibrator.probability(b / 10), 4) for b in range(11)},
            "_calibrator": calibrator}
