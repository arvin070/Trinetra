// Knowledge graph layout (pure) and canvas renderer (DOM). The layout is deterministic: nodes start on a
// circle ordered by type and label, then a fixed number of force iterations run (grid-bucketed repulsion,
// so large graphs stay near-linear). Canvas rendering, level-of-detail labels and viewport culling keep
// several thousand edges interactive.
export const EDGE_STYLE = {
    OBSERVED: { dash: [], label: 'Observed in cited records' },
    VERIFIED: { dash: [], label: 'Observed in cited records' },
    INFERRED: { dash: [7, 4], label: 'Inferred by an algorithm (not observed)' },
    CANDIDATE: { dash: [2, 3], label: 'Candidate / uncertain - needs review' },
    DISPUTED: { dash: [5, 2], label: 'Disputed / contradicted' },
    CONTRADICTED: { dash: [5, 2], label: 'Disputed / contradicted' },
};

export function layout(nodes, edges, { iterations = 120, size = 1000 } = {}) {
    const order = [...nodes].sort((a, b) => (a.type || '').localeCompare(b.type || '') ||
        String(a.label).localeCompare(String(b.label)) || String(a.id).localeCompare(String(b.id)));
    const n = order.length;
    const pos = new Map();
    const r0 = size * 0.4;
    order.forEach((node, i) => {
        const t = (2 * Math.PI * i) / Math.max(1, n);
        pos.set(node.id, { x: size / 2 + r0 * Math.cos(t), y: size / 2 + r0 * Math.sin(t), vx: 0, vy: 0 });
    });
    if (n < 2) return pos;
    const k = Math.sqrt((size * size) / n) * 0.6;
    const cell = k * 2;
    const links = edges.filter((e) => pos.has(e.source) && pos.has(e.target));
    for (let it = 0; it < iterations; it++) {
        const temp = (size / 10) * (1 - it / iterations);
        const grid = new Map();
        for (const [id, p] of pos) {
            const key = `${Math.floor(p.x / cell)},${Math.floor(p.y / cell)}`;
            if (!grid.has(key)) grid.set(key, []);
            grid.get(key).push(id);
        }
        for (const [id, p] of pos) {
            p.vx = 0; p.vy = 0;
            const gx = Math.floor(p.x / cell), gy = Math.floor(p.y / cell);
            for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) {
                for (const other of grid.get(`${gx + dx},${gy + dy}`) || []) {
                    if (other === id) continue;
                    const q = pos.get(other);
                    let ddx = p.x - q.x, ddy = p.y - q.y;
                    let d = Math.hypot(ddx, ddy);
                    if (d < 0.01) { ddx = 0.01 * (id < other ? 1 : -1); ddy = 0.01; d = 0.015; }
                    const f = (k * k) / d;
                    p.vx += (ddx / d) * f; p.vy += (ddy / d) * f;
                }
            }
        }
        for (const e of links) {
            const a = pos.get(e.source), b = pos.get(e.target);
            const dx = a.x - b.x, dy = a.y - b.y;
            const d = Math.max(0.01, Math.hypot(dx, dy));
            const f = (d * d) / k;
            a.vx -= (dx / d) * f; a.vy -= (dy / d) * f;
            b.vx += (dx / d) * f; b.vy += (dy / d) * f;
        }
        for (const p of pos.values()) {
            p.vx += (size / 2 - p.x) * 0.01; p.vy += (size / 2 - p.y) * 0.01;   // gentle gravity
            const d = Math.hypot(p.vx, p.vy) || 1;
            p.x += (p.vx / d) * Math.min(d, temp);
            p.y += (p.vy / d) * Math.min(d, temp);
        }
    }
    return pos;
}

/** Point -> node id within radius (world coordinates). */
export function hitTest(pos, x, y, radius = 10) {
    let best = null, bestD = radius;
    for (const [id, p] of pos) {
        const d = Math.hypot(p.x - x, p.y - y);
        if (d <= bestD) { best = id; bestD = d; }
    }
    return best;
}

