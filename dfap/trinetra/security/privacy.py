"""Privacy controls: data inventory, minimization rules and retention maintenance (program Module 15, M15.10).

Minimization rules applied in code (and verified by tests):

* logs carry identifiers of TRINETRA objects only; e-mail addresses, phone-like digit runs, bearer tokens and
  credential-named fields are masked (``dfap.trinetra.log``);
* audit entries carry metadata, never evidence content, questions, answers, passwords, codes or tokens;
* sign-in stores no IP address or user agent - only keyed hashes for throttling; login attempts are purged
  after 30 days and dead sessions 30 days after expiry;
* assistant conversations expire (``TRINETRA_ASSISTANT_RETENTION_DAYS``); orchestration context snapshots
  follow ``TRINETRA_CONTEXT_RETENTION_DAYS``; evidence follows the M11 retention policy and can be disposed
  only by an approved disposition - and nothing is purged or disposed while an authorized legal hold
  (designated approver, reason, authority reference) applies;
* users without evidence permission see masked identifiers in assistant answers and no record previews;
  reports apply role-based redaction floors (M12);
* only the fields a source mapping needs become structured identifiers; the original bytes stay sealed in the
  evidence store for integrity, and are readable only through the audited original-read path.
"""
from __future__ import annotations

from datetime import datetime, timezone

MINIMIZATION = [
    "Logs carry TRINETRA object ids only; e-mail addresses, phone-like digit runs, bearer tokens and credential "
    "fields are masked.",
    "Audit entries carry metadata only - never evidence content, assistant questions or answers, passwords, MFA "
    "codes or tokens.",
    "Sign-in stores no IP address or user agent, only keyed hashes; login attempts are kept 30 days.",
    "Assistant conversations, context snapshots and sessions expire on configurable periods; evidence follows the "
    "M11 retention policy with approved disposition.",
    "Nothing is purged or disposed while an authorized legal hold applies.",
    "Users without evidence permission get masked identifiers and no record previews; reports apply role-based "
    "redaction.",
]

CATEGORIES = [
    {"category": "Evidence originals", "table": "trinetra_evidence.raw", "sensitivity": "HIGH",
     "protection": "AES-256-GCM sealed when a keyring is configured; immutable; audited reads",
     "retention": "M11 retention policy; disposition needs approval; legal hold blocks disposition"},
    {"category": "Normalized evidence records", "table": "trinetra_records", "sensitivity": "HIGH",
     "protection": "case-scoped access; row SHA-256; immutable", "retention": "with the evidence item"},
    {"category": "Analysis results (entities, graph, timeline, anomalies, reports)", "table": "trinetra_* runs",
     "sensitivity": "HIGH", "protection": "case-scoped access; hash-checked; versioned", "retention": "case lifetime"},
    {"category": "Assistant conversations", "table": "trinetra_assistant_messages", "sensitivity": "HIGH",
     "protection": "owner + case scoped; hash-chained", "retention": "assistant_retention_days (purge keeps tombstones)"},
    {"category": "Accounts", "table": "trinetra_users", "sensitivity": "MEDIUM",
     "protection": "scrypt password hashes; MFA secrets sealed", "retention": "disabled, never deleted (audit linkage)"},
    {"category": "Sessions", "table": "trinetra_sessions", "sensitivity": "MEDIUM",
     "protection": "token SHA-256 only; keyed client hash", "retention": "30 days after expiry"},
    {"category": "Login attempts", "table": "trinetra_login_attempts", "sensitivity": "LOW",
     "protection": "keyed username/client hashes only", "retention": "30 days"},
    {"category": "Audit journal", "table": "audit", "sensitivity": "MEDIUM",
     "protection": "HMAC chain; no update/delete triggers; masked details in views", "retention": "permanent"},
]


def inventory(svc) -> dict:
    s = svc.settings
    with svc.repository.lock:
        holds = svc._db().execute("SELECT case_id, hold_id, action FROM trinetra_legal_hold_events ORDER BY at, rowid"
                                  ).fetchall()
    active = {}
    for r in holds:
        active[(r["case_id"], r["hold_id"])] = r["action"]
    return {"categories": CATEGORIES,
            "retention": {"assistant_retention_days": s.assistant_retention_days,
                          "context_retention_days": s.context_retention_days,
                          "approval_ttl_hours": s.approval_ttl_hours, "login_attempts_days": 30,
                          "dead_sessions_days": 30},
            "legal_holds_active": sum(1 for v in active.values() if v == "PLACED"),
            "minimization": MINIMIZATION}


def run_maintenance(svc) -> dict:
    out = {"at": datetime.now(timezone.utc).isoformat()}
    if svc.identity is not None:
        out["identity"] = svc.identity.purge()
    if svc.assistant is not None:
        out["assistant_conversations_purged"] = len([p for p in svc.assistant.conversations.purge_expired()
                                                     if p.get("purged")])
    if svc.orc is not None and getattr(svc.orc, "context", None) is not None:
        with svc.repository.lock:
            cases = [r[0] for r in svc._db().execute("SELECT DISTINCT case_id FROM trinetra_context_snapshots")]
        out["context_snapshots_removed"] = sum(svc.orc.context.apply_retention(c, actor="privacy-maintenance")
                                               for c in cases)
    return out


__all__ = ["inventory", "run_maintenance", "CATEGORIES"]
