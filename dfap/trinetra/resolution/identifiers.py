"""Identifier normalization engine for entity resolution.

Extends, and delegates to, the Module 02 normalizers
(``dfap.trinetra.evidence.normalize.normalize_identifier``) so that ingestion
and resolution normalize every identifier the same way. Additions here:
SIM identifiers (IMSI, ICCID), network session ids, investigator-supplied
case identifiers, person/organization name keys and configurable rules.

Guarantees:
* the original value is returned unchanged beside the normalized value;
* every rule applied is listed (``rules``) so normalization is auditable;
* lossy transformations (e-mail plus-tags, provider dot-folding) are opt-in only;
* nothing here asserts who owns an identifier (``ownership`` is always
  ``NOT_ESTABLISHED``): an identifier observation is not an identity.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field

from dfap.trinetra.evidence import mappings as m
from dfap.trinetra.evidence.normalize import is_missing, luhn_valid, normalize_identifier, normalize_timestamp

NORMALIZATION_VERSION = "trinetra.er.normalization.v1"
_ZW = re.compile(r"[\u200b-\u200f\u2060\ufeff]")


@dataclass(frozen=True)
class NormalizationRules:
    default_country_code: str | None = None      # only applied when declared for the source/case
    email_strip_plus_tag: bool = False            # lossy: "a+x@d" -> "a@d"; opt-in only
    email_fold_dots_domains: tuple[str, ...] = ()  # lossy: providers that ignore dots in local parts
    session_case_sensitive: bool = True

    def describe(self) -> dict:
        return {"version": NORMALIZATION_VERSION, **asdict(self)}


@dataclass
class IdentifierNormalization:
    kind: str
    original: str | None
    normalized: str | None
    status: str                       # OK, ASSUMED, AMBIGUOUS, INVALID, MISSING
    rules: list[str] = field(default_factory=list)
    note: str = ""
    ownership: str = "NOT_ESTABLISHED"

    def to_dict(self) -> dict:
        return asdict(self)


def _text(value) -> str:
    return _ZW.sub("", unicodedata.normalize("NFKC", str(value))).strip()


def normalize_sim(value) -> IdentifierNormalization:
    """IMSI (MCC+MNC+MSIN, 14-15 digits) or ICCID (89..., 18-22 digits, Luhn)."""
    raw = None if is_missing(value) else str(value)
    if raw is None:
        return IdentifierNormalization("SIM", None, None, "MISSING")
    digits = re.sub(r"[\s-]", "", _text(raw))
    rules = ["NFKC", "strip_separators"]
    if not digits.isdigit():
        return IdentifierNormalization("SIM", raw, None, "INVALID", rules, "SIM identifiers are numeric")
    if digits.startswith("89") and 18 <= len(digits) <= 22:
        ok = luhn_valid(digits)
        return IdentifierNormalization("SIM_ICCID", raw, digits, "OK" if ok else "AMBIGUOUS", rules + ["luhn"],
                                       "" if ok else "ICCID check digit does not validate")
    if 14 <= len(digits) <= 15:
        return IdentifierNormalization("SIM_IMSI", raw, digits, "OK", rules, f"MCC {digits[:3]}")
    return IdentifierNormalization("SIM", raw, None, "INVALID", rules, "not an IMSI (14-15) or ICCID (18-22) value")


def normalize_email(value, rules: NormalizationRules) -> IdentifierNormalization:
    base = normalize_identifier(m.EMAIL_ADDR, value)
    out = IdentifierNormalization("EMAIL", None if is_missing(value) else str(value), base.value, base.status,
                                  ["m02_email", "lowercase"], base.note)
    if base.value and rules.email_strip_plus_tag and "+" in base.value.split("@")[0]:
        local, domain = base.value.split("@")
        out.normalized, out.status = f"{local.split('+')[0]}@{domain}", "ASSUMED"
        out.rules.append("strip_plus_tag(lossy,opt-in)")
    if out.normalized and out.normalized.split("@")[1] in rules.email_fold_dots_domains:
        local, domain = out.normalized.split("@")
        out.normalized, out.status = f"{local.replace('.', '')}@{domain}", "ASSUMED"
        out.rules.append("fold_dots(lossy,opt-in)")
    return out


def normalize_name_value(value, organization: bool = False) -> IdentifierNormalization:
    """Display form (whitespace/Unicode cleaned, case kept) plus a folded comparison key in ``note``."""
    from dfap.trinetra.resolution.similarity import fold

    kind = "ORGANIZATION_NAME" if organization else "PERSON_NAME"
    if is_missing(value):
        return IdentifierNormalization(kind, None, None, "MISSING")
    raw = str(value)
    display = re.sub(r"\s+", " ", _text(raw))
    key = fold(display)
    if not key:
        return IdentifierNormalization(kind, raw, None, "INVALID", ["NFKC"], "no letters or digits")
    return IdentifierNormalization(kind, raw, display, "OK", ["NFKC", "strip_zero_width", "collapse_whitespace"],
                                   f"key={key}")


def normalize_observation(kind: str, value, rules: NormalizationRules | None = None) -> IdentifierNormalization:
    """Normalize one observed identifier of ``kind`` (TRINETRA identifier type or ER extension)."""
    rules = rules or NormalizationRules()
    original = None if is_missing(value) else str(value)
    if kind in {"SIM", "SIM_IMSI", "SIM_ICCID"}:
        return normalize_sim(value)
    if kind == m.EMAIL_ADDR:
        return normalize_email(value, rules)
    if kind == "NETWORK_SESSION":
        if original is None:
            return IdentifierNormalization(kind, None, None, "MISSING")
        text = _text(original)
        if not re.fullmatch(r"[\w.:\-/]{1,256}", text):
            return IdentifierNormalization(kind, original, None, "INVALID", ["NFKC"], "unsupported session id")
        return IdentifierNormalization(kind, original, text if rules.session_case_sensitive else text.lower(), "OK",
                                       ["NFKC"] + ([] if rules.session_case_sensitive else ["lowercase"]))
    if kind == "CASE_IDENTIFIER":
        if original is None:
            return IdentifierNormalization(kind, None, None, "MISSING")
        text = _text(original)
        if not re.fullmatch(r"[A-Za-z0-9][\w.:\-]{0,127}", text):
            return IdentifierNormalization(kind, original, None, "INVALID", ["NFKC"], "unsupported case identifier")
        return IdentifierNormalization(kind, original, text, "OK", ["NFKC"])
    if kind in {m.PERSON, m.ORG}:
        return normalize_name_value(value, organization=kind == m.ORG)
    base = normalize_identifier(kind, value, rules.default_country_code)
    applied = [f"m02_{kind.lower()}"]
    if base.status == "ASSUMED" and rules.default_country_code and base.value and str(base.value).startswith("+"):
        applied.append(f"default_country_code(+{rules.default_country_code})")
    return IdentifierNormalization(kind, original, base.value, base.status, applied, base.note)


def normalize_observed_at(value, source_tz: str | None = None):
    """Timestamp normalization is delegated unchanged to Module 02 (status + note preserved)."""
    return normalize_timestamp(value, source_tz=source_tz)