export function filterGraph(nodes, edges, { types, statuses, query } = {}) {
    const q = (query || '').trim().toLowerCase();
    const keepNode = new Set(nodes.filter((n) => (!types || !types.size || types.has(n.type)) &&
        (!q || String(n.label).toLowerCase().includes(q) || n.id.toLowerCase().includes(q))).map((n) => n.id));
    const keptEdges = edges.filter((e) => keepNode.has(e.source) && keepNode.has(e.target) &&
        (!statuses || !statuses.size || statuses.has(e.status)));
    if (q) {   // a search keeps the matching nodes' neighbours too
        for (const e of edges) {
            if (keepNode.has(e.source) || keepNode.has(e.target)) { keepNode.add(e.source); keepNode.add(e.target); }
        }
    }
    return { nodes: nodes.filter((n) => keepNode.has(n.id)), edges: q ? edges.filter((e) => keepNode.has(e.source) &&
        keepNode.has(e.target) && (!statuses || !statuses.size || statuses.has(e.status))) : keptEdges };
}

export class GraphView {
    constructor(canvas, { colours, onSelect }) {
        Object.assign(this, { canvas, colours, onSelect });
        this.ctx = canvas.getContext('2d');
        this.view = { x: 0, y: 0, scale: 0.6 };
        this.selected = null; this.nodes = []; this.edges = []; this.pos = new Map();
        this._bind();
    }

    setData(nodes, edges) {
        this.nodes = nodes; this.edges = edges;
        this.byId = new Map(nodes.map((n) => [n.id, n]));
        this.pos = layout(nodes, edges, { iterations: nodes.length > 800 ? 40 : 120 });
        this.fit();
    }

    fit() {
        const { width, height } = this._size();
        if (!this.pos.size) { this.draw(); return; }
        const xs = [...this.pos.values()].map((p) => p.x), ys = [...this.pos.values()].map((p) => p.y);
        const w = Math.max(...xs) - Math.min(...xs) + 80, hgt = Math.max(...ys) - Math.min(...ys) + 80;
        this.view.scale = Math.min(width / w, height / hgt, 2);
        this.view.x = width / 2 - ((Math.min(...xs) + Math.max(...xs)) / 2) * this.view.scale;
        this.view.y = height / 2 - ((Math.min(...ys) + Math.max(...ys)) / 2) * this.view.scale;
        this.draw();
    }

    zoom(factor, cx, cy) {
        const { width, height } = this._size();
        cx = cx ?? width / 2; cy = cy ?? height / 2;
        const s = Math.max(0.05, Math.min(8, this.view.scale * factor));
        this.view.x = cx - ((cx - this.view.x) * s) / this.view.scale;
        this.view.y = cy - ((cy - this.view.y) * s) / this.view.scale;
        this.view.scale = s;
        this.draw();
    }

    select(id) { this.selected = id; this.draw(); if (this.onSelect) this.onSelect(id ? this.byId.get(id) : null); }

    _size() {
        const r = this.canvas.getBoundingClientRect();
        const dpr = globalThis.devicePixelRatio || 1;
        if (this.canvas.width !== Math.round(r.width * dpr)) { this.canvas.width = Math.round(r.width * dpr); this.canvas.height = Math.round(r.height * dpr); }
        return { width: r.width, height: r.height, dpr };
    }

