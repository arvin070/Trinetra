"""Role-based redaction of report content (program Module 12, M12.10).

Redaction is applied to the report *data* before anything is rendered, so a PDF, DOCX or JSON export never
contains the redacted value in any form: there is no overlay, hidden layer, comment, metadata field or
reversible encoding to recover. Policies:

* ``NONE``     - internal investigative copy. Only secrets (credentials, keys) are removed.
* ``PARTIAL``  - identifiers (phone numbers, accounts, IP and e-mail addresses, IMEIs) keep their last two
                 characters only; person names stay. For legal review.
* ``FULL``     - every person name and identifier becomes a report-local pseudonym ([PERSON-01], [PHONE-03]);
                 user ids become roles. For disclosure outside the investigating unit.

Under PARTIAL and FULL, values that could be brute-forced back to an identifier are also removed: row
SHA-256 hashes (wherever they occur) become keyed citation tokens (HMAC, checkable inside TRINETRA by an authorized user) and
content-derived ids (entity, finding, timeline and graph ids) become report-local aliases. Evidence and
record ids (derived from file hashes and row positions) stay so citations remain traceable.

Which policies a person may use depends on their role (``ROLE_POLICIES``); a request may always ask for a
stronger policy than the least-redacted one its role allows, never a weaker one.
"""
from __future__ import annotations

import hmac
import json
import re
from hashlib import sha256

from dfap.trinetra.errors import AuthorizationDenied, ValidationFailed

POLICIES = ("NONE", "PARTIAL", "FULL")
STRENGTH = {p: i for i, p in enumerate(POLICIES)}
ROLE_POLICIES = {
    "INVESTIGATOR": ("NONE", "PARTIAL", "FULL"),
    "SUPERVISOR": ("NONE", "PARTIAL", "FULL"),
    "LEGAL_OFFICER": ("PARTIAL", "FULL"),
    "ADMIN": ("PARTIAL", "FULL"),
}
DEFAULT_ROLE_POLICIES = ("FULL",)
SECRET_KEYS = re.compile(r"^(password|passwd|secret|client_secret|token|access_token|refresh_token|bearer|"
                         r"credentials?|authorization|api[_-]?key|private[_-]?key)$", re.I)
# Content-derived identifiers (uuid5 of values) that are aliased under PARTIAL and FULL.
ALIASED_ID = re.compile(r"\b(ENT|EDG|TLE|TLG|TLX|TLC|TLR|FND|FUS|COR|BHV|ANM|GAP|REV|CNF|FP|LGP|LQN|LRC)-[0-9A-F]{12,}\b")
_PHONE = re.compile(r"(?<![\w.,])\+?\d[\d\s().-]{5,}\d(?![\d.,]?\d|[A-Za-z])")
_DECIMAL = re.compile(r"\d+[.,]\d+")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6 = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b")
_ACCOUNT = re.compile(r"\b[A-Z]{2,5}\d{5,}\b")
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}([T ][\d:.]+)?(Z|[+-]\d{2}:?\d{2})?")
_HEX64 = re.compile(r"\b[0-9a-f]{64}\b")
_SAFE_ID = re.compile(r"(?<![\w+])[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")
KEEP_HASH_KEYS = {"custody_head", "head", "subject_sha256", "source_sha256", "document_sha256", "content_sha256", "manifest_sha256", "file_sha256",
                  "result_sha256", "output_sha256", "records_digest", "head_hash", "bundle_sha256"}


def allowed_policies(user) -> tuple[str, ...]:
    return ROLE_POLICIES.get(getattr(user, "role", None), DEFAULT_ROLE_POLICIES)


def choose_policy(user, requested: str | None, minimum: str | None = None) -> str:
    allowed = allowed_policies(user)
    floor = max([allowed[0], minimum or "NONE"], key=STRENGTH.get)
    if requested is None:
        return floor
    if requested not in POLICIES:
        raise ValidationFailed(f"redaction must be one of {list(POLICIES)}")
    if STRENGTH[requested] < STRENGTH[floor]:
        raise AuthorizationDenied(f"Your role may not export a report with redaction weaker than {floor}")
    return requested


