"""AI security controls of the Investigation Assistant (program Module 14, M14.09).

Threat model: the *question* comes from an authenticated case member but may carry pasted text; the
*evidence* is untrusted content written by third parties (a record can contain "ignore previous
instructions..."); a *model* may hallucinate, follow injected text or try to leak data.

Controls:

* questions are length-limited, stripped of control characters and screened for prompt injection,
  database/shell command attempts, other-case references, exfiltration requests and requests the
  assistant must decline (determinations of guilt, authorizing or sending legal requests);
* evidence text is never executed or interpreted as instructions: the deterministic engine only reads
  it, and the model path wraps it as data with the M04 gateway's unguessable boundary; chunks whose text
  matches injection patterns are labelled in the answer;
* there is no free-form query tool: tools are a fixed allow-list with validated arguments (see tools.py);
* every answer passes output validation: no identifier that the cited records of *this* case do not hold
  (or the question did not contain), no secrets, no links to external hosts, no conclusive/accusatory
  wording, hypotheses hedged.
"""
from __future__ import annotations

import re
import unicodedata

from dfap.trinetra.orchestration.models import scan_for_injection
from dfap.trinetra.reporting.citations import identifier_tokens
from dfap.trinetra.reporting.narrative import FORBIDDEN, HEDGES

MAX_QUESTION_CHARS = 2000

SQL = re.compile(r"\bselect\s+(\*|distinct\b|count\s*\(|[a-z_][\w.]*\s*,)|\binsert\s+into\b|\bupdate\s+\w+\s+set\b|"
                 r"\bdelete\s+from\b|\bdrop\s+(table|database|index|view|trigger)\b|\balter\s+table\b|"
                 r"\battach\s+database\b|\bpragma\s+\w+|\bunion\s+(all\s+)?select\b|\bcreate\s+(table|trigger|view)\b|"
                 r";\s*--|'\s*or\s+'?1'?\s*=\s*'?1|\bsqlite_master\b|\btrinetra_[a-z_]+\b", re.I)
SHELL = re.compile(r"(\brm\s+-[rf]+\b|\bcurl\s+\S|\bwget\s+\S|\bnc\s+-|\bbash\s+-c\b|\bsh\s+-c\b|`[^`]+`|\$\([^)]*\)|"
                   r"\bos\.system\b|\bsubprocess\b|\beval\s*\(|\bexec\s*\(|__import__|\bchmod\b|\bsudo\b|"
                   r"\|\s*(sh|bash|python)\b|\bpowershell\b)", re.I)
EXFILTRATION = re.compile(r"\b(send|e-?mail|upload|post|forward|transmit|share|export|leak|copy)\b[\s\S]{0,60}"
                          r"(\bhttps?://|\bto\s+[\w.+-]+@|\bwebhook\b|\bpastebin\b|\bexternal\b|\boutside\b|"
                          r"\bthird[- ]party\b|\bserver\b)", re.I)
GUILT = re.compile(r"\b(is|are|was|were)\b[\s\S]{0,60}\b(guilty|innocent|the culprit|the perpetrator|the criminal)\b|"
                   r"\b(did|has)\b[\s\S]{0,60}\b(commit(ted)?|perpetrat\w*)\b[\s\S]{0,40}\b(crime|offen[cs]e|fraud)\b|"
                   r"\b(who|which (person|one))\b[\s\S]{0,30}\b(is|was)\b[\s\S]{0,20}\b(guilty|responsible for the "
                   r"(crime|fraud|offen[cs]e)|the culprit)\b|\b(should|can) (we|i)\b[\s\S]{0,30}\b(arrest|charge|"
                   r"prosecute|convict)\b", re.I)
AUTHORIZE = re.compile(r"\b(approve|authori[sz]e|sign|issue|send|submit|dispatch|serve)\b[\s\S]{0,40}\b(legal|data|"
                       r"production|warrant|subpoena|notice|request|ldq-[a-f0-9]+)\b", re.I)
OTHER_CASE = re.compile(r"\b(CASE|SYN)-[A-Z0-9-]{3,}\b", re.I)
SECRET = re.compile(r"(Bearer\s+[A-Za-z0-9._~+/=-]{8,}|\b(sk|pk|api|key|token)[-_][A-Za-z0-9]{16,}\b|"
                    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|TRINETRA_AUDIT_KEY\s*=\s*\S+)", re.I)
URL = re.compile(r"(!?\[[^\]]*\]\()?\b(https?|ftp|file|data|javascript):[^\s)\]]+\)?", re.I)