    draw() {
        const { width, height, dpr } = this._size();
        const c = this.ctx; const v = this.view; const col = this.colours();
        c.setTransform(dpr, 0, 0, dpr, 0, 0);
        c.clearRect(0, 0, width, height);
        c.save(); c.translate(v.x, v.y); c.scale(v.scale, v.scale);
        const minX = -v.x / v.scale, minY = -v.y / v.scale, maxX = minX + width / v.scale, maxY = minY + height / v.scale;
        const visible = (p) => p.x >= minX - 20 && p.x <= maxX + 20 && p.y >= minY - 20 && p.y <= maxY + 20;
        const neighbours = new Set();
        for (const e of this.edges) {
            const a = this.pos.get(e.source), b = this.pos.get(e.target);
            if (!a || !b || (!visible(a) && !visible(b))) continue;
            const hi = this.selected && (e.source === this.selected || e.target === this.selected);
            if (hi) { neighbours.add(e.source); neighbours.add(e.target); }
            const st = EDGE_STYLE[e.status] || EDGE_STYLE.CANDIDATE;
            c.setLineDash(st.dash.map((d) => d / Math.max(0.5, v.scale)));
            c.strokeStyle = e.status === 'INFERRED' ? col.inferred : e.status === 'CANDIDATE' ? col.candidate :
                (e.status === 'DISPUTED' || e.status === 'CONTRADICTED') ? col.bad : col.observed;
            c.globalAlpha = this.selected && !hi ? 0.12 : 0.6;
            c.lineWidth = (hi ? 2.2 : 1) / v.scale;
            c.beginPath(); c.moveTo(a.x, a.y); c.lineTo(b.x, b.y); c.stroke();
        }
        c.setLineDash([]); c.globalAlpha = 1;
        const showLabels = v.scale > 0.7 || this.nodes.length <= 60;
        for (const n of this.nodes) {
            const p = this.pos.get(n.id);
            if (!p || !visible(p)) continue;
            const dim = this.selected && n.id !== this.selected && !neighbours.has(n.id);
            c.globalAlpha = dim ? 0.25 : 1;
            c.fillStyle = col.types[n.type] || col.text;
            c.beginPath(); c.arc(p.x, p.y, (n.id === this.selected ? 9 : 6) / Math.sqrt(v.scale), 0, 2 * Math.PI); c.fill();
            if (n.contested) { c.strokeStyle = col.bad; c.lineWidth = 2 / v.scale; c.stroke(); }
            if (showLabels || n.id === this.selected || neighbours.has(n.id)) {
                c.fillStyle = col.text; c.font = `${11 / v.scale}px system-ui, sans-serif`;
                c.fillText(String(n.label).slice(0, 28), p.x + 9 / v.scale, p.y + 4 / v.scale);
            }
        }
        c.restore();
    }

    _bind() {
        let drag = null;
        const world = (e) => {
            const r = this.canvas.getBoundingClientRect();
            return { x: (e.clientX - r.left - this.view.x) / this.view.scale, y: (e.clientY - r.top - this.view.y) / this.view.scale,
                sx: e.clientX - r.left, sy: e.clientY - r.top };
        };
        this.canvas.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, vx: this.view.x, vy: this.view.y, moved: false };
            this.canvas.setPointerCapture(e.pointerId); });
        this.canvas.addEventListener('pointermove', (e) => {
            if (!drag) return;
            const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
            if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
            this.view.x = drag.vx + dx; this.view.y = drag.vy + dy; this.draw();
        });
        this.canvas.addEventListener('pointerup', (e) => {
            if (drag && !drag.moved) { const w = world(e); this.select(hitTest(this.pos, w.x, w.y, 12 / this.view.scale)); }
            drag = null;
        });
        this.canvas.addEventListener('wheel', (e) => { e.preventDefault(); const w = world(e); this.zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, w.sx, w.sy); },
            { passive: false });
        this.canvas.addEventListener('keydown', (e) => {
            const ids = this.nodes.map((n) => n.id);
            if (e.key === '+' || e.key === '=') this.zoom(1.2);
            else if (e.key === '-') this.zoom(1 / 1.2);
            else if (e.key === '0') this.fit();
            else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
                const i = ids.indexOf(this.selected);
                this.select(ids[(i + (e.key === 'ArrowRight' ? 1 : -1) + ids.length) % ids.length]);
            } else if (e.key === 'Escape') this.select(null);
            else return;
            e.preventDefault();
        });
    }
}
