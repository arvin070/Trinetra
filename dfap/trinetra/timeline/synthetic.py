"""Synthetic multi-source case for the Timeline Reconstruction Agent (fabricated identifiers only).

Sources (returned with the ingestion options each needs):

* ``tl_operator_a.csv``   CDR with explicit UTC offsets ("Z"); no records on days 10-12 (coverage gap)
* ``tl_operator_b.csv``   CDR in naive local time with source zone Asia/Kolkata declared; it repeats some of
                         operator A's calls (same event, two sources: duplicates) and records ``conflicts``
                         of them 3 h 10 min later (unexplained conflicting timestamps)
* ``tl_handset.csv``      device-extracted call log in naive local time *without* a declared zone, repeating
                         calls from operator A: read as UTC, so it runs 5 h 30 min late (clock-offset finding)
* ``tl_bank.csv``         bank statement in local time (Asia/Kolkata declared): 3 transfers to the minute and 2
                         date-only (DAY precision), each 2 h after a call between the same parties, plus 2 rows
                         with a missing or unparseable date (untimed rows)
* ``tl_router.csv``       IPDR declared Europe/London, including 01:30 on 2026-10-25 (occurs twice: ambiguous)

Ground truth is returned in ``meta``.
"""
from __future__ import annotations

import csv
import io
import random
from datetime import datetime, timedelta, timezone

from dfap.trinetra.resolution.evaluation import FIRST, LAST

IST = timedelta(hours=5, minutes=30)


def _csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode()


def generate(seed=7, people=6, days=21, duplicates=8, conflicts=2, handset_calls=6, gap_days=(10, 11, 12)):
    rng = random.Random(seed)
    start = datetime(2026, 10, 12, tzinfo=timezone.utc)
    names = [(f, l) for f in FIRST for l in LAST]
    rng.shuffle(names)
    ppl = [{"name": f"{names[i][0]} {names[i][1]}", "phone": f"+1555{6100000 + i:07d}",
            "account": f"ACC{7100000 + i}", "ip": f"192.0.2.{10 + i}", "imei": f"35{rng.randrange(10**12, 10**13):013d}"}
           for i in range(people)]
    a_rows, calls = [], []
    for day in range(days):
        if day + 1 in gap_days:
            continue
        for p in ppl:
            for _ in range(rng.randint(1, 3)):
                q = rng.choice([x for x in ppl if x is not p])
                t = start + timedelta(days=day, hours=rng.randrange(8, 20), minutes=rng.randrange(60),
                                      seconds=rng.randrange(60))
                dur = rng.randrange(20, 900)
                calls.append((t, p, q, dur))
                a_rows.append([t.isoformat().replace("+00:00", "Z"), p["phone"], q["phone"], dur, p["name"], p["imei"]])
    picked = rng.sample(calls, duplicates + conflicts + handset_calls)
    dup_calls, conflict_calls = picked[:duplicates], picked[duplicates:duplicates + conflicts]
    handset = picked[duplicates + conflicts:]
    b_rows = []
    for t, p, q, dur in dup_calls:
        local = (t + IST).replace(tzinfo=None)
        b_rows.append([local.strftime("%Y-%m-%d %H:%M:%S"), p["phone"], q["phone"], dur, p["name"]])
    for t, p, q, dur in conflict_calls:
        local = (t + IST + timedelta(hours=3, minutes=10)).replace(tzinfo=None)
        b_rows.append([local.strftime("%Y-%m-%d %H:%M:%S"), p["phone"], q["phone"], dur, p["name"]])
    h_rows = [[(t + IST).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"), p["phone"], q["phone"], dur, p["name"],
               p["imei"]] for t, p, q, dur in handset]
    bank, sequences = [], []
    for k, (t, p, q, dur) in enumerate(rng.sample([c for c in calls if c[0].hour < 14], 5)):
        paid = t + timedelta(hours=2)
        local = (paid + IST).replace(tzinfo=None)  # the bank exports local time (declared zone), minute precision
        bank.append([local.strftime("%Y-%m-%d %H:%M") if k < 3 else local.date().isoformat(), p["account"],
                     q["account"], rng.randrange(500, 9000), "INR", p["name"], p["phone"], q["name"]])
        sequences.append({"payer": p["name"], "payee": q["name"], "call_utc": t.isoformat(),
                          "precision": "MINUTE" if k < 3 else "DAY"})
    bank.append(["", ppl[0]["account"], ppl[1]["account"], 1200, "INR", ppl[0]["name"], ppl[0]["phone"], ppl[1]["name"]])
    bank.append(["31/31/2026", ppl[2]["account"], ppl[3]["account"], 800, "INR", ppl[2]["name"], ppl[2]["phone"],
                 ppl[3]["name"]])
    router = [[(start + timedelta(days=d, hours=h)).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S"), ppl[0]["ip"],
               "198.51.100.20", rng.randrange(1000, 90000), rng.randrange(1000, 900000), ppl[0]["name"], ppl[0]["imei"]]
              for d in range(days) for h in (9, 18)]
    router.append(["2026-10-25 01:30:00", ppl[0]["ip"], "198.51.100.21", 5000, 60000, ppl[0]["name"], ppl[0]["imei"]])
    files = {
        "tl_operator_a.csv": (_csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei"],
                                   a_rows), {}),
        "tl_operator_b.csv": (_csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name"], b_rows),
                              {"source_timezone": "Asia/Kolkata"}),
        "tl_handset.csv": (_csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei"],
                                h_rows), {}),
        "tl_bank.csv": (_csv(["date", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                              "registered_mobile", "beneficiary_name"], bank), {"source_timezone": "Asia/Kolkata"}),
        "tl_router.csv": (_csv(["timestamp", "source_ip", "destination_ip", "bytes_sent", "bytes_received",
                                "subscriber_name", "imei"], router), {"source_timezone": "Europe/London"}),
    }
    meta = {"duplicates": duplicates, "conflicts": conflicts, "handset_calls": handset_calls,
            "handset_offset_seconds": IST.total_seconds(), "conflict_offset_seconds": 3 * 3600 + 600,
            "gap_days": [(start + timedelta(days=d - 1)).date().isoformat() for d in gap_days],
            "untimed_bank_rows": 2, "bank_transfers": 5, "call_then_transfer": sequences,
            "ambiguous_local": "2026-10-25 01:30:00", "people": [p["name"] for p in ppl]}
    return files, meta


def ingest(harness, files):
    from dfap.trinetra.evidence.schema import IngestionOptions
    for name, (raw, opts) in files.items():
        harness.ingest(name, raw, options=IngestionOptions(**opts))
