"""Report exports (program Module 12, M12.08): structured JSON, PDF and DOCX.

The export document is built from a report version *after* redaction (``redaction.Redactor``), so every
format carries exactly the same, already-redacted content. PDF pages are drawn by a small built-in writer
(standard Helvetica, vector figures, no images, no compression, no metadata beyond a generic title); DOCX is a
minimal WordprocessingML package whose figures appear as data tables (the drawn figures are in the PDF and,
as SVG, in the JSON export). Bytes are deterministic for the same document.
"""
from __future__ import annotations

import io
import json
import textwrap
import zipfile

from dfap.trinetra.docformat import DOCX_CONTENT_TYPES, DOCX_RELS, docx_para, docx_table, pdf_text
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.reporting import charts
from dfap.trinetra.reporting.model import MARKS, SECTIONS


def document(*, content: dict, report: dict, version_row: dict, history: list[dict], approval: dict | None,
             manifest: dict | None, redaction: dict) -> dict:
    state = report["status"]
    figures = {f["figure_id"]: charts.to_svg(charts.primitives(f)) for f in content.get("figures", [])}
    doc = {"document_type": "TRINETRA_FORENSIC_REPORT", "schema": content["schema"], "state": state,
           "marking": MARKS[state],
           "report": {"report_id": report["report_id"], "report_number": report["report_number"],
                      "report_type": report["report_type"], "status": state, "version": version_row["version"],
                      "content_sha256": version_row["content_sha256"], "case_id": report["case_id"]},
           "review_record": [{k: h[k] for k in ("at", "actor", "action", "from_status", "to_status", "report_version")}
                             for h in history],
           "approval": approval, "redaction": redaction, "content": content, "figures_svg": figures,
           "evidence_manifest": manifest,
           "notice": "Approval and finalization are TRINETRA review records. A verified citation shows a record "
                     "exists and is unchanged; it does not establish that the record is true or admissible."}
    doc["document_sha256"] = sha256_text(canonical_json(doc))
    return doc


# --------------------------------------------------------------------------- layout items
def items(doc: dict) -> list[tuple]:
    c = doc["content"]
    opts = c["template"]["options"]
    limit = opts["max_statements_per_section"]
    out = [("mark", doc["marking"]),
           ("title", f"Forensic report {doc['report']['report_number']} - version {doc['report']['version']}"),
           ("small", f"{c['template']['title']} ({doc['report']['report_type']}); case {doc['report']['case_id']}; "
                     f"redaction {doc['redaction']['policy']}; content SHA-256 {doc['report']['content_sha256']}")]
    sections = {s["section_id"]: s for s in c["sections"]}
    figures = {f["figure_id"]: f for f in c.get("figures", [])}
    used = set()
    for sid in c["template"]["sections"]:
        sec = sections[sid]
        out.append(("h", SECTIONS[sid]))
        stmts = sec["statements"]
        for s in stmts[:limit]:
            cites = s.get("citations", [])
            used.update(cites)
            tag = s["classification"]
            ref = (f"  [cites {', '.join(cites[:6])}{f' +{len(cites) - 6}' if len(cites) > 6 else ''}]" if cites else "")
            derived = f"  [restates {', '.join(s['derived_from'][:8])}]" if s.get("derived_from") else ""
            flags = f"  [{', '.join(s['flags'])}]" if s.get("flags") else ""
            disp = f"  [investigator: {s['investigator_disposition']}]" if s.get("investigator_disposition") else ""
            out.append(("p", f"{s['statement_id']} {tag}: {s['text']}{ref}{derived}{flags}{disp}"))
        if len(stmts) > limit:
            out.append(("small", f"{len(stmts) - limit} further statement(s) in this section are in the JSON export."))
        for t in sec.get("tables", []):
            if sid == "references":
                continue
            out.append(("table", t["title"], t["rows"][: limit + 1]))
        if opts["include_figures"]:
            for fid in sec.get("figures", []):
                if fid in figures:
                    out.append(("figure", figures[fid]))
    refs = sections["references"]["tables"][0]["rows"] if sections["references"]["tables"] else [[]]
    rows = refs if opts["include_citation_appendix"] else [refs[0]] + [r for r in refs[1:] if r and r[0] in used]
    out.append(("table", "Citation table" + ("" if opts["include_citation_appendix"] else " (citations used above)"),
                rows))
    if c.get("excluded_statements"):
        out.append(("h", "Excluded statements"))
        for e in c["excluded_statements"][:limit]:
            out.append(("small", f"{e['statement_id']} ({', '.join(e['flags'])}): {e['text'][:400]}"))
    out.append(("h", "Review record"))
    for h in doc["review_record"]:
        out.append(("small", f"{h['at'][:19]}Z {h['actor']}: {h['action']} -> {h['to_status']} (v{h['report_version']})"))
    if doc.get("approval"):
        a = doc["approval"]
        out.append(("small", f"Approved by {a.get('approved_by')} at {a.get('approved_at', '')[:19]}Z, bound to "
                             f"content SHA-256 {a.get('content_sha256')}"))
    v = c["validation"]
    out.append(("h", "Validation"))
    out.append(("small", f"{v['statements']} statements; {v['facts']} facts ({v['facts_with_verified_citations']} with "
                         f"verified citations), {v['hypotheses']} hypotheses, {v['conflicts']} conflicts, "
                         f"{v['excluded']} excluded; {v['citations_verified']} of {v['citations']} citations "
                         f"verified; factual accuracy {v['factual_accuracy']}. Summary mode: "
                         f"{c['narrative'].get('mode')}."))
    if doc.get("evidence_manifest"):
        m = doc["evidence_manifest"]
        head = m.get("custody_head")
        head = head.get("head_hash") or head.get("head") if isinstance(head, dict) else head
        out.append(("small", f"Evidence manifest {m.get('manifest_sha256')}: {len(m.get('evidence', []))} item(s), "
                             f"custody head {head}."))
    out.append(("h", "Notice"))
    out.append(("p", c["disclaimer"]))
    out.append(("small", doc["notice"]))
    out.append(("small", f"Document SHA-256: {doc['document_sha256']}"))
    return out


