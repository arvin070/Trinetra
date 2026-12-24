"""Executive summary generation (program Module 12, M12.05).

The summary is always built from the report's own statements, never from raw evidence:

* **Deterministic** (default and fallback): fixed sentence templates filled from statement counts and the
  statements themselves. Every sentence lists the statement ids it restates.
* **Model-assisted** (optional): the Module 04 ``ModelGateway`` is given only the report's verified FACT
  and HYPOTHESIS statements (as untrusted data, by statement id) and asked for sentences that each list the
  statement ids they rely on. Every sentence is then validated and dropped unless:
  - it cites at least one supplied statement id and no other id;
  - every number and identifier it contains appears in the statements it cites;
  - it contains no conclusive or accusatory wording (guilt, proof, intent);
  - a sentence resting on a HYPOTHESIS statement is hedged ("may", "suggests", "possible", ...).
  If the model is unavailable, invalid, or leaves no valid sentence, the deterministic summary is used.
  Evidence is never sent to an external provider unless the operator approved it (gateway rule).
"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from dfap.trinetra.reporting.citations import identifier_tokens
from dfap.trinetra.reporting.model import FACT, HYPOTHESIS, LIMITS

FORBIDDEN = re.compile(r"\b(guilt\w*|culprit|perpetrat\w*|criminal(ly)?|committed|confess\w*|prove[sdn]?|proof|"
                       r"proven|conclusive\w*|definitely|certainly|undoubtedly|beyond (reasonable )?doubt|"
                       r"intend\w*|intent(ion)?|deliberate\w*|fraudster|mastermind)\b", re.I)
HEDGES = re.compile(r"\b(may|might|possibl[ey]|suggest\w*|indicat\w*|inferred|appear\w*|likely|candidate|"
                    r"hypothes[ie]s|uncertain|potential\w*|not established)\b", re.I)
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w.])")


class _Sentence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=10, max_length=600)
    statement_ids: list[str] = Field(min_length=1, max_length=40)


class SummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sentences: list[_Sentence] = Field(min_length=1, max_length=LIMITS["summary_sentences"])


INSTRUCTIONS = (
    "Write an executive summary of a forensic case report as JSON: {\"sentences\": [{\"text\": ..., "
    "\"statement_ids\": [...]}]}. Use only the statements supplied below, each identified by its evidence_id "
    "(a statement id such as S-0001). Each sentence must list the statement ids it restates. Do not add facts, "
    "numbers, names or identifiers that are not in the cited statements. Statements labelled HYPOTHESIS are "
    "algorithmic inferences: describe them with hedged wording such as 'may' or 'suggests'. Never state or "
    "imply guilt, intent, proof or that anyone committed an offence. At most {n} sentences.")


def validate_sentence(sentence: dict, statements: dict[str, dict]) -> list[str]:
    problems = []
    ids = sentence.get("statement_ids") or []
    unknown = [i for i in ids if i not in statements]
    if not ids:
        problems.append("NO_STATEMENT_CITED")
    if unknown:
        problems.append("UNKNOWN_STATEMENT_ID")
    cited = [statements[i] for i in ids if i in statements]
    source = " ".join(s["text"] for s in cited)
    text = sentence.get("text", "")
    numbers = set(_NUMBER.findall(source.replace(",", "")))
    extra = [n for n in _NUMBER.findall(text.replace(",", "")) if n not in numbers]
    if extra:
        problems.append("NUMBER_NOT_IN_CITED_STATEMENTS")
    names = [n for s in cited for n in s.get("_names", [])]
    available = identifier_tokens(source, names)
    if identifier_tokens(text, names) - available:
        problems.append("IDENTIFIER_NOT_IN_CITED_STATEMENTS")
    if FORBIDDEN.search(text):
        problems.append("CONCLUSIVE_OR_ACCUSATORY_WORDING")
    if any(s["classification"] == HYPOTHESIS for s in cited) and not HEDGES.search(text):
        problems.append("HYPOTHESIS_STATED_AS_FACT")
    return problems


def deterministic(sections: dict, max_sentences: int) -> list[dict]:
    """Template sentences over the section statements (each lists the statements it restates)."""
    def ids(section, classes=None, limit=40):
        return [s["statement_id"] for s in sections.get(section, {}).get("statements", [])
                if classes is None or s["classification"] in classes][:limit]

    def first(section, classes):
        return next((s for s in sections.get(section, {}).get("statements", []) if s["classification"] in classes),
                    None)
    out = []

    def add(text, sids):
        if sids:
            out.append({"text": text, "statement_ids": sids})
    inv = sections.get("evidence_inventory", {}).get("metrics", {})
    integ = sections.get("integrity", {}).get("metrics", {})
    add(f"The report covers {inv.get('evidence_items', 0)} evidence item(s) holding {inv.get('records', 0)} "
        f"record(s); {integ.get('verified', 0)} passed integrity verification and {integ.get('failed', 0)} failed.",
        ids("evidence_inventory", {FACT}) + ids("integrity", {FACT}, 10))
    for section, label in (("relationships", "relationship"), ("entity_resolution", "entity resolution"),
                           ("behaviour", "behavioural"), ("anomalies", "anomaly"), ("timeline", "timeline")):
        facts, hyps = ids(section, {FACT}), ids(section, {HYPOTHESIS})
        conflicts = ids(section, {"CONFLICT"})
        if facts:
            s = first(section, {FACT})
            add(f"{len(facts)} {label} statement(s) are stated by cited records, for example: {s['text'][:220]}",
                facts)
        if hyps:
            add(f"{len(hyps)} {label} statement(s) are algorithmic inferences that may need confirmation and are not "
                "established facts.", hyps)
        if conflicts:
            add(f"{len(conflicts)} {label} statement(s) record conflicting evidence that is not resolved.", conflicts)
    gaps = ids("gaps_limitations", {"LIMITATION"})
    add(f"{len(gaps)} evidence gap or limitation statement(s) qualify these results; see the gaps and limitations "
        "section.", gaps)
    return out[:max_sentences]


def model_summary(models, sections: dict, max_sentences: int, *, case_id: str, actor: str):
    """Returns (sentences, meta). Falls back to the deterministic summary on any failure."""
    from dfap.trinetra.orchestration.models import ModelRequest
    statements = {s["statement_id"]: s for sec in sections.values() for s in sec.get("statements", [])
                  if s["classification"] in {FACT, HYPOTHESIS} and s.get("supported")}
    fallback_sentences = deterministic(sections, max_sentences)
    meta = {"mode": "DETERMINISTIC", "provider": None, "model": None, "fallback_used": False, "rejected": [],
            "injection_flags": 0}
    if models is None or not statements:
        meta["reason"] = "no model gateway configured" if models is None else "no verified statements"
        return fallback_sentences, meta
    items = [{"evidence_id": sid, "text": f"[{s['classification']}] {s['text']}"}
             for sid, s in list(statements.items())[:200]]
    request = ModelRequest(purpose="REPORT_EXECUTIVE_SUMMARY", instructions=INSTRUCTIONS.replace("{n}", str(max_sentences)),
                           evidence_items=items, response_schema=SummaryResponse, contains_evidence=True,
                           max_output_tokens=900)
    from dfap.trinetra.errors import AuthorizationDenied
    try:
        response = models.generate(request, fallback=lambda r: {"sentences": [
            {"text": s["text"][:600], "statement_ids": s["statement_ids"][:40]} for s in fallback_sentences] or [
            {"text": "No verified statements are available for a summary.", "statement_ids": ["NONE"]}]},
            case_id=case_id, actor=actor)
    except AuthorizationDenied:   # evidence may not go to an unapproved external provider (audited by the gateway)
        meta.update(fallback_used=True, reason="model provider not approved for evidence; nothing was sent")
        return fallback_sentences, meta
    meta.update(provider=response.provider, model=response.model, fallback_used=response.fallback_used,
                injection_flags=len(response.injection_flags), elapsed_seconds=response.elapsed_seconds)
    if response.fallback_used:
        meta["reason"] = "model unavailable or response invalid"
        return fallback_sentences, meta
    kept = []
    for s in response.content["sentences"]:
        problems = validate_sentence(s, statements)
        if problems:
            meta["rejected"].append({"text": s["text"][:300], "problems": problems})
        else:
            kept.append({"text": s["text"], "statement_ids": s["statement_ids"]})
    if not kept:
        meta.update(mode="DETERMINISTIC", fallback_used=True, reason="every model sentence failed validation")
        return fallback_sentences, meta
    meta["mode"] = "MODEL_VALIDATED"
    return kept[:max_sentences], meta
