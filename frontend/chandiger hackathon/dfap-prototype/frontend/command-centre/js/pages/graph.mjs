// M13.07 Knowledge graph explorer - interactive canvas graph (select, zoom, pan, filter), relationship
// exploration and evidence-backed edge details. Observed, inferred, candidate and disputed relationships
// are drawn differently and named in the legend.
import { h, clear } from '../core/dom.mjs';
import { badge, card, kv, section, table } from '../core/ui.mjs';
import { EDGE_STYLE, GraphView, filterGraph } from '../core/graph.mjs';
import { humanize, shortHash, utc } from '../core/format.mjs';

const TYPE_COLOURS = { PERSON: '#b48ef0', PHONE: '#4db6d6', FINANCIAL_ACCOUNT: '#55c08a', IP_ADDRESS: '#e0a83a', DEVICE: '#c99a6b', EMAIL: '#ef7f97' };

export async function render(ctx) {
    const { api, caseId } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/graph`;
    const stage = h('div', { class: 'graph-stage' });
    const side = h('div');
    const controls = h('div', { class: 'toolbar' });
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Knowledge graph'),
        h('p', 'Click a node to explore it. Scroll or +/− to zoom, drag to pan, arrow keys move between nodes, 0 fits.'))),
    controls, h('div', { class: 'split' }, h('div', stage), side));

    const data = await section(stage, () => api.get(`${B}/visualization`, { query: { max_nodes: 2000, include_record_ids: false } }), () => h('span'),
        { empty: 'No graph yet: run the investigation workflow.' });
    if (!data || !data.nodes) return;
    const nodes = data.nodes.map((n) => ({ id: n.data.id, label: n.data.label, type: n.data.node_type,
        contested: !!(n.data.metadata && n.data.metadata.contested) }));
    const edges = data.edges.map((e) => ({ id: e.data.id, source: e.data.source, target: e.data.target,
        type: e.data.relationship_type, status: e.data.relationship_status, refs: e.data.evidence_event_ids || [], count: (e.data.metadata || {}).evidence_count ?? (e.data.evidence_event_ids || []).length }));
    clear(stage);
    const canvas = h('canvas', { tabindex: 0, role: 'img', 'aria-label': `Knowledge graph with ${nodes.length} entities and ${edges.length} relationships. Use the table for a text view.` });
    stage.append(canvas, h('div', { class: 'graph-legend' }, ...['OBSERVED', 'INFERRED', 'CANDIDATE', 'DISPUTED'].map((s) =>
        h('div', h('span', { class: `legend-line ${s === 'OBSERVED' ? '' : s === 'DISPUTED' ? 'contradicted' : s.toLowerCase()}` }),
            `${humanize(s)} - ${EDGE_STYLE[s].label}`))));
    const css = getComputedStyle(document.documentElement);
    const colours = () => ({ observed: css.getPropertyValue('--c-observed').trim(), inferred: css.getPropertyValue('--c-inferred').trim(),
        candidate: css.getPropertyValue('--c-candidate').trim(), bad: css.getPropertyValue('--c-bad').trim(),
        text: getComputedStyle(document.documentElement).getPropertyValue('--c-text').trim(), types: TYPE_COLOURS });
    const view = new GraphView(canvas, { colours, onSelect: (n) => showNode(n) });

    const types = new Set(); const statuses = new Set();
    const typeBoxes = [...new Set(nodes.map((n) => n.type))].sort().map((t) => {
        const cb = h('input', { type: 'checkbox', checked: true, value: t });
        cb.addEventListener('change', apply);
        return h('label', { style: { flexDirection: 'row', alignItems: 'center' } }, cb, h('span', { style: { color: TYPE_COLOURS[t] } }, '● '), humanize(t));
    });
    const statusBoxes = [...new Set(edges.map((e) => e.status))].sort().map((s) => {
        const cb = h('input', { type: 'checkbox', checked: true, value: s });
        cb.addEventListener('change', apply);
        return h('label', { style: { flexDirection: 'row', alignItems: 'center' } }, cb, humanize(s));
    });
    const search = h('input', { type: 'search', placeholder: 'Find entity', 'aria-label': 'Find entity' });
    search.addEventListener('input', () => { clearTimeout(search.t); search.t = setTimeout(apply, 250); });
    controls.append(h('fieldset', h('legend', 'Entity types'), h('div', { class: 'row' }, typeBoxes)),
        h('fieldset', h('legend', 'Relationship basis'), h('div', { class: 'row' }, statusBoxes)), search,
        h('button', { onclick: () => view.zoom(1.25), 'aria-label': 'Zoom in' }, '+'), h('button', { onclick: () => view.zoom(0.8), 'aria-label': 'Zoom out' }, '−'),
        h('button', { onclick: () => view.fit() }, 'Fit'));

    let current = { nodes, edges };
    function apply() {
        types.clear(); statuses.clear();
        typeBoxes.forEach((l) => { const cb = l.querySelector('input'); if (cb.checked) types.add(cb.value); });
        statusBoxes.forEach((l) => { const cb = l.querySelector('input'); if (cb.checked) statuses.add(cb.value); });
        current = filterGraph(nodes, edges, { types, statuses, query: search.value });
        view.setData(current.nodes, current.edges);
        overview();
    }

    function overview() {
        clear(side).append(card(`Graph version ${data.version}`, kv([['Entities shown', `${current.nodes.length} of ${nodes.length}`],
            ['Relationships shown', `${current.edges.length} of ${edges.length}`], ['Truncated by server', data.truncated ? 'yes' : 'no']]),
        h('p', { class: 'notice' }, data.interpretation),
        h('h3', 'Relationships (text view)'), table({ rows: current.edges, pageSize: 10, caption: 'Relationships', onSelect: (e) => showEdge(e), columns: [
            { label: 'From', render: (e) => label(e.source) }, { label: 'Type', render: (e) => humanize(e.type) },
            { label: 'To', render: (e) => label(e.target) }, { label: 'Basis', render: (e) => badge(e.status) },
        ] })));
    }
    const byId = new Map(nodes.map((n) => [n.id, n]));
    const label = (id) => (byId.get(id) || { label: id }).label;

    async function showNode(n) {
        if (!n) { overview(); return; }
        await section(side, () => api.get(`${B}/nodes/${n.id}`), (d) => {
            const node = d.node || d;
            const links = current.edges.filter((e) => e.source === n.id || e.target === n.id);
            return card(n.label, kv([['Entity', h('code', n.id)], ['Type', humanize(n.type)], ['Resolution', humanize(node.resolution_status || '—')],
                ['Verification', humanize(node.verification_status || '—')], ['Sources', (node.evidence_ids || []).length],
                ['First / last seen', `${utc(node.first_seen)} / ${utc(node.last_seen)}`], ['Disputed', node.disputed ? 'yes' : 'no']]),
            h('h3', `Relationships (${links.length})`), table({ rows: links, pageSize: 8, caption: 'Node relationships', onSelect: (e) => showEdge(e), columns: [
                { label: 'With', render: (e) => label(e.source === n.id ? e.target : e.source) }, { label: 'Type', render: (e) => humanize(e.type) },
                { label: 'Basis', render: (e) => badge(e.status) }, { label: 'Records', num: true, render: (e) => e.count },
            ] }), h('button', { onclick: () => { view.select(null); } }, 'Back to overview'));
        });
    }

    async function showEdge(e) {
        await section(side, () => api.get(`${B}/edges/${e.id}`), (d) => {
            const edge = d.edge || d;
            return card(`${label(e.source)} → ${label(e.target)}`, kv([['Relationship', humanize(e.type)], ['Basis', badge(e.status)],
                ['What the basis means', (EDGE_STYLE[e.status] || EDGE_STYLE.CANDIDATE).label], ['Evidence records', edge.evidence_count ?? e.count],
                ['Contradicting evidence', (edge.contradicting_evidence || []).length]]),
            h('h3', 'Cited records'), table({ rows: edge.evidence_refs || [], pageSize: 8, caption: 'Edge evidence', columns: [
                { label: 'Evidence', render: (r) => h('code', r.evidence_id) }, { label: 'Record', render: (r) => h('code', shortHash(r.record_id, 16)) },
                { label: 'Row SHA-256', render: (r) => h('code', shortHash(r.row_sha256)) },
            ] }), h('button', { onclick: () => { view.select(null); overview(); } }, 'Back to overview'));
        });
    }

    const ro = new ResizeObserver(() => view.draw());
    ro.observe(stage);
    view.setData(nodes, edges);
    overview();
    return () => ro.disconnect();
}
