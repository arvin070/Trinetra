"""Labeled synthetic multi-domain data for the Anomaly Detection Agent (fabricated identifiers only).

Normal subjects make calls, bank transfers and internet sessions with their own scale (amounts, call
lengths and data volumes differ between people, so a case-wide threshold would mislabel heavy but
ordinary users). About 3 % of normal events fall at a random hour, so occasional night activity is
part of normal variation.

Injected anomalies (``synthetic_label`` on the record; record-level truth in ``meta['records']``,
subject-level truth in ``meta['subjects']``):

* EXTREME_AMOUNT   one transfer 25x the subject's typical amount
* LONG_CALL        one call 20x the subject's typical duration
* LARGE_UPLOAD     one session with 60x the subject's typical bytes sent
* RARE_HOUR        two transfers between 02:00 and 04:00 UTC
* BURST            ten transfers within 90 minutes
* PASS_THROUGH     three times: an incoming transfer forwarded within 3 h at 97 % of the amount
* HUB              (subject level) calls 40 distinct counterparts and pays 25 beneficiaries
* NOVEL            (subject level) 15 new counterparts in the last three weeks
* SPIKE            (subject-day level) one day with 12 extra calls

Options for robustness tests: ``heavy_tail`` (amount sigma 1.2), ``currency_mix`` (half the subjects
in USD at about 1/80 of the INR scale), ``ipdr_gap_weeks`` (no network evidence in those weeks),
``missing_amount_share`` (amount blank in that share of transfers), ``extreme_repeats`` (several
extreme amounts per EXTREME_AMOUNT subject, to test masking).
"""
from __future__ import annotations

import csv
import io
import math
import random
from datetime import datetime, timedelta, timezone

from dfap.trinetra.resolution.evaluation import FIRST, LAST

INJECTIONS = ("EXTREME_AMOUNT", "LONG_CALL", "LARGE_UPLOAD", "RARE_HOUR", "BURST", "PASS_THROUGH", "HUB", "NOVEL",
              "SPIKE")
EVENT_LABELS = ("EXTREME_AMOUNT", "LONG_CALL", "LARGE_UPLOAD", "RARE_HOUR")
PATTERN_LABELS = ("BURST", "PASS_THROUGH")
SUBJECT_LABELS = ("HUB", "NOVEL")


def _csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode()


