"""Synthetic material for the Legal Data Request Agent (fabricated data only).

* ``TEST_TEMPLATE``: a template for the fictitious jurisdiction ``SYNTHETIC-TEST``. Its "legal basis" is
  explicitly marked as test text: it cites no real law and must never be used for a real request.
* ``response_for``: a provider-style response file for a request's targets and periods, built from
  reserved test identifiers, optionally with one record outside the approved period (to show the scope check).
"""
from __future__ import annotations

import csv
import io
import random
from datetime import timedelta

from dfap.trinetra.ldra.analysis import parse

TEST_TEMPLATE = {
    "title": "Synthetic test request (fictitious jurisdiction)", "jurisdiction": "SYNTHETIC-TEST",
    "dataset_types": ["BANK", "CDR", "IPDR", "SOCIAL"], "language": "en",
    "sections": [
        {"key": "request", "heading": "Request to {recipient_name}",
         "body": "For case {case_reference}, request {request_number} (version {request_version}) asks for the "
                 "{dataset_type} records described in the scope section, for {period_start} to {period_end} (UTC)."},
        {"key": "minimisation", "heading": "Data minimisation",
         "body": "Provide only the listed categories for the listed identifiers and period. Do not provide content of "
                 "communications."}],
    "legal_basis": {"text": "SYNTHETIC TEST TEXT - NOT A LEGAL BASIS. In a real deployment an administrator enters the "
                            "jurisdiction's legal basis here and a legal officer reviews it.",
                    "references": ["SYNTHETIC-REFERENCE-ONLY"]},
    "notes": "Test fixture for TRINETRA M10. Not legally reviewed for any real jurisdiction.",
}

TEST_AUTHORIZATION = {"authority_type": "COURT_ORDER", "authority_reference": "SYNTHETIC-ORDER-0001",
                      "issuing_authority": "Synthetic Test Court (fictitious)"}


def response_for(content: dict, *, seed=11, per_day=3, out_of_scope=True) -> tuple[str, bytes]:
    """A CDR or bank response covering the request's targets and periods (synthetic)."""
    rng = random.Random(seed)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    cdr = content["dataset_type"] == "CDR"
    w.writerow(["timestamp", "caller_num", "receiver_num", "duration_sec", "imei"] if cdr else
               ["timestamp", "sender_acc", "beneficiary_acc", "amount", "currency"])
    last = None
    for t in content["targets"]:
        start, end = parse(t["start_time"]), parse(t["end_time"])
        day = start
        while day < end:
            for _ in range(per_day):
                when = day + timedelta(hours=rng.randrange(8, 20), minutes=rng.randrange(60), seconds=rng.randrange(60))
                if when >= end:
                    continue
                stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
                if cdr:
                    caller = t["target_value"] if t["target_type"] == "PHONE_NUMBER" else f"+1555619{rng.randrange(1000):04d}"
                    imei = t["target_value"] if t["target_type"] == "IMEI" else ""
                    w.writerow([stamp, caller, f"+1555619{rng.randrange(1000):04d}", rng.randrange(20, 600), imei])
                else:
                    w.writerow([stamp, t["target_value"], f"ACC79{rng.randrange(100000):05d}", rng.randrange(100, 5000),
                                "INR"])
                last = (t, when)
            day += timedelta(days=1)
    if out_of_scope and last:
        t, when = last
        late = (parse(t["end_time"]) + timedelta(days=2, hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        w.writerow([late, t["target_value"], "+15556199999", 60, ""] if cdr else
                   [late, t["target_value"], "ACC7999999", 100, "INR"])
    name = "ldra_response_cdr.csv" if cdr else "ldra_response_bank.csv"
    return name, buf.getvalue().encode()
