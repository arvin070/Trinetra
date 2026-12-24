"""Request documents and exports (program Module 10, M10.05 and M10.08).

A document is a structured, hash-identified rendering of one request version. It is an APPROVED document
only when that exact version was approved (the approval is bound to the version's content hash);
otherwise every page says it is a draft and not for issue. PDF and DOCX are written by small built-in
writers (no new dependency): plain text layout, deterministic bytes, no signatures and no images.
"""
from __future__ import annotations

import io
import json
import textwrap
import zipfile

from dfap.trinetra.docformat import DOCX_CONTENT_TYPES as _CT
from dfap.trinetra.docformat import DOCX_RELS as _RELS
from dfap.trinetra.docformat import docx_para as _para
from dfap.trinetra.docformat import pdf_text as _pdf_text
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.ldra.model import CATEGORIES, DISCLAIMER, LDRA_VERSION, OBJECTIVES
from dfap.trinetra.ldra.templates import render

DRAFT_MARK = "DRAFT - NOT APPROVED - NOT FOR ISSUE"
APPROVED_MARK = "APPROVED FOR MANUAL ISSUE - ISSUE IS MADE OUTSIDE TRINETRA BY AN AUTHORIZED PERSON"
BLANK = "[to be completed by an authorized person]"


def build(*, request: dict, content: dict, version: int, content_sha256: str, template: dict, approval: dict | None,
          issue: dict | None, history: list[dict], case: dict) -> dict:
    approved = approval is not None and approval["request_version"] == version and \
        approval["content_sha256"] == content_sha256
    tc = template["content"]
    period = [(t["start_time"], t["end_time"]) for t in content["targets"]]
    values = {"case_reference": case.get("case_number") or request["case_id"], "request_number": request["request_number"],
              "request_version": version, "dataset_type": content["dataset_type"],
              "recipient_name": (content.get("recipient") or {}).get("name") or BLANK,
              "period_start": min(p[0] for p in period) if period else "", "period_end": max(p[1] for p in period) if period else ""}
    recipient = content.get("recipient") or {}
    lb = tc.get("legal_basis")
    reviewed = template["status"] == "LEGALLY_REVIEWED"
    doc = {
        "document_type": "TRINETRA_LDRA_REQUEST_DOCUMENT", "schema": LDRA_VERSION,
        "state": "APPROVED" if approved else "DRAFT", "marking": APPROVED_MARK if approved else DRAFT_MARK,
        "case_reference": {"case_id": request["case_id"], "case_number": case.get("case_number"),
                           "case_title": case.get("title")},
        "request": {"request_id": request["request_id"], "request_number": request["request_number"],
                    "version": version, "status": request["status"], "content_sha256": content_sha256},
        "purpose": {"objective": content.get("objective"), "objective_text": OBJECTIVES.get(content.get("objective"), ""),
                    "statement": content["purpose"]},
        "investigative_justification": content["justification"],
        "investigative_question": content.get("question"),
        "supporting_evidence": content["supporting_evidence"],
        "requested_record_categories": [{"category": c, "description": CATEGORIES[content["dataset_type"]].get(c, "")}
                                        for t in content["targets"] for c in t["requested_categories"]],
        "scope": {"dataset_type": content["dataset_type"], "time_zone": "UTC",
                  "targets": [{k: t[k] for k in ("target_type", "target_value", "start_time", "end_time",
                                                 "requested_categories", "justification")} for t in content["targets"]]},
        "recipient": {"name": recipient.get("name") or BLANK, "provider_id": recipient.get("provider_id") or BLANK,
                      "address": recipient.get("address") or BLANK, "contact": recipient.get("contact") or BLANK},
        "authorization": {
            "authority_type": (approval or {}).get("authority_type") or BLANK,
            "authority_reference": (approval or {}).get("authority_reference") or BLANK,
            "issuing_authority": (approval or {}).get("issuing_authority") or BLANK,
            "legal_basis": (lb or {}).get("text") if (lb and reviewed) else None,
            "legal_basis_references": (lb or {}).get("references", []) if (lb and reviewed) else [],
            "legal_basis_source": ({"template_id": template["template_id"], "version": template["version"],
                                    "review_reference": template["reviews"][-1]["reference"]} if (lb and reviewed)
                                   else "No legally reviewed legal basis: TRINETRA does not supply legal references."),
            "issuing_officer": BLANK, "signature": "To be signed by the issuing authority outside TRINETRA.",
        },
        "review_and_approval": {
            "history": [{"at": h["at"], "actor": h["actor"], "action": h["action"], "to_status": h["to_status"],
                         "request_version": h["request_version"]} for h in history],
            "approved_by": (approval or {}).get("approver") if approved else None,
            "approver_role": (approval or {}).get("approver_role") if approved else None,
            "approved_at": (approval or {}).get("at") if approved else None,
            "approval_bound_sha256": (approval or {}).get("content_sha256") if approved else None,
            "note": "Review and approval are TRINETRA internal records; they are not themselves legal authority.",
        },
        "manual_issue": ({k: issue[k] for k in ("method", "issued_at", "external_reference", "recorded_by")}
                         if issue and approved else None),
        "template": {"template_id": template["template_id"], "version": template["version"],
                     "status": template["status"], "jurisdiction": tc["jurisdiction"], "title": tc["title"]},
        "template_sections": [{"heading": render(s["heading"], values), "body": render(s["body"], values)}
                              for s in tc["sections"]],
        "disclaimer": DISCLAIMER,
    }
    doc["document_sha256"] = sha256_text(canonical_json(doc))
    return doc


