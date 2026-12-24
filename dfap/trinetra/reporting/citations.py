"""Evidence citation engine (program Module 12, M12.04).

Every claim a report makes is a *statement* tied to *citations*. A citation names one evidence item and,
where the claim rests on a record, the record (id, index in its source, row SHA-256). The engine:

* validates each citation against the case store and a fresh integrity verification (through the Module 11
  Evidence Verification service, so the rules are the same ones findings verification uses);
* checks that the identifiers a statement mentions (phone numbers, accounts, IP addresses, e-mail addresses,
  IMEIs and person names known to the case) actually occur in the records it cites; and
* flags statements that cite nothing, cite invalid references, or mention identifiers its records lack.

A verified citation proves existence and integrity of the cited record, never the truth of the statement.
"""
from __future__ import annotations

import json
import re

from dfap.trinetra.reporting.model import CLAIM_CLASSES, LIMITS

_PHONE = re.compile(r"(?<![\w.,])\+?\d[\d\s().-]{6,}\d(?![\d.,]?\d|[A-Za-z])")   # not inside ids such as ENT-AB4521915C
_DECIMAL = re.compile(r"\d+[.,]\d+")
_ACCOUNT = re.compile(r"\b[A-Z]{2,5}\d{5,}\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_DATE_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def identifier_tokens(text: str, known_names=()) -> set[tuple[str, str]]:
    """(kind, normalized value) pairs for identifiers mentioned in ``text``."""
    out = set()
    for m in _EMAIL.finditer(text):
        out.add(("EMAIL", m.group(0).lower()))
    for m in _IPV4.finditer(text):
        out.add(("IP", m.group(0)))
    for m in _ACCOUNT.finditer(text):
        out.add(("ACCOUNT", m.group(0).upper()))
    scrubbed = _IPV4.sub(" ", _EMAIL.sub(" ", text))
    for m in _PHONE.finditer(scrubbed):
        raw = m.group(0)
        if _DATE_LIKE.match(raw.strip()) or ":" in raw or _DECIMAL.fullmatch(raw.strip()):
            continue
        d = _digits(raw)
        if 7 <= len(d) <= 17:
            out.add(("NUMBER", d))
    low = text.lower()
    for name in known_names:
        if len(name) >= 4 and re.search(r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)", low):
            out.add(("NAME", name.lower()))
    return out


def record_tokens(record: dict) -> set[tuple[str, str]]:
    out = set()
    for ident in record.get("identifiers", []):
        for v in (ident.get("value"), ident.get("original")):
            if not isinstance(v, str) or not v:
                continue
            if "@" in v:
                out.add(("EMAIL", v.lower()))
            if _IPV4.fullmatch(v):
                out.add(("IP", v))
            if _ACCOUNT.fullmatch(v.upper()):
                out.add(("ACCOUNT", v.upper()))
            d = _digits(v)
            if 7 <= len(d) <= 17:
                out.add(("NUMBER", d))
    for name in record.get("names", []):
        for v in (name.get("value"), name.get("original")):
            if isinstance(v, str) and v:
                out.add(("NAME", v.lower()))
    return out


class CitationEngine:
    def __init__(self, verification, case_id: str, *, known_names=None, integrity_cache: dict | None = None):
        """``known_names`` and ``integrity_cache`` let a caller reuse values it already holds (M16); by default
        both are computed fresh, exactly as before."""
        self.verification, self.case_id = verification, case_id
        self.repository = verification.repository
        self._integrity_cache: dict[str, str] = integrity_cache if integrity_cache is not None else {}
        self._records: dict[str, dict] = {}
        self._evidence: dict[str, dict] = {}
        self.citations: dict[tuple, dict] = {}   # key -> citation entry
        self._load_evidence()
        self.known_names = list(known_names) if known_names is not None else self._case_names()

    def _db(self):
        return self.repository.connection

    def _load_evidence(self):
        with self.repository.lock:
            for r in self._db().execute("SELECT evidence_id, source_name, source_sha256, size_bytes, detected_domain, "
                                        "status, received_at FROM trinetra_evidence WHERE case_id=?",
                                        (self.case_id,)):
                self._evidence[r["evidence_id"]] = dict(r)

    def _case_names(self) -> list[str]:
        names = set()
        with self.repository.lock:
            for (rec,) in self._db().execute("SELECT record FROM trinetra_records WHERE case_id=?", (self.case_id,)):
                for n in json.loads(rec).get("names", []):
                    if isinstance(n.get("value"), str) and len(n["value"]) >= 4:
                        names.add(n["value"])
        return sorted(names, key=lambda s: (-len(s), s))

    def evidence(self, evidence_id) -> dict | None:
        return self._evidence.get(evidence_id)

    def _record(self, record_id) -> dict | None:
        if record_id not in self._records:
            with self.repository.lock:
                row = self._db().execute("SELECT record_id, evidence_id, record_index, row_sha256, domain, occurred_at, "
                                         "record FROM trinetra_records WHERE case_id=? AND record_id=?",
                                         (self.case_id, record_id)).fetchone()
            self._records[record_id] = None if row is None else {**dict(row), "record": json.loads(row["record"])}
        return self._records[record_id]

    def cite(self, ref: dict) -> dict:
        """Validate one evidence reference and return its citation entry (deduplicated by reference)."""
        key = (ref.get("evidence_id"), ref.get("record_id"), ref.get("row_sha256"), ref.get("artifact"))
        if key in self.citations:
            return self.citations[key]
        check = self.verification._check_ref(self.case_id, {**ref, "case_id": ref.get("case_id") or self.case_id},
                                             self._integrity_cache)
        ev = self._evidence.get(ref.get("evidence_id")) or {}
        rec = self._record(ref["record_id"]) if ref.get("record_id") else None
        entry = {"citation_id": f"C-{len(self.citations) + 1:05d}", "evidence_id": ref.get("evidence_id"),
                 "source_name": ev.get("source_name"), "source_sha256": ev.get("source_sha256"),
                 "record_id": ref.get("record_id"), "artifact": ref.get("artifact"),
                 "row_sha256": (rec or {}).get("row_sha256") or ref.get("row_sha256"),
                 "record_index": (rec or {}).get("record_index"),
                 "source_pointer": ((rec or {}).get("record") or {}).get("pointer"),
                 "domain": (rec or {}).get("domain") or ev.get("detected_domain"),
                 "occurred_at": (rec or {}).get("occurred_at"),
                 "integrity": check.get("integrity"), "issues": check["issues"],
                 "status": "VERIFIED" if not check["issues"] else "INVALID",
                 "record_api": (f"/api/trinetra/v1/cases/{self.case_id}/records?evidence_id={ref.get('evidence_id')}"
                                if ref.get("evidence_id") else None)}
        self.citations[key] = entry
        return entry

    def tokens_for(self, citations: list[dict]) -> set[tuple[str, str]]:
        out = set()
        for c in citations:
            if c.get("record_id"):
                rec = self._record(c["record_id"])
                if rec is not None:
                    out |= record_tokens(rec["record"])
        return out

    def assess(self, text: str, classification: str, refs: list[dict]) -> dict:
        """Cite ``refs`` for a statement and report whether the statement is supported."""
        cites = [self.cite(r) for r in refs[:LIMITS["citations_per_statement"]]]
        flags = []
        if classification in CLAIM_CLASSES:
            if not cites:
                flags.append("NO_CITATION")
            bad = sorted({i for c in cites for i in c["issues"]})
            flags += [f"CITATION_{i}" for i in bad]
            mentioned = identifier_tokens(text, self.known_names)
            record_level = [c for c in cites if c.get("record_id")]
            if mentioned and record_level:
                available = self.tokens_for(record_level)
                missing = sorted(v for k, v in mentioned if (k, v) not in available)
                if missing:
                    flags.append("IDENTIFIER_NOT_IN_CITED_RECORDS")
                    return {"citations": [c["citation_id"] for c in cites], "flags": flags,
                            "missing_identifiers": missing, "supported": False,
                            "token_check": "MISMATCH"}
                token_check = "CONSISTENT"
            elif mentioned:
                token_check = "NOT_CHECKABLE"   # evidence-level citation only
            else:
                token_check = "NO_IDENTIFIERS"
            return {"citations": [c["citation_id"] for c in cites], "flags": flags, "missing_identifiers": [],
                    "supported": not flags, "token_check": token_check}
        return {"citations": [c["citation_id"] for c in cites], "flags": flags, "missing_identifiers": [],
                "supported": True, "token_check": "NOT_APPLICABLE"}

    def table(self) -> dict:
        return {c["citation_id"]: c for c in self.citations.values()}