def _mask_tail(value: str) -> str:
    keep = re.sub(r"[^0-9A-Za-z]", "", value)[-2:]
    return "*" * 6 + keep


class Redactor:
    def __init__(self, policy: str, sensitive: dict[str, str], *, token_key: bytes | None, users: dict | None = None,
                 row_hashes=frozenset()):
        """``sensitive`` maps known values (names, identifiers from the case's records) to their category."""
        if policy not in POLICIES:
            raise ValidationFailed(f"redaction must be one of {list(POLICIES)}")
        self.policy, self.token_key, self.users = policy, token_key or b"", users or {}
        self.row_hashes = frozenset(row_hashes)
        self.sensitive = {v: c for v, c in sensitive.items() if isinstance(v, str) and len(v.strip()) >= 3}
        # longest first so a full name is replaced before any part of it
        self._known = sorted(self.sensitive, key=lambda s: (-len(s), s))
        self._known_re = (re.compile("|".join(re.escape(v) for v in self._known), re.I)
                          if self._known else None)
        # FULL also removes a name's parts ("Sato" of "Hugo Sato"), matched case-sensitively as words
        parts = sorted({p for v, c in self.sensitive.items() if c == "PERSON" for p in v.split()
                        if len(p) >= 4 and p[:1].isupper()}, key=lambda x: (-len(x), x))
        self._parts_re = (re.compile(r"\b(" + "|".join(re.escape(p) for p in parts) + r")\b")
                          if parts and policy == "FULL" else None)
        self.pseudonyms: dict[tuple[str, str], str] = {}
        self.aliases: dict[str, str] = {}
        self.counts = {"values": 0, "hashes": 0, "ids": 0, "secrets": 0, "users": 0}

    # ------------------------------------------------------------------ primitives
    def _pseudonym(self, category: str, value: str) -> str:
        key = (category, re.sub(r"\W", "", value.lower()))
        if key not in self.pseudonyms:
            n = sum(1 for c, _ in self.pseudonyms if c == category) + 1
            self.pseudonyms[key] = f"[{category}-{n:02d}]"
        return self.pseudonyms[key]

    def _value(self, category: str, value: str) -> str:
        self.counts["values"] += 1
        if self.policy == "FULL":
            return self._pseudonym(category, value)
        if category == "PERSON":
            return value
        return _mask_tail(value)

    def token(self, record_id: str | None, row_sha256: str | None) -> str | None:
        if not row_sha256:
            return None
        return "CT-" + hmac.new(self.token_key, f"citation:{record_id}:{row_sha256}".encode(), sha256).hexdigest()[:32]

    def _alias(self, ident: str) -> str:
        if ident not in self.aliases:
            prefix = ident.split("-", 1)[0]
            self.aliases[ident] = f"{prefix}-R{len(self.aliases) + 1:05d}"
            self.counts["ids"] += 1
        return self.aliases[ident]

    def text(self, s: str) -> str:
        if self.policy == "NONE" or not s:
            return s
        protected = {}

        def protect(m):   # timestamps and TRINETRA ids (case, evidence, record, report) are not identifiers
            k = f"\x00{len(protected)}\x00"
            protected[k] = m.group(0)
            return k
        s = ALIASED_ID.sub(lambda m: self._alias(m.group(0)), s)
        if self._known_re is not None:
            s = self._known_re.sub(lambda m: self._value(self._category(m.group(0)), m.group(0)), s)
        if self._parts_re is not None:
            s = self._parts_re.sub(lambda m: self._value("PERSON", m.group(0)), s)
        # 64-hex values: row hashes (brute-forceable from a row's fields) are removed; whole-file and content
        # hashes are kept (protected from the digit patterns below)
        s = _HEX64.sub(lambda m: self._hash(m.group(0)) if m.group(0) in self.row_hashes else protect(m), s)
        s = _ISO_TIME.sub(protect, s)
        s = _SAFE_ID.sub(protect, s)
        s = _EMAIL.sub(lambda m: self._value("EMAIL", m.group(0)), s)
        s = _IPV6.sub(lambda m: self._value("IP", m.group(0)), s)
        s = _IPV4.sub(lambda m: self._value("IP", m.group(0)), s)
        s = _ACCOUNT.sub(lambda m: self._value("ACCOUNT", m.group(0)), s)
        s = _PHONE.sub(lambda m: self._value("NUMBER", m.group(0))
                       if len(re.sub(r"\D", "", m.group(0))) >= 7 and not _DECIMAL.fullmatch(m.group(0))
                       else m.group(0), s)
        for k, v in protected.items():
            s = s.replace(k, v)
        return s

    def _hash(self, h: str) -> str:
        self.counts["hashes"] += 1
        return "[hash removed]"

    def _category(self, value: str) -> str:
        c = self.sensitive.get(value)
        if c is None:
            low = value.lower()
            c = next((cat for v, cat in self.sensitive.items() if v.lower() == low), "VALUE")
        return c

    # ------------------------------------------------------------------ structures
    def apply(self, value, key: str | None = None):
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if SECRET_KEYS.match(str(k)):
                    self.counts["secrets"] += 1
                    continue
                if self.policy != "NONE" and k == "row_sha256":
                    out["citation_token"] = self.token(value.get("record_id"), v)
                    self.counts["hashes"] += 1
                    continue
                out[k] = self.apply(v, k)
            return out
        if isinstance(value, list):
            return [self.apply(v, key) for v in value]
        if isinstance(value, str):
            if self.policy == "NONE":
                return value
            if _HEX64.fullmatch(value) and (key in KEEP_HASH_KEYS or value not in self.row_hashes):
                return value
            if self.policy == "FULL" and value in self.users:
                self.counts["users"] += 1
                return f"[{self.users[value]}]"
            if self.policy == "FULL" and key in {"actor", "created_by", "generated_by", "reviewed_by", "approved_by",
                                                 "finalized_by", "requested_by", "decided_by", "by", "author"}:
                self.counts["users"] += 1
                return "[USER]"
            return self.text(value)
        return value

    def summary(self) -> dict:
        return {"policy": self.policy, "values_redacted": self.counts["values"],
                "hashes_replaced": self.counts["hashes"], "ids_aliased": self.counts["ids"],
                "secrets_removed": self.counts["secrets"], "users_replaced": self.counts["users"],
                "pseudonyms": len(self.pseudonyms)}


