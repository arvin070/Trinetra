"""Structured TRINETRA logging with request/case context and secret redaction.

Logs carry identifiers (request, case, evidence, job), never evidence content.
Any ``extra`` key that looks like a credential is replaced by ``[REDACTED]``.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from contextlib import contextmanager
from datetime import datetime, timezone

_context: contextvars.ContextVar[dict] = contextvars.ContextVar("trinetra_log_context", default={})  # noqa: B039 - never mutated; log_context() sets a new dict
_SENSITIVE = re.compile(r"(pass(word)?|secret|token|credential|authorization|api[_-]?key|audit_key|cookie)",
                        re.IGNORECASE)
_BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+")
_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
ROOT = "trinetra"


# Sensitive identifiers that may appear in messages (Module 05): e-mail addresses and phone/account-like
# digit runs are masked; TRINETRA ids (ENT-…, REC-…, hex digests) are not matched because letters adjoin them.
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_DIGITS = re.compile(r"(?<![\w-])\+?\d(?:[\d \-]{5,18})\d(?![\w-])")


def mask_identifiers(text: str) -> str:
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    return _DIGITS.sub(lambda m: "*" * max(0, len(re.sub(r"\D", "", m.group(0))) - 2) + re.sub(r"\D", "", m.group(0))[-2:],
                       text)


def _redact(value):
    if isinstance(value, str):
        return mask_identifiers(_BEARER.sub("Bearer [REDACTED]", value))
    if isinstance(value, dict):
        return {k: ("[REDACTED]" if _SENSITIVE.search(str(k)) else _redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


class ContextFilter(logging.Filter):
    def filter(self, record):
        for key, value in _context.get().items():
            if not hasattr(record, key):
                setattr(record, key, value)
        for key in list(vars(record)):
            if key not in _RESERVED and _SENSITIVE.search(key):
                setattr(record, key, "[REDACTED]")
        record.msg = _redact(record.msg) if isinstance(record.msg, str) else record.msg
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        body = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname, "logger": record.name, "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                body[key] = _redact(value)
        if record.exc_info:
            body["exception"] = self.formatException(record.exc_info)
        return json.dumps(body, default=str, sort_keys=True)


def configure_logging(settings=None, stream=None) -> logging.Logger:
    """Idempotently configure the ``trinetra`` logger tree."""
    if settings is None:
        from dfap.trinetra.config import get_settings
        settings = get_settings()
    logger = logging.getLogger(ROOT)
    for handler in list(logger.handlers):
        if getattr(handler, "_trinetra", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(stream)
    handler._trinetra = True
    handler.addFilter(ContextFilter())
    handler.setFormatter(JsonFormatter() if settings.log_format == "json"
                         else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(settings.log_level)
    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    name = name if name.startswith(ROOT) else f"{ROOT}.{name}"
    logger = logging.getLogger(name)
    if not any(isinstance(f, ContextFilter) for f in logger.filters):
        logger.addFilter(ContextFilter())
    return logger


@contextmanager
def log_context(**values):
    """Attach identifiers (request_id, case_id, job_id …) to every log line in scope."""
    merged = {**_context.get(), **{k: v for k, v in values.items() if v is not None}}
    token = _context.set(merged)
    try:
        yield
    finally:
        _context.reset(token)
