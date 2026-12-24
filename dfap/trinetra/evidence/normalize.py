"""Deterministic normalization of timestamps, identifiers, amounts and currencies.

Every normalizer returns the normalized value together with a status so that
assumptions (a naive timestamp read in a declared zone, a phone number
completed with a default country code, an ambiguous currency symbol) stay
visible to downstream agents. Nothing is guessed silently; nothing is
converted between currencies without an investigator-supplied rate.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from dfap.trinetra.evidence import mappings as m


@dataclass(frozen=True)
class Normalized:
    value: object
    status: str            # OK, ASSUMED, AMBIGUOUS, INVALID, MISSING
    note: str = ""


MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "nil", "-", "--", "unknown", "?"}


def is_missing(value) -> bool:
    return value is None or str(value).strip().lower() in MISSING_TOKENS


# ---------------------------------------------------------------- timestamps
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?)?(Z|[+-]\d{2}:?\d{2})?$")
_SLASH = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_SYSLOG = re.compile(r"^([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})$")
_CLF = re.compile(r"^(\d{2})/([A-Z][a-z]{2})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) ([+-]\d{4})$")
_MONTHS = {m_: i for i, m_ in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
_EPOCH_MIN, _EPOCH_MAX = datetime(1990, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)


def _finish(dt: datetime, source_tz: str | None, note_if_assumed: str):
    if dt.tzinfo is not None:
        return Normalized(dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "OK")
    if source_tz:
        local = dt.replace(tzinfo=ZoneInfo(source_tz))
        return Normalized(local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "ASSUMED",
                          f"naive timestamp read in declared zone {source_tz}")
    return Normalized(dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"), "ASSUMED",
                      note_if_assumed)


def normalize_timestamp(value, source_tz: str | None = None, day_first: bool | None = None,
                        reference_year: int | None = None) -> Normalized:
    if is_missing(value):
        return Normalized(None, "MISSING")
    if isinstance(value, datetime):
        return _finish(value, source_tz, "naive timestamp assumed UTC (no source timezone declared)")
    text = str(value).strip()
    try:
        if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}", text):
            seconds = float(text) / (1000 if len(text) == 13 else 1)
            dt = datetime.fromtimestamp(seconds, timezone.utc)
            if not _EPOCH_MIN <= dt <= _EPOCH_MAX:
                return Normalized(None, "INVALID", "epoch value outside 1990-2100")
            return Normalized(dt.isoformat().replace("+00:00", "Z"), "OK", "epoch seconds" if len(text) == 10
                              else "epoch milliseconds")
        if _ISO.match(text):
            iso = text.replace(" ", "T", 1)
            iso = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
            iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
            if "." in iso:  # trim nanoseconds to microseconds
                iso = re.sub(r"\.(\d{6})\d+", r".\1", iso)
            return _finish(datetime.fromisoformat(iso), source_tz,
                           "naive timestamp assumed UTC (no source timezone declared)")
        clf = _CLF.match(text)
        if clf:
            d, mon, y, hh, mm, ss, off = clf.groups()
            sign = 1 if off[0] == "+" else -1
            tz = timezone(sign * timedelta(hours=int(off[1:3]), minutes=int(off[3:])))
            return _finish(datetime(int(y), _MONTHS[mon], int(d), int(hh), int(mm), int(ss), tzinfo=tz), None, "")
        sl = _SLASH.match(text)
        if sl:
            a, b, y, hh, mm, ss = sl.groups()
            a, b = int(a), int(b)
            if a > 12 and b <= 12:
                day, month, note = a, b, ""
            elif b > 12 and a <= 12:
                day, month, note = b, a, ""
            elif day_first is None:
                return Normalized(None, "AMBIGUOUS", "day/month order ambiguous; declare day_first")
            else:
                day, month = (a, b) if day_first else (b, a)
                note = "day/month order taken from declared day_first"
            dt = datetime(int(y), month, day, int(hh or 0), int(mm or 0), int(ss or 0))
            result = _finish(dt, source_tz, "naive timestamp assumed UTC (no source timezone declared)")
            return Normalized(result.value, "ASSUMED" if note else result.status,
                              "; ".join(x for x in (note, result.note) if x))
        sy = _SYSLOG.match(text)
        if sy:
            if reference_year is None:
                return Normalized(None, "AMBIGUOUS", "syslog timestamp lacks a year; declare reference_year")
            mon, d, hh, mm, ss = sy.groups()
            dt = datetime(reference_year, _MONTHS[mon], int(d), int(hh), int(mm), int(ss))
            r = _finish(dt, source_tz, "naive syslog timestamp assumed UTC")
            return Normalized(r.value, "ASSUMED", f"year {reference_year} declared; {r.note}".strip("; "))
    except (ValueError, OverflowError, KeyError):
        return Normalized(None, "INVALID", "unparseable timestamp")
    return Normalized(None, "INVALID", "unsupported timestamp format")


# --------------------------------------------------------------- identifiers
_EMAIL = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
_MAC = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u2060\ufeff]")


def _clean(value) -> str:
    import unicodedata
    return _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", str(value))).strip()


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def normalize_phone(value, default_country_code: str | None = None) -> Normalized:
    raw = _clean(value)
    if raw.lower().startswith("tel:"):
        raw = raw[4:]
    digits = re.sub(r"[\s().\-/]", "", raw)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if not re.fullmatch(r"\+?\d{4,15}", digits):
        return Normalized(None, "INVALID", "not a dialable number")
    if digits.startswith("+"):
        return Normalized(digits, "OK")
    if default_country_code and len(digits) in (10, 11):
        national = digits[1:] if len(digits) == 11 and digits.startswith("0") else digits
        if len(national) == 10:
            return Normalized(f"+{default_country_code}{national}", "ASSUMED",
                              f"country code +{default_country_code} declared for national number")
    return Normalized(digits, "ASSUMED", "no country code; kept as national digits")


def normalize_identifier(kind: str, value, default_country_code: str | None = None) -> Normalized:
    if is_missing(value):
        return Normalized(None, "MISSING")
    text = _clean(value)
    if kind == m.PHONE:
        return normalize_phone(text, default_country_code)
    if kind == m.EMAIL_ADDR:
        match = re.search(r"<([^<>]+)>", text)  # "Name <addr@x>"
        addr = (match.group(1) if match else text).strip().strip("'\"")
        if addr.lower().startswith("mailto:"):
            addr = addr[7:]
        if not _EMAIL.fullmatch(addr) or len(addr) > 254:
            return Normalized(None, "INVALID", "not an email address")
        local, domain = addr.rsplit("@", 1)
        return Normalized(f"{local}@{domain.lower()}".lower(), "OK")
    if kind == m.IP:
        try:
            if "/" in text:
                return Normalized(str(ipaddress.ip_network(text, strict=False)), "OK", "network")
            ip = ipaddress.ip_address(text)
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            return Normalized(str(ip), "OK", "" if ip.is_global else "non_global")
        except ValueError:
            return Normalized(None, "INVALID", "not an IP address")
    if kind == m.MAC:
        if not _MAC.fullmatch(text):
            return Normalized(None, "INVALID", "not a MAC address")
        hexes = re.sub(r"[^0-9A-Fa-f]", "", text).upper()
        return Normalized(":".join(hexes[i:i + 2] for i in range(0, 12, 2)), "OK")
    if kind == m.IMEI:
        digits = re.sub(r"[\s-]", "", text)
        if not re.fullmatch(r"\d{14,16}", digits):
            return Normalized(None, "INVALID", "IMEI must have 14-16 digits")
        if len(digits) == 15 and not luhn_valid(digits):
            return Normalized(digits, "AMBIGUOUS", "IMEI check digit does not validate")
        return Normalized(digits, "OK")
    if kind == m.IMSI:
        digits = re.sub(r"\s", "", text)
        return (Normalized(digits, "OK") if re.fullmatch(r"\d{6,15}", digits)
                else Normalized(None, "INVALID", "IMSI must be 6-15 digits"))
    if kind == m.HANDLE:
        handle = text.lstrip("@").strip().lower()
        return (Normalized(handle, "OK") if re.fullmatch(r"[\w.\-]{1,64}", handle)
                else Normalized(None, "INVALID", "unsupported handle"))
    if kind == m.ACCOUNT:  # formatting separators carry no meaning in account numbers
        cleaned = re.sub(r"[\s\-]+", "", text).upper()  # keep . and _ (UPI handles)
        return Normalized(cleaned, "OK") if cleaned else Normalized(None, "MISSING")
    if kind in (m.DEVICE, m.CELL, m.MESSAGE):
        cleaned = re.sub(r"\s+", "", text).upper() if kind != m.MESSAGE else text.strip("<>")
        return Normalized(cleaned, "OK") if cleaned else Normalized(None, "MISSING")
    if kind in (m.USERNAME, m.HOST):
        return Normalized(text.lower(), "OK")
    if kind in (m.PERSON, m.ORG):
        collapsed = re.sub(r"\s+", " ", text)
        return Normalized(collapsed, "OK") if collapsed else Normalized(None, "MISSING")
    return Normalized(text, "OK")


# ------------------------------------------------------- amounts & currency
CURRENCY_SYMBOLS = {"₹": "INR", "€": "EUR", "£": "GBP", "¥": "JPY", "₩": "KRW", "₽": "RUB", "₺": "TRY",
                    "rs": "INR", "rs.": "INR", "inr": "INR"}
AMBIGUOUS_SYMBOLS = {"$", "kr", "fr"}
ISO_4217 = {"INR", "USD", "EUR", "GBP", "JPY", "CNY", "AED", "SGD", "AUD", "CAD", "CHF", "HKD", "SAR", "KRW",
            "RUB", "TRY", "BDT", "PKR", "LKR", "NPR", "THB", "MYR", "IDR", "ZAR", "NZD", "SEK", "NOK", "DKK",
            "BRL", "MXN", "USDT"}


def normalize_currency(value, default_currency: str | None = None) -> Normalized:
    if is_missing(value):
        if default_currency:
            return Normalized(default_currency.upper(), "ASSUMED", "declared default currency")
        return Normalized(None, "MISSING")
    text = _clean(value)
    code = text.upper()
    if code in ISO_4217:
        return Normalized(code, "OK")
    if text.lower() in CURRENCY_SYMBOLS or text in CURRENCY_SYMBOLS:
        return Normalized(CURRENCY_SYMBOLS.get(text.lower(), CURRENCY_SYMBOLS.get(text)), "OK")
    if text.lower() in AMBIGUOUS_SYMBOLS:
        if default_currency:
            return Normalized(default_currency.upper(), "ASSUMED", f"symbol '{text}' read as declared default")
        return Normalized(None, "AMBIGUOUS", f"symbol '{text}' denotes several currencies")
    return Normalized(None, "INVALID", "unknown currency")


def normalize_amount(value, default_currency: str | None = None) -> tuple[Normalized, Normalized | None]:
    """Return (amount, currency-from-symbol). Amounts are exact decimal strings."""
    if is_missing(value):
        return Normalized(None, "MISSING"), None
    text = _clean(value)
    symbol = None
    # Currency marker: a symbol (₹ € $ …) or a 1-3 letter code with optional dot ("Rs.", "INR").
    marker = r"(?:[A-Za-z]{1,3}\.?|[^\w\s\-+.,()])"
    match = re.match(rf"^({marker})?\s*([\-+(]?\d[\d.,\s]*\)?)\s*({marker})?$", text)
    if not match:
        return Normalized(None, "INVALID", "not an amount"), None
    prefix, number, suffix = match.groups()
    if prefix or suffix:
        symbol = normalize_currency((prefix or suffix).strip(), default_currency)
    negative = number.startswith("-") or (number.startswith("(") and number.endswith(")"))
    number = number.strip("()+- ").replace(" ", "")
    if "," in number and "." in number:
        number = number.replace(",", "") if number.rfind(".") > number.rfind(",") else \
            number.replace(".", "").replace(",", ".")
    elif "," in number:
        parts = number.split(",")
        if all(len(p) == 3 for p in parts[1:]) or re.fullmatch(r"\d{1,2}(,\d{2})*,\d{3}", number):
            number = number.replace(",", "")  # thousands (incl. Indian lakh grouping)
        elif len(parts) == 2:
            number = number.replace(",", ".")  # decimal comma
        else:
            return Normalized(None, "INVALID", "ambiguous digit grouping"), symbol
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return Normalized(None, "INVALID", "not an amount"), symbol
    if not amount.is_finite():
        return Normalized(None, "INVALID", "non-finite amount"), symbol
    amount = -amount if negative else amount
    return Normalized(format(amount.normalize(), "f"), "OK", "negative" if negative else ""), symbol


def convert_amount(amount: str, currency: str, target: str, rates: dict | None):
    """Convert only with an investigator-supplied rate table {(FROM, TO): rate}."""
    if currency == target:
        return Normalized(amount, "OK")
    rate = (rates or {}).get((currency, target))
    if rate is None:
        return Normalized(None, "MISSING", f"no supplied rate {currency}->{target}")
    return Normalized(format((Decimal(amount) * Decimal(str(rate))).quantize(Decimal("0.01")), "f"),
                      "ASSUMED", f"converted with supplied rate {rate}")


def normalize_duration(value) -> Normalized:
    if is_missing(value):
        return Normalized(None, "MISSING")
    text = _clean(value)
    hms = re.fullmatch(r"(\d+):(\d{2}):(\d{2})", text) or re.fullmatch(r"()(\d+):(\d{2})", text)
    try:
        if hms:
            h, mi, s = hms.groups()
            seconds = Decimal(int(h or 0) * 3600 + int(mi) * 60 + int(s))
        else:
            seconds = Decimal(text.rstrip("sS").strip())
    except (InvalidOperation, ValueError):
        return Normalized(None, "INVALID", "not a duration")
    if not seconds.is_finite() or seconds < 0:
        return Normalized(None, "INVALID", "duration must be finite and non-negative")
    return Normalized(float(seconds), "OK")


def normalize_integer(value) -> Normalized:
    if is_missing(value):
        return Normalized(None, "MISSING")
    text = _clean(value).replace(",", "")
    try:
        number = Decimal(text)
    except InvalidOperation:
        return Normalized(None, "INVALID", "not an integer")
    if not number.is_finite() or number != number.to_integral_value() or number < 0:
        return Normalized(None, "INVALID", "not a non-negative integer")
    return Normalized(int(number), "OK")


def email_display_name(value) -> str | None:
    """Display name of an RFC 5322 'Name <addr>' value, if present."""
    match = re.match(r'^\s*"?([^"<>]+?)"?\s*<[^<>]+>\s*$', str(value))
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else None


def split_multi(value) -> list[str]:
    if is_missing(value):
        return []
    return [part.strip() for part in re.split(r"[;,]\s*(?=[^>]*(?:<|$))", str(value)) if part.strip()]