def generate(seed=1, normal=30, weeks=12, counts=None, heavy_tail=False, currency_mix=False, ipdr_gap_weeks=(),
             missing_amount_share=0.0, extreme_repeats=1) -> tuple[dict[str, bytes], dict]:
    rng = random.Random(seed)
    counts = {"EXTREME_AMOUNT": 4, "LONG_CALL": 3, "LARGE_UPLOAD": 3, "RARE_HOUR": 3, "BURST": 2,
              "PASS_THROUGH": 2, "HUB": 2, "NOVEL": 2, "SPIKE": 2, **(counts or {})}
    start = datetime(2026, 1, 5, tzinfo=timezone.utc)
    names = [(f, l) for f in FIRST for l in LAST]
    rng.shuffle(names)
    people = []
    for i in range(normal):
        first, last = names[i]
        people.append({"id": f"A{i:03d}", "name": f"{first} {last}", "phone": f"+1555{5000000 + i:07d}",
                       "account": f"ACC{6000000 + i}", "user": f"subs{i:04d}", "ip": f"10.{i // 250}.{i % 250}.10",
                       "imei": f"35{rng.randrange(10**12, 10**13):013d}",
                       "currency": "USD" if currency_mix and i % 2 else "INR",
                       "amount_mu": rng.uniform(6.0, 9.0) - (math.log(80) if currency_mix and i % 2 else 0),
                       "amount_sigma": 1.2 if heavy_tail else 0.5, "dur_mu": rng.uniform(4.0, 5.7),
                       "bytes_mu": rng.uniform(9.5, 12.5), "call_rate": rng.uniform(1.0, 2.5),
                       "txn_rate": rng.uniform(0.4, 0.9), "net_rate": rng.uniform(1.5, 3.0),
                       "contacts": [f"+1555{rng.randrange(7000000, 7000400):07d}" for _ in range(rng.randint(5, 14))],
                       "payees": [f"ACC{rng.randrange(8000000, 8000300)}" for _ in range(rng.randint(3, 8))],
                       "sites": [f"203.0.113.{rng.randrange(1, 60)}" for _ in range(rng.randint(3, 9))], "labels": set()})
    # assign injections to distinct subjects where possible
    order = list(range(normal))
    rng.shuffle(order)
    cursor = 0
    for label in INJECTIONS:
        for _ in range(counts[label]):
            people[order[cursor % normal]]["labels"].add(label)
            cursor += 1
    cdr, bank, ipdr = [], [], []

    def hour():
        return rng.randrange(24) if rng.random() < 0.03 else rng.randrange(8, 21)

    def amount(p, factor=1.0):
        return round(math.exp(rng.gauss(p["amount_mu"], p["amount_sigma"])) * factor, 2)

    def add_bank(p, when, to, amt, label="", frm=None, name=None):
        if not label and missing_amount_share and rng.random() < missing_amount_share:
            amt = ""
        bank.append([when.isoformat(), frm or p["account"], to, amt, p["currency"], name or p["name"],
                     p["phone"] if frm is None else "", label])

    for p in people:
        for day in range(weeks * 7):
            date = start + timedelta(days=day)
            week = day // 7 + 1
            weekday = date.weekday() < 5
            for _ in range(_poisson(rng, p["call_rate"] * (1.3 if weekday else 0.6))):
                contacts = p["contacts"]
                if "HUB" in p["labels"]:
                    contacts = contacts + [f"+1555{7100000 + int(p['id'][1:]) * 100 + k:07d}" for k in range(40)]
                if "NOVEL" in p["labels"] and week > weeks - 3:
                    contacts = [f"+1555{7200000 + int(p['id'][1:]) * 100 + k:07d}" for k in range(15)]
                when = date + timedelta(hours=hour(), minutes=rng.randrange(60))
                cdr.append([when.isoformat(), p["phone"], rng.choice(contacts),
                            int(math.exp(rng.gauss(p["dur_mu"], 0.6))), p["name"], p["imei"], ""])
            for _ in range(_poisson(rng, p["txn_rate"])):
                payees = p["payees"] + ([f"ACC{8100000 + int(p['id'][1:]) * 100 + k}" for k in range(25)]
                                        if "HUB" in p["labels"] else [])
                add_bank(p, date + timedelta(hours=hour(), minutes=rng.randrange(60)), rng.choice(payees), amount(p))
            if week not in ipdr_gap_weeks:
                for _ in range(_poisson(rng, p["net_rate"])):
                    when = date + timedelta(hours=hour(), minutes=rng.randrange(60))
                    ipdr.append([when.isoformat(), p["ip"], rng.choice(p["sites"]),
                                 int(math.exp(rng.gauss(p["bytes_mu"], 0.7))),
                                 int(math.exp(rng.gauss(p["bytes_mu"] + 2, 0.7))), p["user"], p["name"], p["imei"], 443, ""])
        mid = start + timedelta(days=rng.randrange(min(28, weeks * 7 // 3), weeks * 7 - 7))
        for label in sorted(p["labels"]):
            when = mid + timedelta(hours=rng.randrange(10, 17), minutes=rng.randrange(60))
            if label == "EXTREME_AMOUNT":
                for k in range(extreme_repeats):  # >1 tests masking: several outliers in one subject's history
                    add_bank(p, when + timedelta(days=5 * k), rng.choice(p["payees"]),
                             round(math.exp(p["amount_mu"]) * 25 * (1 + 0.1 * k), 2), label)
            elif label == "LONG_CALL":
                cdr.append([when.isoformat(), p["phone"], rng.choice(p["contacts"]),
                            int(math.exp(p["dur_mu"]) * 20), p["name"], p["imei"], label])
            elif label == "LARGE_UPLOAD":
                ipdr.append([when.isoformat(), p["ip"], "198.51.100.7", int(math.exp(p["bytes_mu"]) * 60),
                             int(math.exp(p["bytes_mu"] + 2)), p["user"], p["name"], p["imei"], 443, label])
            elif label == "RARE_HOUR":
                for k in range(2):
                    night = (mid + timedelta(days=k * 9)).replace(hour=2 + k, minute=rng.randrange(60))
                    add_bank(p, night, rng.choice(p["payees"]), amount(p), label)
            elif label == "BURST":
                for k in range(10):
                    add_bank(p, when + timedelta(minutes=9 * k), f"ACC{8200000 + k}", amount(p, 0.3), label)
            elif label == "PASS_THROUGH":
                for k in range(3):
                    t = when + timedelta(days=11 * k)
                    amt = amount(p, 3)
                    add_bank(p, t, p["account"], amt, label, frm=f"ACC{8300000 + k}", name=f"Sender Ext{k}")
                    add_bank(p, t + timedelta(hours=rng.uniform(0.5, 3)), f"ACC{8400000 + k}", round(amt * 0.97, 2),
                             label)
            elif label == "SPIKE":
                spike_day = mid.replace(hour=0) + timedelta(days=3)
                for k in range(12):
                    cdr.append([(spike_day + timedelta(hours=9 + k % 9, minutes=rng.randrange(60))).isoformat(),
                                p["phone"], rng.choice(p["contacts"]), int(math.exp(rng.gauss(p["dur_mu"], 0.6))),
                                p["name"], p["imei"], label])
    files = {"anm_cdr.csv": _csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei",
                                  "synthetic_label"], cdr),
             "anm_bank.csv": _csv(["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                                   "registered_mobile", "synthetic_label"], bank),
             "anm_ipdr.csv": _csv(["timestamp", "source_ip", "destination_ip", "bytes_sent", "bytes_received",
                                   "subscriber", "subscriber_name", "imei", "destination_port", "synthetic_label"], ipdr)}
    subjects = {p["name"]: sorted(p["labels"]) for p in people}
    return files, {"subjects": subjects, "people": [{k: v for k, v in p.items() if k not in {"labels"}}
                                                    for p in people], "counts": counts}


def _poisson(rng, lam):
    limit, k, prod = math.exp(-lam), 0, 1.0
    while True:
        prod *= rng.random()
        if prod <= limit:
            return k
        k += 1