def text_lines(doc: dict) -> list[tuple[str, str]]:
    """(style, text) lines: style is 'mark', 'h' (heading) or 'p'."""
    out = [("mark", doc["marking"]), ("h", "Evidence request " + doc["request"]["request_number"]
                                      + f" (version {doc['request']['version']})")]
    c = doc["case_reference"]

    def section(title, items):
        out.append(("h", title))
        out.extend(("p", i) for i in items)

    section("Case reference", [f"Case: {c['case_id']}" + (f" ({c['case_number']})" if c.get("case_number") else ""),
                               f"Request status: {doc['request']['status']}",
                               f"Content SHA-256: {doc['request']['content_sha256']}"])
    section("Request purpose", [doc["purpose"]["objective_text"], doc["purpose"]["statement"]])
    section("Investigative justification", [doc["investigative_justification"]]
            + ([f"Question: {doc['investigative_question']}"] if doc.get("investigative_question") else []))
    section("Requested records and scope (times in UTC)",
            [f"{t['target_type']} {t['target_value']}: {t['start_time']} to {t['end_time']}; categories: "
             f"{', '.join(t['requested_categories'])}" for t in doc["scope"]["targets"]]
            + [f"{x['category']}: {x['description']}" for x in doc["requested_record_categories"]])
    section("Supporting evidence references",
            [f"{r.get('source_name') or r['evidence_id']} / {r['record_id']} / row SHA-256 {r['row_sha256']}"
             for r in doc["supporting_evidence"]])
    r = doc["recipient"]
    section("Recipient", [f"Name: {r['name']}", f"Provider id: {r['provider_id']}", f"Address: {r['address']}",
                          f"Contact: {r['contact']}"])
    a = doc["authorization"]
    section("Authorization (completed by the approving authority)",
            [f"Authority type: {a['authority_type']}", f"Authority reference: {a['authority_reference']}",
             f"Issuing authority: {a['issuing_authority']}",
             "Legal basis: " + (a["legal_basis"] or "not supplied (no legally reviewed template text)"),
             *[f"Reference: {x}" for x in a["legal_basis_references"]],
             f"Issuing officer: {a['issuing_officer']}", f"Signature: {a['signature']}"])
    for s in doc["template_sections"]:
        section(s["heading"], [s["body"]])
    ra = doc["review_and_approval"]
    section("Review and approval record",
            [f"{h['at']} {h['actor']}: {h['action']} -> {h['to_status']} (v{h['request_version']})" for h in ra["history"]]
            + ([f"Approved by {ra['approved_by']} ({ra['approver_role']}) at {ra['approved_at']}; bound to "
                f"{ra['approval_bound_sha256']}"] if ra["approved_by"] else ["Not approved."]) + [ra["note"]])
    if doc.get("manual_issue"):
        m = doc["manual_issue"]
        section("Manual issue record", [f"Issued {m['issued_at']} by {m['method']} (reference {m['external_reference']}), "
                                        f"recorded by {m['recorded_by']}"])
    t = doc["template"]
    section("Template", [f"{t['template_id']} v{t['version']} ({t['status']}, jurisdiction {t['jurisdiction']})"])
    section("Notice", [doc["disclaimer"]])
    out.append(("p", f"Document SHA-256: {doc['document_sha256']}"))
    return out


def export_json(doc: dict) -> bytes:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False).encode()


def export_pdf(doc: dict) -> bytes:
    lines = []
    for style, text in text_lines(doc):
        width = 80 if style == "h" else 98
        wrapped = textwrap.wrap(text, width) or [""]
        lines.extend((style, w) for w in wrapped)
    per_page = 58
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)] or [[]]
    objects = []

    def obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = obj(b"")  # placeholder, filled below
    pages_id = obj(b"")
    font = obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for n, page in enumerate(pages, 1):
        ops = [f"BT /F2 10 Tf 50 805 Td ({_pdf_text(doc['marking'])}) Tj ET"]
        y = 780
        for style, text in page:
            f, size = ("F2", 11) if style in {"h", "mark"} else ("F1", 9)
            if style == "h":
                y -= 4
            ops.append(f"BT /{f} {size} Tf 50 {y} Td ({_pdf_text(text)}) Tj ET")
            y -= 13
        ops.append(f"BT /F1 8 Tf 50 30 Td ({_pdf_text(f'Page {n} of {len(pages)} - ' + doc['marking'])}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        content = obj(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(obj((f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 595 842] /Contents {content} 0 R "
                         f"/Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R >> >> >>").encode()))
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    objects[pages_id - 1] = (f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
                             ).encode()
    info = obj(f"<< /Title ({_pdf_text('TRINETRA ' + doc['state'] + ' ' + doc['request']['request_number'])}) "
               f"/Producer (TRINETRA LDRA) >>".encode())
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n%%EOF\n"
              .encode())
    return out.getvalue()


def export_docx(doc: dict) -> bytes:
    body = []
    color = "C00000" if doc["state"] == "DRAFT" else "1F4E79"
    for style, text in text_lines(doc):
        if style == "mark":
            body.append(_para(text, bold=True, size=32, color=color))
        elif style == "h":
            body.append(_para(text, bold=True, size=24))
        else:
            body.append(_para(text))
    body.append(_para(doc["marking"], bold=True, color=color))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(body) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("[Content_Types].xml", _CT), ("_rels/.rels", _RELS), ("word/document.xml", xml)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out.getvalue()


EXPORTERS = {"json": (export_json, "application/json"), "pdf": (export_pdf, "application/pdf"),
             "docx": (export_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
