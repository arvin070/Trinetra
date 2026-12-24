"""Low-level document format helpers shared by TRINETRA document writers (LDRA requests, M10; forensic
reports, M12). No third-party dependency: PDF 1.4 objects with the standard Type 1 Helvetica fonts, and a
minimal WordprocessingML package. Output is deterministic for identical input.
"""
from __future__ import annotations

from xml.sax.saxutils import escape


def pdf_text(s: str) -> str:
    """Latin-1 PDF string literal body (unmappable characters become '?')."""
    s = s.encode("latin-1", "replace").decode("latin-1")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


DOCX_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
DOCX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
    'officeDocument" Target="word/document.xml"/></Relationships>')


def docx_para(text, *, bold=False, size=None, color=None):
    props = "".join([("<w:b/>" if bold else ""), (f'<w:color w:val="{color}"/>' if color else ""),
                     (f'<w:sz w:val="{size}"/>' if size else "")])
    return (f'<w:p><w:r>{f"<w:rPr>{props}</w:rPr>" if props else ""}'
            f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>')


def docx_table(rows: list[list[str]], *, header=True) -> str:
    """A bordered table; the first row is bold when ``header``."""
    border = ('<w:tblBorders>' + "".join(f'<w:{s} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
                                         for s in ("top", "left", "bottom", "right", "insideH", "insideV"))
              + '</w:tblBorders>')
    out = [f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>{border}</w:tblPr>']
    for i, row in enumerate(rows):
        cells = "".join(f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/></w:tcPr>'
                        f'{docx_para(str(c), bold=header and i == 0, size=16)}</w:tc>' for c in row)
        out.append(f"<w:tr>{cells}</w:tr>")
    out.append("</w:tbl>")
    return "".join(out)
