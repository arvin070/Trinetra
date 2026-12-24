"""Labeled synthetic activity datasets for the Behaviour Analysis Agent (fabricated identifiers only).

Scenarios (ground truth in ``synthetic_truth_id`` and in the returned ``truth`` map):

* STABLE    Poisson calls per day with a weekday rhythm and office-hour concentration (null cases:
            any change finding on these is a false positive)
* CHANGE    call volume multiplies by ``change_factor`` from ``change_week`` (true change)
* DROP      call volume falls to a fifth from ``change_week`` (true change, decrease)
* SPARSE    a handful of events (baseline must be INSUFFICIENT_DATA)
* SEQUENCE  repeatedly calls one counterpart and transfers money to another within a few hours
* case-level ``gap_weeks``: the CDR source has no records at all in those weeks (missing evidence,
            must not read as a decrease)
* case-level ``second_operator_week``: a second CDR source starts and adds records for every
            STABLE subject (collection change, must be reported as UNCERTAIN, not as behaviour)
"""
from __future__ import annotations

import csv
import io
import random
from datetime import datetime, timedelta, timezone

from dfap.trinetra.resolution.evaluation import FIRST, LAST


def _csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode()


def generate(seed=3, stable=12, changed=3, dropped=2, weeks=16, change_week=9, change_factor=3.0, rate=1.5,
             gap_weeks=(), second_operator_week=None, sparse=1, sequence=1) -> tuple[dict[str, bytes], dict]:
    rng = random.Random(seed)
    start = datetime(2026, 1, 5, tzinfo=timezone.utc)  # a Monday
    names = [(f, l) for f in FIRST for l in LAST]
    rng.shuffle(names)
    people, truth = [], {}
    plan = [("STABLE", stable), ("CHANGE", changed), ("DROP", dropped), ("SPARSE", sparse), ("SEQUENCE", sequence)]
    for scenario, count in plan:
        for _ in range(count):
            i = len(people)
            first, last = names[i]
            pid = f"B{i:03d}"
            people.append({"id": pid, "name": f"{first} {last}", "phone": f"+1555{3000000 + i:07d}",
                           "account": f"ACC{4000000 + i}", "scenario": scenario})
            truth[pid] = scenario
    cdr, cdr2, bank = [], [], []
    peer = "+15559000001"
    for p in people:
        for day in range(weeks * 7):
            date = start + timedelta(days=day)
            week = day // 7 + 1
            if week in gap_weeks:
                continue
            lam = rate * (1.4 if date.weekday() < 5 else 0.4)
            if p["scenario"] == "CHANGE" and week >= change_week:
                lam *= change_factor
            if p["scenario"] == "DROP" and week >= change_week:
                lam *= 0.2
            if p["scenario"] == "SPARSE":
                lam = 0.02
            n = _poisson(rng, lam)
            for _ in range(n):
                hour = rng.choice([9, 10, 11, 12, 14, 15, 16, 17]) if rng.random() < 0.85 else rng.randrange(24)
                when = date + timedelta(hours=hour, minutes=rng.randrange(60))
                cdr.append([when.isoformat(), p["phone"], f"+1555{rng.randrange(8000000, 8000050):07d}",
                            rng.randrange(10, 600), p["name"], p["id"]])
            if second_operator_week and week >= second_operator_week and p["scenario"] == "STABLE":
                for _ in range(_poisson(rng, lam)):  # the new operator's records double the case-wide volume
                    when = date + timedelta(hours=rng.choice([10, 11, 15, 16]), minutes=rng.randrange(60))
                    cdr2.append([when.isoformat(), p["phone"], f"+1555{rng.randrange(8000000, 8000050):07d}",
                                 rng.randrange(10, 600), p["name"], p["id"]])
            if p["scenario"] == "SEQUENCE" and date.weekday() == 2:  # Wednesday: call then transfer
                when = date + timedelta(hours=10)
                cdr.append([when.isoformat(), p["phone"], peer, 120, p["name"], p["id"]])
                bank.append([(when + timedelta(hours=2)).isoformat(), p["account"], "ACC9900001", 15000, "INR",
                             p["name"], p["phone"], p["id"]])
            elif rng.random() < 0.05:
                when = date + timedelta(hours=rng.randrange(9, 18))
                bank.append([when.isoformat(), p["account"], f"ACC{rng.randrange(9000000, 9000100)}",
                             rng.randrange(100, 9000), "INR", p["name"], p["phone"], p["id"]])
    files = {"beh_cdr.csv": _csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name",
                                  "synthetic_truth_id"], cdr),
             "beh_bank.csv": _csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                                   "registered_mobile", "synthetic_truth_id"], bank)}
    if cdr2:
        files["beh_cdr_operator2.csv"] = _csv(["timestamp", "caller_num", "receiver_num", "duration_sec",
                                               "caller_name", "synthetic_truth_id"], cdr2)
    return files, {"truth": truth, "change_week": change_week, "people": people, "start": start.isoformat()}


def _poisson(rng, lam):
    if lam <= 0:
        return 0
    import math
    limit, k, prod = math.exp(-lam), 0, 1.0
    while True:
        prod *= rng.random()
        if prod <= limit:
            return k
        k += 1
