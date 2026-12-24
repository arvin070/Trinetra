"""Forensic report vocabulary (program Module 12): sections, statement classes, lifecycle and limits."""
from __future__ import annotations

import uuid

from dfap.trinetra.evidence.schema import NAMESPACE_TRINETRA

REPORT_VERSION = "trinetra.report.v1"
GENESIS = "0" * 64

# Report sections (M12.03), in default order. Each carries statements, optional tables and figures.
SECTIONS = {
    "case_information": "Case information",
    "objectives": "Investigation objectives",
    "executive_summary": "Executive summary",
    "evidence_inventory": "Evidence inventory",
    "methodology": "Investigation methodology",
    "entity_resolution": "Entity resolution findings",
    "relationships": "Relationship analysis",
    "behaviour": "Behavioural observations",
    "anomalies": "Anomaly findings",
    "timeline": "Reconstructed timeline",
    "integrity": "Evidence integrity results",
    "ldra": "Legal data request (LDRA) status",
    "gaps_limitations": "Evidence gaps and limitations",
    "investigator_observations": "Investigator observations",
    "references": "Supporting evidence references",
}

# Statement classes. FACT, HYPOTHESIS and CONFLICT make claims about evidence and need validated citations.
FACT = "FACT"                  # stated by cited records (finding OBSERVED / VERIFIED, references verified)
HYPOTHESIS = "HYPOTHESIS"      # derived by a documented algorithm (INFERRED / UNCERTAIN); not established fact
CONFLICT = "CONFLICT"          # sources disagree (CONTRADICTED) or findings conflict; unresolved
SUMMARY = "SUMMARY"            # restates other statements; cites them through ``derived_from``
METHOD = "METHOD"              # how the analysis was done (agent, algorithm and run versions)
CONTEXT = "CONTEXT"            # case metadata and objectives entered by people
LIMITATION = "LIMITATION"      # gaps, limitations, excluded findings
OBSERVATION = "OBSERVATION"    # an investigator's own note: not verified by TRINETRA
CLAIM_CLASSES = {FACT, HYPOTHESIS, CONFLICT}
CLASSES = CLAIM_CLASSES | {SUMMARY, METHOD, CONTEXT, LIMITATION, OBSERVATION}

STATUSES = ("DRAFT", "UNDER_REVIEW", "REVISION_REQUESTED", "APPROVED", "FINALIZED")
TRANSITIONS = {
    "DRAFT": {"DRAFT", "UNDER_REVIEW"},
    "UNDER_REVIEW": {"REVISION_REQUESTED", "APPROVED"},
    "REVISION_REQUESTED": {"DRAFT"},
    "APPROVED": {"FINALIZED", "REVISION_REQUESTED"},
    "FINALIZED": set(),
}
REPORT_TYPES = ("EXECUTIVE", "TECHNICAL")
DISPOSITIONS = ("ACCEPTED", "DISPUTED", "EXCLUDED")

DRAFT_MARK = "DRAFT - NOT APPROVED - FOR INTERNAL REVIEW ONLY"
APPROVED_MARK = "APPROVED - NOT YET FINALIZED"
FINAL_MARK = "FINAL REPORT"
MARKS = {"DRAFT": DRAFT_MARK, "UNDER_REVIEW": DRAFT_MARK, "REVISION_REQUESTED": DRAFT_MARK,
         "APPROVED": APPROVED_MARK, "FINALIZED": FINAL_MARK}

DISCLAIMER = (
    "This report was assembled by the TRINETRA Forensic Reporting Agent from the stored outputs of the case's "
    "analysis agents and reviewed by the people named in its review record. Statements marked FACT are stated "
    "by the cited records; HYPOTHESIS statements are produced by documented algorithms and are not established "
    "facts; CONFLICT statements record disagreement between sources. A verified citation shows that the cited "
    "record exists in the case and is unchanged since acquisition: it does not establish that the record is "
    "true, complete or legally admissible, and it does not establish anyone's guilt or intent.")

LIMITS = {"statement_chars": 2000, "observation_chars": 2000, "observations": 100, "citations_per_statement": 200,
          "figure_nodes": 60, "figure_days": 120, "figure_bars": 12, "summary_sentences": 12}


def uid(prefix: str, *parts) -> str:
    return f"{prefix}-{uuid.uuid5(NAMESPACE_TRINETRA, '|'.join(str(p) for p in parts)).hex[:20].upper()}"
