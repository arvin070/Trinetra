// M13.06 Entity explorer - canonical profiles, supporting evidence, candidate and conflicting matches,
// authorized merge and split review (the entity resolution API enforces who may decide).
import { h } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, section, table, tabs } from '../core/ui.mjs';
import { humanize, num, shortHash, utc } from '../core/format.mjs';

// People carry canonical_name; identifier entities carry canonical_value.
const label = (e) => e.canonical_name || e.canonical_value || e.entity_id;
function variants(e) {
    if (e.name_variants && typeof e.name_variants === 'object') {
        return Object.entries(e.name_variants).map(([n, c]) => `${n} (${c})`).join(', ') || '—';
    }
    const v = (e.alternative_attributes || {}).values;
    return Array.isArray(v) && v.length ? v.join(', ') : '—';
}

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}`;
    const canReview = me.permissions.includes('VERIFY_EVIDENCE') && !ctx.archived;
    const panel = h('div');
    let view = 'entities';
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Entity explorer'),
        h('p', 'Resolved entities with the records behind them. Merges and splits are human decisions recorded with a reason.'))),
    tabs([{ id: 'entities', label: 'Entities' }, { id: 'candidates', label: 'Candidate matches' },
        { id: 'conflicts', label: 'Conflicts' }, { id: 'reviews', label: 'Review tasks' }], (id) => { view = id; draw(); }), panel);

    function draw() { return { entities, candidates, conflicts, reviews }[view](); }

    async function entities() {
        const detail = h('div');
        const filter = h('select', { 'aria-label': 'Entity type' }, ['', 'PERSON', 'PHONE', 'FINANCIAL_ACCOUNT', 'IP_ADDRESS', 'DEVICE', 'EMAIL']
            .map((t) => h('option', { value: t }, t ? humanize(t) : 'All types')));
        const search = h('input', { type: 'search', placeholder: 'Filter by value', 'aria-label': 'Filter entities' });
        const listBox = h('div');
        const all = await section(panel, () => api.get(`${B}/entities`, { query: { fields: 'summary' } }), () => h('div', { class: 'split' },
            card('Entities', h('div', { class: 'toolbar' }, filter, search), listBox), detail), { empty: 'No entities yet: run the investigation workflow.' });
        if (!all) return;
        const rows = Array.isArray(all) ? all : all.items || [];
        const drawList = () => {
            const q = search.value.trim().toLowerCase();
            const shown = rows.filter((e) => (!filter.value || e.entity_type === filter.value) && (!q || String(label(e)).toLowerCase().includes(q)));
            listBox.replaceChildren(table({ rows: shown, pageSize: 15, caption: 'Entities', onSelect: (e) => profile(detail, e.entity_id), columns: [
                { label: 'Entity', render: (e) => h('span', h('strong', label(e)), h('br'), h('code', e.entity_id)) },
                { label: 'Type', render: (e) => humanize(e.entity_type) },
                { label: 'Sources', num: true, render: (e) => num((e.evidence_ids || []).length) },
                { label: 'Seen', render: (e) => `${utc(e.first_seen).slice(0, 10)} → ${utc(e.last_seen).slice(0, 10)}` },
            ] }));
        };
        filter.addEventListener('change', drawList); search.addEventListener('input', drawList);
        drawList();
    }

    async function profile(container, entityId) {
        await section(container, () => Promise.all([api.get(`${B}/entities/${entityId}`), api.get(`${B}/entities/${entityId}/evidence`, { query: { limit: 50 } }),
            api.get(`${B}/entities/${entityId}/history`)]), ([e, ev, hist]) => card(label(e),
            kv([['Entity id', h('code', e.entity_id)], ['Type', humanize(e.entity_type)], ['Version', e.entity_version],
                ['Resolution', h('span', badge(e.confidence && e.confidence.method ? 'INFERRED' : 'PENDING', humanize((e.confidence || {}).method || 'unknown')))],
                ['Name variants / values', variants(e)],
                ['Identifiers', Object.entries((e.canonical_attributes || {}).identifiers || {}).map(([k, v]) => `${k}: ${v}`).join(', ') || '—'],
                ['Mentions', Array.isArray(e.mentions) ? e.mentions.length : (e.mentions ?? (e.mention_ids || []).length)],
                ['Match confidence', (e.confidence || {}).min_link_probability !== undefined ?
                    `${e.confidence.min_link_probability} (${humanize(e.confidence.basis || '')})` : humanize((e.confidence || {}).method || '—')],
                ['Domains', (e.domains || []).join(', ')], ['First / last seen', `${utc(e.first_seen)} / ${utc(e.last_seen)}`],
                ['Linked parties', (e.linked_party_entities || []).length]]),
            h('h3', `Supporting evidence (${ev.total})`),
            table({ rows: ev.evidence_refs, pageSize: 10, caption: 'Supporting records', columns: [
                { label: 'Record', render: (r) => h('code', shortHash(r.record_id, 16)) }, { label: 'Field', render: (r) => `${r.field} (${humanize(r.role)})` },
                { label: 'Observed', render: (r) => utc(r.observed_at) }, { label: 'Row SHA-256', render: (r) => h('code', shortHash(r.row_sha256)) },
            ] }),
            h('p', { class: 'faint' }, ev.note || ''),
            h('h3', 'History'), table({ rows: Array.isArray(hist) ? hist : (hist.items || hist.history || []), pageSize: 6, caption: 'Entity history', columns: [
                { label: 'Run', render: (x) => x.run_version ?? x.version ?? '—' }, { label: 'Change', render: (x) => humanize(x.change || x.action || '') },
            ] }),
            canReview ? h('div', { class: 'row' }, h('button', { onclick: () => split(e) }, 'Propose split')) : null));
    }

    async function candidates() {
        await section(panel, () => api.get(`${B}/entity-resolution/candidates`), (d) => card(`Candidate matches (run ${d.run_version})`,
            h('p', { class: 'notice' }, 'A candidate is a possible match that the resolver did not merge automatically. Probabilities are model outputs, not certainty.'),
            table({ rows: d.items, pageSize: 12, caption: 'Candidate matches', columns: [
                { label: 'Pair', render: (c) => (c.entity_ids || c.pair || []).map((x) => h('div', h('code', x))) },
                { label: 'Outcome', render: (c) => badge(c.outcome === 'AMBIGUOUS_MATCH' ? 'UNCERTAIN' : 'INFERRED', humanize(c.outcome)) },
                { label: 'Probability', num: true, render: (c) => (c.probability ?? 0).toFixed(3) },
                { label: 'Why', render: (c) => h('span', { class: 'faint' }, (c.explanation || '').slice(0, 200)) },
                { label: '', render: (c) => canReview ? h('button', { onclick: () => merge(c.entity_ids || c.pair) }, 'Merge…') : '' },
            ] })), { empty: 'No candidate matches.' });
    }

    async function conflicts() {
        await section(panel, () => api.get(`${B}/entity-resolution/conflicts`), (d) => card('Conflicting attributes', table({ rows: d.items, pageSize: 15, caption: 'Conflicts', columns: [
            { label: 'Kind', render: (c) => badge('CONFLICT', humanize(c.kind)) }, { label: 'Entities', render: (c) => c.entity_ids.map((x) => h('div', h('code', x))) },
            { label: 'Detail', key: 'detail' },
        ] })), { empty: 'No conflicts.' });
    }

    async function reviews() {
        await section(panel, () => api.get(`${B}/entity-resolution/review-tasks`, { fresh: true }), (d) => card('Review tasks', table({ rows: d.items, pageSize: 15, caption: 'Review tasks', columns: [
            { label: 'Task', render: (t) => h('code', t.review_id) }, { label: 'Kind', render: (t) => humanize(t.kind) },
            { label: 'Status', render: (t) => badge(t.status) }, { label: 'Entities', render: (t) => t.entity_ids.map((x) => h('div', h('code', x))) },
            { label: '', render: (t) => canReview && t.status !== 'RESOLVED' ? h('span', { class: 'row' },
                h('button', { onclick: () => merge(t.entity_ids, t.review_id) }, 'Merge…'),
                h('button', { onclick: () => decide(t, 'REJECT') }, 'Keep separate…')) : '' },
        ] })), { empty: 'No review tasks.' });
    }

    async function merge(entityIds, reviewId) {
        const v = await formDialog({ title: 'Merge entities', submit: 'Merge', description: `Merging ${entityIds.join(' + ')}. The merge applies on the next resolution run and can be undone.`,
            fields: [{ name: 'reason', label: 'Reason (evidence you relied on)', type: 'textarea', required: true, min: 10 }] });
        if (v && await act(() => api.post(`${B}/entities/merge`, { entity_ids: entityIds, reason: v.reason, review_id: reviewId }), 'Merge recorded')) draw();
    }
    async function decide(task, action) {
        const v = await formDialog({ title: 'Keep entities separate', submit: 'Record decision',
            fields: [{ name: 'reason', label: 'Reason', type: 'textarea', required: true, min: 10 }] });
        if (v && await act(() => api.post(`${B}/entity-resolution/review`, { action, entity_ids: task.entity_ids, reason: v.reason, review_id: task.review_id }), 'Decision recorded')) draw();
    }
    async function split(e) {
        const v = await formDialog({ title: `Split ${label(e)}`, submit: 'Split', description: 'List the mention ids to move into a new entity (one per line).',
            fields: [{ name: 'mentions', label: 'Mention ids', type: 'textarea', required: true }, { name: 'reason', label: 'Reason', type: 'textarea', required: true, min: 10 }] });
        if (v && await act(() => api.post(`${B}/entities/split`, { entity_id: e.entity_id, mention_ids: v.mentions.split(/\s+/).filter(Boolean), reason: v.reason }), 'Split recorded')) draw();
    }

    draw();
}
