"""Fictional financial-fraud investigation dataset for the final demonstration (program Module 18, M18.11).

EVERYTHING HERE IS FICTIONAL. Names are invented, phone numbers use the reserved +1-555 range, IP addresses are
RFC 5737 documentation ranges, e-mail domains are ``example.test``, accounts use the ``FRD`` prefix. No real
person's data is used.

Scenario: an "investment opportunity" fraud. An organiser recruits two money mules over social media; victims
are persuaded by phone to transfer money to mule A, who forwards most of it to a cash-out account; mule B handles a
second victim. Five sources with deliberate investigative difficulties:

=====================  ================================================================================
fraud_cdr.csv          calls (all parties, 28 days); **missing evidence**: no records on days 15-17
fraud_bank.csv         transfers in local time (Asia/Kolkata); **statistical anomalies**: a 6-transfer burst
                       within 40 min, pass-through (received then forwarded within 2 h), one extreme amount;
                       **missing evidence**: 2 rows without a usable date
fraud_ipdr.csv         internet sessions (Europe/London); **ambiguous relationship**: organiser and mule A share
                       a NAT address; mule logins at 03:00
fraud_social.csv       social-media messages and profile data; **conflicting identifiers**: mule B's profile
                       phone differs from the bank's registered mobile; recruitment messages
fraud_email.jsonl      e-mails between the organiser and the mules
=====================  ================================================================================

**Ambiguous identity**: two different people are both named "Ravi Kumar" (a victim and an unrelated
background subscriber) - entity resolution must not merge them blindly.

**Simulated authorized responses** come from ``dfap.trinetra.ldra.synthetic.response_for`` once a legal request
for the missing CDR period has been approved and recorded as manually issued.
"""
from __future__ import annotations

import csv
import io
import json
import random
import zlib
from datetime import datetime, timedelta, timezone

IST = timedelta(hours=5, minutes=30)
START = datetime(2026, 11, 2, tzinfo=timezone.utc)
DAYS = 28
GAP_DAYS = (15, 16, 17)

PEOPLE = [
    # key, name, role, phone, account, ip, handle, email
    ("ORG", "Mira Castellan", "organiser", "+15557000001", "FRD7000001", "203.0.113.10", "mira_c", "mira.castellan@example.test"),
    ("MULE_A", "Tomas Wexley", "mule A", "+15557000002", "FRD7000002", "203.0.113.10", "t_wexley", "t.wexley@example.test"),
    ("MULE_B", "Ines Varga", "mule B", "+15557000003", "FRD7000003", "198.51.100.33", "ines_v", "ines.varga@example.test"),
    ("CASHOUT", "Oren Kalb", "cash-out", "+15557000004", "FRD7000004", "198.51.100.44", "okalb", "oren.kalb@example.test"),
    ("V1", "Lena Hartwig", "victim", "+15557000011", "FRD7000011", "192.0.2.11", "lena_h", "lena.hartwig@example.test"),
    ("V2", "Paul Ostrander", "victim", "+15557000012", "FRD7000012", "192.0.2.12", "paul_o", "paul.ostrander@example.test"),
    ("V3", "Greta Moll", "victim", "+15557000013", "FRD7000013", "192.0.2.13", "greta_m", "greta.moll@example.test"),
    ("V4", "Ravi Kumar", "victim", "+15557000014", "FRD7000014", "192.0.2.14", "ravi_k", "ravi.kumar@example.test"),
    ("B1", "Ravi Kumar", "unrelated namesake", "+15557000021", "FRD7000021", "192.0.2.21", "rkumar_tech", "r.kumar@example.test"),
    ("B2", "Selma Ardent", "background", "+15557000022", "FRD7000022", "192.0.2.22", "selma_a", "selma.ardent@example.test"),
    ("B3", "Jonas Prell", "background", "+15557000023", "FRD7000023", "192.0.2.23", "jprell", "jonas.prell@example.test"),
    ("B4", "Aiko Tanner", "background", "+15557000024", "FRD7000024", "192.0.2.24", "aiko_t", "aiko.tanner@example.test"),
]
CONFLICTING_PROFILE_PHONE = "+15557000099"   # mule B's social profile phone (bank says +15557000003)


def _csv(header, rows) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode()


def _imei(key: str) -> str:
    """Deterministic fictional 15-digit handset identifier (not a valid real IMEI allocation)."""
    return "35" + str(zlib.crc32(key.encode()) * 7919 % 10**13).zfill(13)