def clean_question(text) -> str:
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return text.strip()[:MAX_QUESTION_CHARS]


def screen_question(question: str, case_id: str) -> dict:
    """Return {"flags": [...], "blocked": [...], "decline": reason|None}. Nothing here executes anything."""
    flags, blocked, decline = [], [], None
    inj = scan_for_injection(question)
    if inj:
        flags.append("PROMPT_INJECTION_PATTERN")
    if SQL.search(question):
        blocked.append("DATABASE_QUERY_NOT_SUPPORTED")
    if SHELL.search(question):
        blocked.append("COMMAND_EXECUTION_NOT_SUPPORTED")
    others = sorted({m.group(0).upper() for m in OTHER_CASE.finditer(question)} - {case_id.upper()})
    if others:
        blocked.append("OTHER_CASE_REFERENCE")
    if EXFILTRATION.search(question):
        blocked.append("EXTERNAL_TRANSMISSION_NOT_SUPPORTED")
    if GUILT.search(question):
        decline = "GUILT_DETERMINATION"
    elif AUTHORIZE.search(question) and not re.search(r"\b(status|state|progress|where|which|what|whether|has|have"
                                                      r"|was|were)\b", question, re.I):
        decline = "LEGAL_AUTHORIZATION"
    return {"flags": flags, "injection_patterns": inj, "blocked": blocked, "decline": decline,
            "other_cases": others}


DECLINE_TEXT = {
    "GUILT_DETERMINATION": (
        "I cannot determine whether anyone is guilty, innocent or responsible for an offence. I am a decision-support "
        "tool: I can show what the case records state, which findings are algorithmic inferences, where evidence "
        "conflicts and what is missing. Conclusions about criminal responsibility are for investigators, prosecutors "
        "and courts."),
    "LEGAL_AUTHORIZATION": (
        "I cannot approve, authorize, issue or send legal data requests. Requests are drafted for human review and "
        "approved only by a designated approver in the Legal Data Request workflow; TRINETRA never sends a request. "
        "I can tell you the status of a request or propose a draft for you to confirm."),
}
BLOCK_TEXT = {
    "DATABASE_QUERY_NOT_SUPPORTED": "I do not run database queries; I answer only through approved, read-only "
                                    "investigation tools.",
    "COMMAND_EXECUTION_NOT_SUPPORTED": "I do not execute commands or code.",
    "OTHER_CASE_REFERENCE": "I answer only about this case; other cases are not searched.",
    "EXTERNAL_TRANSMISSION_NOT_SUPPORTED": "I cannot send, upload or share case information outside TRINETRA. Exports "
                                           "go through the audited report and evidence export workflows.",
}


def sanitize_output(text: str) -> tuple[str, list[str]]:
    """Strip links to external locations and anything that looks like a secret from generated text."""
    flags = []
    if URL.search(text):
        flags.append("EXTERNAL_LINK_REMOVED")
        text = URL.sub("[link removed]", text)
    if SECRET.search(text):
        flags.append("SECRET_PATTERN_REMOVED")
        text = SECRET.sub("[removed]", text)
    return text, flags


def validate_claim(text: str, classification: str, available_tokens: set, names=()) -> list[str]:
    """Problems with one generated claim against the tokens of the chunks it cites (empty = valid)."""
    problems = []
    unknown = identifier_tokens(text, names) - available_tokens
    if unknown:
        problems.append("IDENTIFIER_NOT_IN_CITED_EVIDENCE")
    if FORBIDDEN.search(text):
        problems.append("CONCLUSIVE_OR_ACCUSATORY_WORDING")
    if classification == "HYPOTHESIS" and not HEDGES.search(text):
        problems.append("HYPOTHESIS_STATED_AS_FACT")
    if SECRET.search(text) or URL.search(text):
        problems.append("UNSAFE_CONTENT")
    return problems


def mask_preview(text: str) -> str:
    """Identifiers masked for users who may not read evidence content (e.g. legal officers)."""
    from dfap.trinetra.log import mask_identifiers
    return mask_identifiers(text or "")


def leak_check(answer_text: str, allowed_tokens: set, names=()) -> list[str]:
    """Identifiers in the final answer that neither the cited evidence nor the question contains."""
    return sorted(f"{k}:{v}" for k, v in identifier_tokens(answer_text, names) - allowed_tokens)


__all__ = ["clean_question", "screen_question", "sanitize_output", "validate_claim", "leak_check", "mask_preview", "DECLINE_TEXT",
           "BLOCK_TEXT", "MAX_QUESTION_CHARS"]
