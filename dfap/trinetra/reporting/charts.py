"""Report figures (program Module 12, M12.06): knowledge graph, timeline and activity / anomaly charts.

A figure is stored as *data* (nodes, edges, bars, labels) in the report version. Drawing happens at export,
after redaction, from that data: ``primitives`` turns it into lines, rectangles, circles and text, which
``to_svg`` and ``to_pdf_ops`` render without any plotting dependency. Layouts are deterministic (sorted
inputs, no randomness), so the same report version always draws the same picture.

Inferred and uncertain content is never drawn like observed content: observed relationships are solid,
inferred ones dashed, candidate / uncertain ones dotted and contradicted ones red, and every figure carries a
legend and a caption that says so.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from xml.sax.saxutils import escape

from dfap.trinetra.docformat import pdf_text
from dfap.trinetra.reporting.model import LIMITS

W, H = 720, 440
EDGE_STYLE = {"OBSERVED": {"stroke": "#4a5a6a", "dash": None, "label": "observed in cited records"},
              "VERIFIED": {"stroke": "#4a5a6a", "dash": None, "label": "observed in cited records"},
              "INFERRED": {"stroke": "#1f6fb2", "dash": [6, 4], "label": "inferred by an algorithm (not observed)"},
              "CANDIDATE": {"stroke": "#c07a00", "dash": [2, 3], "label": "candidate / uncertain (needs review)"},
              "UNCERTAIN": {"stroke": "#c07a00", "dash": [2, 3], "label": "candidate / uncertain (needs review)"},
              "CONTRADICTED": {"stroke": "#c0392b", "dash": [4, 2], "label": "contradicted by other evidence"}}
NODE_COLOURS = {"PERSON": "#7b4fa0", "PHONE": "#2e86ab", "FINANCIAL_ACCOUNT": "#3c9d5d", "IP_ADDRESS": "#d08c2a",
                "DEVICE": "#8a6d3b", "EMAIL": "#b84a62"}
DOMAIN_COLOURS = {"CDR": "#2e86ab", "IPDR": "#d08c2a", "FINANCIAL": "#3c9d5d", "SOCIAL": "#7b4fa0",
                  "LOCATION": "#8a6d3b"}
OTHER = "#888888"


# --------------------------------------------------------------------------- figure data
def graph_figure(graph: dict, graph_version: int) -> dict:
    nodes, edges = graph["nodes"], graph["edges"]
    degree = Counter()
    for e in edges.values():
        degree[e["source"]] += 1
        degree[e["target"]] += 1
    keep = sorted(nodes, key=lambda n: (-degree[n], nodes[n].get("label") or "", n))[:LIMITS["figure_nodes"]]
    keep_set = set(keep)
    shown = [e for e in sorted(edges.values(), key=lambda e: e["edge_id"])
             if e["source"] in keep_set and e["target"] in keep_set]
    statuses = Counter(e.get("status", "OBSERVED") for e in shown)
    return {"figure_id": "FIG-GRAPH", "kind": "KNOWLEDGE_GRAPH", "title": f"Knowledge graph (version {graph_version})",
            "caption": (f"{len(keep)} of {len(nodes)} entities (highest degree first) and {len(shown)} of {len(edges)} "
                        "relationships. Solid lines are relationships observed in cited records; dashed lines are "
                        "inferred by an algorithm; dotted lines are candidates that need review; red lines are "
                        "contradicted. Only observed relationships are stated by the evidence."),
            "nodes": [{"id": n, "label": nodes[n].get("label") or n, "type": nodes[n].get("node_type"),
                       "degree": degree[n], "disputed": bool(nodes[n].get("disputed"))} for n in keep],
            "edges": [{"source": e["source"], "target": e["target"], "type": e.get("edge_type"),
                       "status": e.get("status", "OBSERVED"), "evidence_count": e.get("evidence_count", 0)}
                      for e in shown],
            "legend": {s: EDGE_STYLE.get(s, EDGE_STYLE["CANDIDATE"])["label"] for s in sorted(statuses)},
            "counts": dict(sorted(statuses.items())), "source": {"graph_version": graph_version}}


def timeline_figure(rows: list[dict], timeline_version: int, conflict_days: set[str]) -> dict:
    per_day = defaultdict(Counter)
    approx = Counter()
    for r in rows:
        day = r["start_utc"][:10]
        per_day[day][r["domain"]] += 1
        if r["certainty"] != "EXACT":
            approx[day] += 1
    days = sorted(per_day)[-LIMITS["figure_days"]:]
    domains = sorted({d for c in per_day.values() for d in c})
    return {"figure_id": "FIG-TIMELINE", "kind": "TIMELINE", "title": f"Events per day by source domain (timeline "
                                                                      f"version {timeline_version})",
            "caption": ("Bars count timeline events per UTC day, stacked by source domain. A hatched cap marks events "
                        "whose time is approximate (uncertainty interval); a red marker marks days with conflicting "
                        "timestamps between sources. Counts describe recorded events, not behaviour."),
            "days": [{"day": d, "counts": dict(sorted(per_day[d].items())), "approximate": approx[d],
                      "conflict": d in conflict_days} for d in days],
            "domains": domains, "total_events": len(rows), "source": {"timeline_version": timeline_version}}


def activity_figure(actor_counts: Counter, labels: dict, anomalies: list[dict], anomaly_summary: dict) -> dict:
    top = actor_counts.most_common(LIMITS["figure_bars"])
    scored = sorted(anomalies, key=lambda a: (-(a.get("severity_ratio") or 0), a.get("anomaly_id", "")))[
        :LIMITS["figure_bars"]]
    return {"figure_id": "FIG-ACTIVITY", "kind": "ACTIVITY_ANOMALY", "title": "Activity by subject and anomaly scores",
            "caption": ("Left: timeline events per acting identifier (most active first). Right: anomaly severity "
                        "ratios (score relative to the detector threshold) from the anomaly detection run; an anomaly is a statistical deviation that needs review and is not "
                        "evidence of wrongdoing." + ("" if scored else " No anomalies were detected in this run.")),
            "activity": [{"subject": labels.get(a, a), "events": n} for a, n in top],
            "anomalies": [{"subject": a.get("entity_label") or a.get("entity_id") or a.get("anomaly_id"),
                           "score": round(float(a.get("severity_ratio") or 0), 3), "level": a.get("level"),
                           "detector": a.get("detector")} for a in scored],
            "anomaly_summary": anomaly_summary}


# --------------------------------------------------------------------------- primitives
def _t(x, y, s, size=9, anchor="start", color="#222222", bold=False):
    return {"t": "text", "x": round(x, 1), "y": round(y, 1), "s": str(s)[:60], "size": size, "anchor": anchor,
            "color": color, "bold": bold}


def primitives(fig: dict) -> list[dict]:
    kind = fig["kind"]
    out = [{"t": "rect", "x": 0, "y": 0, "w": W, "h": H, "fill": "#ffffff", "stroke": "#cccccc"},
           _t(12, 20, fig["title"], 11, bold=True)]
    if kind == "KNOWLEDGE_GRAPH":
        out += _graph(fig)
    elif kind == "TIMELINE":
        out += _timeline(fig)
    else:
        out += _activity(fig)
    return out


def _graph(fig):
    out, nodes = [], fig["nodes"]
    if not nodes:
        return [_t(W / 2, H / 2, "No entities in the graph", 10, "middle")]
    cx, cy, r = 250, 235, 175
    order = sorted(nodes, key=lambda n: (n["type"] or "", n["label"], n["id"]))
    pos = {n["id"]: (cx + r * math.cos(2 * math.pi * i / len(order) - math.pi / 2),
                     cy + r * math.sin(2 * math.pi * i / len(order) - math.pi / 2)) for i, n in enumerate(order)}
    for e in fig["edges"]:
        st = EDGE_STYLE.get(e["status"], EDGE_STYLE["CANDIDATE"])
        (x1, y1), (x2, y2) = pos[e["source"]], pos[e["target"]]
        out.append({"t": "line", "x1": round(x1, 1), "y1": round(y1, 1), "x2": round(x2, 1), "y2": round(y2, 1),
                    "stroke": st["stroke"], "dash": st["dash"], "w": 0.8 if e["status"] == "OBSERVED" else 1.2})
    for n in order:
        x, y = pos[n["id"]]
        rad = 4 + min(6, n["degree"] / 3)
        out.append({"t": "circle", "cx": round(x, 1), "cy": round(y, 1), "r": round(rad, 1),
                    "fill": NODE_COLOURS.get(n["type"], OTHER), "stroke": "#c0392b" if n["disputed"] else "#ffffff"})
        right = x >= cx
        out.append(_t(x + (rad + 3 if right else -rad - 3), y + 3, n["label"], 6.5, "start" if right else "end"))
    y = 50
    out.append(_t(500, y, "Relationships", 9, bold=True))
    for status, label in fig["legend"].items():
        y += 18
        st = EDGE_STYLE.get(status, EDGE_STYLE["CANDIDATE"])
        out.append({"t": "line", "x1": 500, "y1": y - 3, "x2": 530, "y2": y - 3, "stroke": st["stroke"],
                    "dash": st["dash"], "w": 1.5})
        out.append(_t(536, y, f"{status}: {fig['counts'].get(status, 0)}", 8))
        out.append(_t(536, y + 10, label, 6.5, color="#555555"))
        y += 8
    y += 22
    out.append(_t(500, y, "Entity types", 9, bold=True))
    for t in sorted({n["type"] for n in nodes if n["type"]}):
        y += 15
        out.append({"t": "circle", "cx": 506, "cy": y - 3, "r": 4, "fill": NODE_COLOURS.get(t, OTHER),
                    "stroke": "#ffffff"})
        out.append(_t(516, y, t, 8))
    if any(n["disputed"] for n in nodes):
        y += 15
        out.append({"t": "circle", "cx": 506, "cy": y - 3, "r": 4, "fill": "#ffffff", "stroke": "#c0392b"})
        out.append(_t(516, y, "red outline: disputed entity", 8))
    return out


def _timeline(fig):
    out, days = [], fig["days"]
    if not days:
        return [_t(W / 2, H / 2, "No timed events", 10, "middle")]
    left, bottom, top, right = 50, 380, 60, 690
    peak = max(sum(d["counts"].values()) for d in days) or 1
    bw = (right - left) / len(days)
    out += [{"t": "line", "x1": left, "y1": bottom, "x2": right, "y2": bottom, "stroke": "#333333", "dash": None,
             "w": 0.8},
            {"t": "line", "x1": left, "y1": bottom, "x2": left, "y2": top, "stroke": "#333333", "dash": None, "w": 0.8},
            _t(left - 6, top + 4, peak, 7, "end"), _t(left - 6, bottom, 0, 7, "end")]
    for i, d in enumerate(days):
        x, y = left + i * bw, bottom
        for dom in fig["domains"]:
            n = d["counts"].get(dom, 0)
            if not n:
                continue
            h = (bottom - top) * n / peak
            y -= h
            out.append({"t": "rect", "x": round(x + 1, 1), "y": round(y, 1), "w": round(max(bw - 2, 1), 1),
                        "h": round(h, 1), "fill": DOMAIN_COLOURS.get(dom, OTHER), "stroke": None})
        if d["approximate"]:
            out.append({"t": "rect", "x": round(x + 1, 1), "y": round(y - 4, 1), "w": round(max(bw - 2, 1), 1),
                        "h": 3, "fill": "#bbbbbb", "stroke": "#666666"})
        if d["conflict"]:
            out.append({"t": "circle", "cx": round(x + bw / 2, 1), "cy": round(y - 10, 1), "r": 3,
                        "fill": "#c0392b", "stroke": None})
        if len(days) <= 31 or i % max(1, len(days) // 15) == 0:
            out.append(_t(x + bw / 2, bottom + 12, d["day"][5:], 6, "middle"))
    lx = left
    for dom in fig["domains"]:
        out.append({"t": "rect", "x": lx, "y": 34, "w": 10, "h": 8, "fill": DOMAIN_COLOURS.get(dom, OTHER),
                    "stroke": None})
        out.append(_t(lx + 14, 41, dom, 8))
        lx += 90
    out.append({"t": "rect", "x": lx, "y": 37, "w": 10, "h": 3, "fill": "#bbbbbb", "stroke": "#666666"})
    out.append(_t(lx + 14, 41, "approximate time", 8))
    out.append({"t": "circle", "cx": lx + 125, "cy": 38, "r": 3, "fill": "#c0392b", "stroke": None})
    out.append(_t(lx + 132, 41, "conflicting timestamps", 8))
    out.append(_t(left, bottom + 30, f"UTC day (MM-DD); {fig['total_events']} events in total", 8))
    return out


def _bars(out, items, key, label_key, x0, title, colour_fn, fmt):
    out.append(_t(x0, 50, title, 9, bold=True))
    if not items:
        out.append(_t(x0, 80, "none", 8, color="#555555"))
        return
    peak = max(i[key] for i in items) or 1
    for j, it in enumerate(items):
        y = 64 + j * 26
        out.append(_t(x0, y + 9, it[label_key], 7))
        w = 150 * it[key] / peak
        out.append({"t": "rect", "x": x0 + 110, "y": y, "w": round(max(w, 1), 1), "h": 12, "fill": colour_fn(it),
                    "stroke": None})
        out.append(_t(x0 + 114 + w, y + 9, fmt(it), 7))


def _activity(fig):
    out = []
    _bars(out, fig["activity"], "events", "subject", 12, "Timeline events per acting identifier",
          lambda it: "#2e86ab", lambda it: str(it["events"]))
    level_colour = {"HIGH": "#c0392b", "MEDIUM": "#d08c2a", "LOW": "#c9b037"}
    _bars(out, fig["anomalies"], "score", "subject", 372, "Anomaly severity ratio (needs review; not wrongdoing)",
          lambda it: level_colour.get(it["level"], OTHER), lambda it: f"{it['score']} {it['level'] or ''}")
    s = fig.get("anomaly_summary") or {}
    out.append(_t(372, 400, f"Detectors run: {s.get('detectors_run', 0)}; units scored: {s.get('units_scored', 0)}; "
                            f"anomalies: {s.get('anomalies', 0)}", 7, color="#555555"))
    return out


# --------------------------------------------------------------------------- renderers
def to_svg(prims: list[dict]) -> str:
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
             'font-family="Helvetica, Arial, sans-serif">']
    for p in prims:
        if p["t"] == "rect":
            parts.append(f'<rect x="{p["x"]}" y="{p["y"]}" width="{p["w"]}" height="{p["h"]}" '
                         f'fill="{p["fill"] or "none"}" stroke="{p.get("stroke") or "none"}"/>')
        elif p["t"] == "line":
            dash = f' stroke-dasharray="{" ".join(map(str, p["dash"]))}"' if p.get("dash") else ""
            parts.append(f'<line x1="{p["x1"]}" y1="{p["y1"]}" x2="{p["x2"]}" y2="{p["y2"]}" stroke="{p["stroke"]}" '
                         f'stroke-width="{p["w"]}"{dash}/>')
        elif p["t"] == "circle":
            parts.append(f'<circle cx="{p["cx"]}" cy="{p["cy"]}" r="{p["r"]}" fill="{p["fill"] or "none"}" '
                         f'stroke="{p.get("stroke") or "none"}"/>')
        elif p["t"] == "text":
            anchor = {"start": "start", "middle": "middle", "end": "end"}[p["anchor"]]
            weight = ' font-weight="bold"' if p.get("bold") else ""
            parts.append(f'<text x="{p["x"]}" y="{p["y"]}" font-size="{p["size"]}" fill="{p["color"]}" '
                         f'text-anchor="{anchor}"{weight}>{escape(p["s"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _rgb(hexcolour):
    h = hexcolour.lstrip("#")
    return " ".join(f"{int(h[i:i + 2], 16) / 255:.3f}" for i in (0, 2, 4))


def to_pdf_ops(prims: list[dict], *, x0: float, y0: float, scale: float) -> list[str]:
    """PDF content operators drawing the figure with its top-left corner at (x0, y0) in PDF points."""
    def X(v):
        return round(x0 + v * scale, 2)

    def Y(v):
        return round(y0 - v * scale, 2)
    ops = []
    for p in prims:
        if p["t"] == "rect":
            fill, stroke = p.get("fill"), p.get("stroke")
            cmd = "B" if fill and stroke else ("f" if fill else "S")
            ops.append(f"q {_rgb(fill) + ' rg ' if fill else ''}{_rgb(stroke) + ' RG ' if stroke else ''}0.5 w "
                       f"{X(p['x'])} {Y(p['y'] + p['h'])} {round(p['w'] * scale, 2)} {round(p['h'] * scale, 2)} re "
                       f"{cmd} Q")
        elif p["t"] == "line":
            dash = f"[{' '.join(str(round(d * scale, 2)) for d in p['dash'])}] 0 d " if p.get("dash") else "[] 0 d "
            ops.append(f"q {_rgb(p['stroke'])} RG {round(p['w'] * scale, 2)} w {dash}{X(p['x1'])} {Y(p['y1'])} m "
                       f"{X(p['x2'])} {Y(p['y2'])} l S Q")
        elif p["t"] == "circle":
            cx, cy, r = X(p["cx"]), Y(p["cy"]), round(p["r"] * scale, 2)
            k = round(0.5523 * r, 2)
            path = (f"{cx + r} {cy} m {cx + r} {cy + k} {cx + k} {cy + r} {cx} {cy + r} c "
                    f"{cx - k} {cy + r} {cx - r} {cy + k} {cx - r} {cy} c "
                    f"{cx - r} {cy - k} {cx - k} {cy - r} {cx} {cy - r} c "
                    f"{cx + k} {cy - r} {cx + r} {cy - k} {cx + r} {cy} c")
            fill, stroke = p.get("fill"), p.get("stroke")
            cmd = "B" if fill and stroke else ("f" if fill else "S")
            ops.append(f"q {_rgb(fill) + ' rg ' if fill else ''}{_rgb(stroke) + ' RG ' if stroke else ''}0.6 w "
                       f"{path} {cmd} Q")
        elif p["t"] == "text":
            size = round(p["size"] * scale, 2)
            width = len(p["s"]) * size * 0.5
            x = X(p["x"]) - (width if p["anchor"] == "end" else width / 2 if p["anchor"] == "middle" else 0)
            font = "F2" if p.get("bold") else "F1"
            ops.append(f"BT {_rgb(p['color'])} rg /{font} {size} Tf {round(x, 2)} {Y(p['y'])} Td "
                       f"({pdf_text(p['s'])}) Tj ET")
    return ops


def data_table(fig: dict) -> list[list[str]]:
    """The figure's content as a table (DOCX and accessibility)."""
    if fig["kind"] == "KNOWLEDGE_GRAPH":
        labels = {n["id"]: n["label"] for n in fig["nodes"]}
        rows = [["From", "Relationship", "To", "Basis", "Evidence items"]]
        rows += [[labels[e["source"]], e["type"] or "", labels[e["target"]], e["status"], str(e["evidence_count"])]
                 for e in fig["edges"][:80]]
        return rows
    if fig["kind"] == "TIMELINE":
        rows = [["UTC day"] + fig["domains"] + ["Approximate", "Conflict"]]
        rows += [[d["day"]] + [str(d["counts"].get(x, 0)) for x in fig["domains"]]
                 + [str(d["approximate"]), "yes" if d["conflict"] else ""] for d in fig["days"]]
        return rows
    rows = [["Subject", "Timeline events"]] + [[a["subject"], str(a["events"])] for a in fig["activity"]]
    if fig["anomalies"]:
        rows += [["Anomaly subject", "Score / level"]] + [[a["subject"], f"{a['score']} {a['level'] or ''}"]
                                                          for a in fig["anomalies"]]
    return rows