def export_json(doc: dict) -> bytes:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False).encode()


# --------------------------------------------------------------------------- PDF
PAGE_W, PAGE_H, MARGIN = 595, 842, 50
STYLE = {"mark": ("F2", 11, 15), "title": ("F2", 13, 18), "h": ("F2", 11, 17), "p": ("F1", 9, 12),
         "small": ("F1", 7.5, 10)}
WRAP = {"mark": 80, "title": 70, "h": 80, "p": 100, "small": 125}


def export_pdf(doc: dict) -> bytes:
    pages, ops, y = [], [], PAGE_H - 75

    def new_page():
        nonlocal ops, y
        if ops:
            pages.append(ops)
        ops, y = [], PAGE_H - 75

    def need(h):
        if y - h < 50:
            new_page()

    def line(style, text):
        nonlocal y
        font, size, lead = STYLE[style]
        need(lead)
        ops.append(f"BT /{font} {size} Tf {MARGIN} {y} Td ({pdf_text(text)}) Tj ET")
        y -= lead

    for item in items(doc):
        kind = item[0]
        if kind in STYLE:
            if kind == "h":
                need(40)
                y -= 4
            for w in textwrap.wrap(item[1], WRAP[kind]) or [""]:
                line(kind, w)
        elif kind == "table":
            line("p", item[1])
            for row in item[2]:
                cells = [str(c)[:72] for c in row]   # wide enough for a full SHA-256; rows wrap
                for w in textwrap.wrap(" | ".join(cells), WRAP["small"]) or [""]:
                    line("small", w)
            y -= 4
        elif kind == "figure":
            fig = item[1]
            scale = (PAGE_W - 2 * MARGIN) / charts.W
            h = charts.H * scale
            need(h + 30)
            ops.extend(charts.to_pdf_ops(charts.primitives(fig), x0=MARGIN, y0=y, scale=scale))
            y -= h + 6
            for w in textwrap.wrap(f"Figure {fig['figure_id']}: {fig['caption']}", WRAP["small"]):
                line("small", w)
            y -= 4
    new_page()
    objects = []

    def obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)
    catalog, pages_id = obj(b""), obj(b"")
    font = obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    bold = obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for n, page in enumerate(pages, 1):
        head = [f"BT /F2 9 Tf {MARGIN} 812 Td ({pdf_text(doc['marking'])}) Tj ET"]
        label = f"Page {n} of {len(pages)} - {doc['marking']} - {doc['report']['report_number']}"
        foot = [f"BT /F1 7 Tf {MARGIN} 28 Td ({pdf_text(label)}) Tj ET"]
        stream = "\n".join(head + page + foot).encode("latin-1", "replace")
        content = obj(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(obj((f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Contents {content} "
                         f"0 R /Resources << /Font << /F1 {font} 0 R /F2 {bold} 0 R >> >> >>").encode()))
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    objects[pages_id - 1] = (f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
                             ).encode()
    title = f"TRINETRA forensic report {doc['report']['report_number']} {doc['state']}"
    info = obj(f"<< /Title ({pdf_text(title)}) "
               f"/Producer (TRINETRA Forensic Reporting) >>".encode())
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
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\nstartxref\n{xref}\n"
              "%%EOF\n".encode())
    return out.getvalue()


# --------------------------------------------------------------------------- DOCX
def export_docx(doc: dict) -> bytes:
    body = []
    colour = {"FINALIZED": "1F4E79", "APPROVED": "7F6000"}.get(doc["state"], "C00000")
    for item in items(doc):
        kind = item[0]
        if kind == "mark":
            body.append(docx_para(item[1], bold=True, size=28, color=colour))
        elif kind == "title":
            body.append(docx_para(item[1], bold=True, size=30))
        elif kind == "h":
            body.append(docx_para(item[1], bold=True, size=24))
        elif kind == "p":
            body.append(docx_para(item[1]))
        elif kind == "small":
            body.append(docx_para(item[1], size=16))
        elif kind == "table":
            body.append(docx_para(item[1], bold=True))
            body.append(docx_table(item[2]))
        elif kind == "figure":
            fig = item[1]
            body.append(docx_para(f"Figure {fig['figure_id']}: {fig['title']}", bold=True))
            body.append(docx_para(fig["caption"], size=16))
            body.append(docx_table(charts.data_table(fig)))
            body.append(docx_para("The drawn figure is in the PDF export and, as SVG, in the JSON export.", size=16))
    body.append(docx_para(doc["marking"], bold=True, color=colour))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           + "".join(body) + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("[Content_Types].xml", DOCX_CONTENT_TYPES), ("_rels/.rels", DOCX_RELS),
                           ("word/document.xml", xml)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out.getvalue()


EXPORTERS = {"json": (export_json, "application/json"), "pdf": (export_pdf, "application/pdf"),
             "docx": (export_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