def _z(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def generate(seed: int = 18) -> tuple[dict, dict]:
    """Returns ({file name: (bytes, ingestion options)}, ground truth)."""
    rng = random.Random(seed)
    P = {p[0]: dict(zip(("key", "name", "role", "phone", "account", "ip", "handle", "email"), p)) for p in PEOPLE}
    cdr, bank, ipdr, social, mail = [], [], [], [], []
    truth = {"people": {k: {"name": v["name"], "role": v["role"]} for k, v in P.items()}, "burst": [],
             "pass_through": [], "extreme_amount": None, "gap_days": [], "shared_ip": P["ORG"]["ip"],
             "conflicting_identifier": {"person": P["MULE_B"]["name"], "bank_mobile": P["MULE_B"]["phone"],
                                        "social_phone": CONFLICTING_PROFILE_PHONE},
             "namesakes": [P["V4"]["name"], "V4 and B1 are different people"]}
    everyone = list(P)

    def call(t, a, b, dur):
        cdr.append([_z(t), P[a]["phone"], P[b]["phone"], dur, P[a]["name"], _imei(a)])

    for day in range(DAYS):
        if day + 1 in GAP_DAYS:   # missing evidence: the operator export has no records for these days
            continue
        base = START + timedelta(days=day)
        for a in everyone:   # background calling
            for _ in range(rng.randint(0, 2)):
                b = rng.choice([x for x in everyone if x != a])
                call(base + timedelta(hours=rng.randrange(8, 21), minutes=rng.randrange(60)), a, b, rng.randrange(20, 600))
        if day % 3 == 0:   # organiser coordinates the mules
            for m in ("MULE_A", "MULE_B", "CASHOUT"):
                call(base + timedelta(hours=10, minutes=rng.randrange(30)), "ORG", m, rng.randrange(60, 300))
    truth["gap_days"] = [(START + timedelta(days=d - 1)).date().isoformat() for d in GAP_DAYS]

    def transfer(t, a, b, amount, note=""):
        local = (t + IST).strftime("%Y-%m-%d %H:%M")   # bank exports local time (declared Asia/Kolkata)
        bank.append([local, P[a]["account"], P[b]["account"], f"{amount:.2f}", "INR", P[a]["name"], P[a]["phone"],
                     P[b]["name"]])

    for day in range(DAYS):   # ordinary transfers among background subscribers
        for _ in range(rng.randint(1, 3)):
            a, b = rng.sample(["B1", "B2", "B3", "B4", "V1", "V2", "V3", "V4"], 2)
            transfer(START + timedelta(days=day, hours=rng.randrange(9, 18), minutes=rng.randrange(60)), a, b,
                     round(rng.lognormvariate(8.0, 0.5), 2))
    # the mules' ordinary banking (a baseline the detectors compare against): about one small payment a day
    for day in range(1, DAYS, 1):
        for m in ("MULE_A", "MULE_B"):
            if rng.random() < 0.8:
                transfer(START + timedelta(days=day, hours=rng.randrange(9, 20), minutes=rng.randrange(60)), m,
                         rng.choice(["B2", "B3", "B4"]), round(rng.lognormvariate(7.0, 0.4), 2))

    def forward(t_in, mule, amount, delay_minutes):   # each deposit forwarded to the cash-out account, 5% kept
        t = t_in + timedelta(minutes=delay_minutes)
        transfer(t, mule, "CASHOUT", round(amount * 0.95, 2))
        truth["pass_through"].append({"mule": P[mule]["name"], "received": amount, "forwarded": round(amount * 0.95, 2),
                                      "after_minutes": delay_minutes})

    # victim V1: persuaded by phone, then 6 transfers to mule A within 35 minutes (burst), each forwarded
    t0 = START + timedelta(days=5, hours=11)
    call(t0 - timedelta(minutes=25), "MULE_A", "V1", 840)
    for i in range(6):
        t, amount = t0 + timedelta(minutes=7 * i), 45000 + 1000 * i
        transfer(t, "V1", "MULE_A", amount)
        truth["burst"].append(_z(t))
        forward(t, "MULE_A", amount, 90 + 11 * i)
    # victim V2: one extreme amount to mule B, forwarded
    tx = START + timedelta(days=9, hours=14, minutes=5)
    call(tx - timedelta(hours=2), "ORG", "V2", 1200)
    transfer(tx, "V2", "MULE_B", 480000)
    truth["extreme_amount"] = {"amount": 480000, "from": P["V2"]["name"], "to": P["MULE_B"]["name"], "at": _z(tx)}
    forward(tx, "MULE_B", 480000, 150)
    # victims V3 and V4: smaller transfers, also forwarded
    for victim, mule, day, amount in (("V3", "MULE_A", 12, 72000), ("V4", "MULE_B", 20, 38000)):
        t = START + timedelta(days=day, hours=10 + day % 5)
        transfer(t, victim, mule, amount)
        forward(t, mule, amount, 120)
    # missing evidence: two rows whose date is unusable in the export
    bank.append(["", P["V3"]["account"], P["MULE_A"]["account"], "15000.00", "INR", P["V3"]["name"], P["V3"]["phone"],
                 P["MULE_A"]["name"]])
    bank.append(["31/02/2026 10:00", P["V4"]["account"], P["MULE_B"]["account"], "9000.00", "INR", P["V4"]["name"],
                 P["V4"]["phone"], P["MULE_B"]["name"]])

    def session(t, who, dst, sent, recv):
        local = (t + timedelta(hours=0)).strftime("%Y-%m-%d %H:%M:%S")   # Europe/London = UTC in November
        ipdr.append([local, P[who]["ip"], dst, sent, recv, P[who]["name"], _imei(who)])

    for day in range(DAYS):
        for who in everyone:
            for _ in range(rng.randint(1, 2)):
                session(START + timedelta(days=day, hours=rng.randrange(7, 23), minutes=rng.randrange(60)), who,
                        f"198.51.100.{rng.randrange(150, 200)}", rng.randrange(1000, 90000), rng.randrange(1000, 900000))
        if day in (5, 9, 12):   # mules log in to the banking portal at 03:00 from the shared address
            session(START + timedelta(days=day, hours=3, minutes=rng.randrange(10)), "MULE_A", "198.51.100.250",
                    4200, 88000)
            session(START + timedelta(days=day, hours=3, minutes=rng.randrange(10, 20)), "ORG", "198.51.100.250",
                    3900, 76000)

    for day in range(0, DAYS, 2):
        t = START + timedelta(days=day, hours=rng.randrange(9, 22))
        a, b = rng.sample(["B2", "B3", "B4", "V1", "V2", "V3"], 2)
        social.append([_z(t), "@" + P[a]["handle"], "@" + P[b]["handle"], "X", P[a]["name"], P[a]["phone"], P[a]["ip"]])
    for i, m in enumerate(("MULE_A", "MULE_B", "CASHOUT")):   # recruitment messages from the organiser
        t = START + timedelta(days=1 + i, hours=20)
        social.append([_z(t), "@" + P["ORG"]["handle"], "@" + P[m]["handle"], "X", P["ORG"]["name"], P["ORG"]["phone"],
                       P["ORG"]["ip"]])
    # conflicting identifier: mule B's profile shows a different phone from the bank's registered mobile
    social.append([_z(START + timedelta(days=3, hours=21)), "@" + P["MULE_B"]["handle"], "@" + P["ORG"]["handle"], "X",
                   P["MULE_B"]["name"], CONFLICTING_PROFILE_PHONE, P["MULE_B"]["ip"]])

    for i, m in enumerate(("MULE_A", "MULE_B")):
        mail.append({"sent_at": _z(START + timedelta(days=2 + i, hours=9)), "from": f"{P['ORG']['name']} <{P['ORG']['email']}>",
                     "to": P[m]["email"], "message_id": f"<fraud{i}@example.test>", "subject": "onboarding",
                     "sender_ip": P["ORG"]["ip"]})
    mail.append({"sent_at": _z(START + timedelta(days=6, hours=8)), "from": P["MULE_A"]["email"],
                 "to": P["ORG"]["email"], "message_id": "<fraud9@example.test>", "subject": "done",
                 "sender_ip": P["MULE_A"]["ip"]})

    files = {
        "fraud_cdr.csv": (_csv(["timestamp", "caller_num", "receiver_num", "duration_sec", "caller_name", "imei"], cdr), {}),
        "fraud_bank.csv": (_csv(["date", "sender_acc", "beneficiary_acc", "amount", "currency", "sender_name",
                                 "registered_mobile", "beneficiary_name"], bank), {"source_timezone": "Asia/Kolkata"}),
        "fraud_ipdr.csv": (_csv(["timestamp", "source_ip", "destination_ip", "bytes_sent", "bytes_received",
                                 "subscriber_name", "imei"], ipdr), {"source_timezone": "Europe/London"}),
        "fraud_social.csv": (_csv(["timestamp", "user_handle", "target_handle", "platform", "display_name", "phone",
                                   "ip"], social), {}),
        "fraud_email.jsonl": ("\n".join(json.dumps(m) for m in mail).encode() + b"\n", {}),
    }
    truth["records_generated"] = {"cdr": len(cdr), "bank": len(bank), "ipdr": len(ipdr), "social": len(social),
                                  "email": len(mail)}
    return files, truth


__all__ = ["generate", "PEOPLE", "CONFLICTING_PROFILE_PHONE", "GAP_DAYS"]