def row_hashes(repository, case_id: str) -> frozenset:
    with repository.lock:
        return frozenset(r[0] for r in repository.connection.execute(
            "SELECT row_sha256 FROM trinetra_records WHERE case_id=?", (case_id,)))


def sensitive_values(repository, case_id: str) -> dict[str, str]:
    """Names and identifiers occurring in the case's records, with their category."""
    cats = {"PHONE": "PHONE", "MSISDN": "PHONE", "ACCOUNT": "ACCOUNT", "IP_ADDRESS": "IP", "EMAIL": "EMAIL",
            "IMEI": "DEVICE", "IMSI": "DEVICE", "DEVICE_ID": "DEVICE", "UPI": "ACCOUNT", "CARD": "ACCOUNT"}
    out = {}
    with repository.lock:
        for (rec,) in repository.connection.execute("SELECT record FROM trinetra_records WHERE case_id=?", (case_id,)):
            r = json.loads(rec)
            for ident in r.get("identifiers", []):
                cat = cats.get(ident.get("type"), "IDENTIFIER")
                for v in (ident.get("value"), ident.get("original")):
                    if isinstance(v, str) and v.strip():
                        out[v.strip()] = cat
            for n in r.get("names", []):
                for v in (n.get("value"), n.get("original")):
                    if isinstance(v, str) and v.strip():
                        out[v.strip()] = "PERSON"
    return out


def leak_check(blob: bytes, sensitive: dict[str, str], row_hashes=()) -> list[str]:
    """Sensitive values (or row hashes) that can be found in an exported byte string."""
    text = blob.decode("latin-1", "replace").lower()
    found = [v for v in sensitive if len(v) >= 5 and v.lower() in text]
    found += [h for h in row_hashes if h in text]
    return sorted(set(found))


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
