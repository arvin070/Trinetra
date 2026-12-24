// M13.10 Timeline explorer - per-day overview, filters (event type, entity, domain, certainty, dates), a
// virtualized event list, uncertain and conflicting events, and evidence details per event.
import { h } from '../core/dom.mjs';
import { badge, card, kv, section, table, tabs, virtualList } from '../core/ui.mjs';
import { daily } from '../core/charts.mjs';
import { humanize, num, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, caseId } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/timeline`;
    const top = h('div'); const panel = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Timeline'),
        h('p', 'All times are UTC. Approximate times carry an uncertainty interval; conflicting reports are kept side by side.'))), top);
    const sum = await section(top, () => api.get(`${B}/summary`), (s) => card(`Timeline version ${s.version}`,
        h('div', { class: 'grid cols-4' }, ...[['Events', s.summary.events], ['Conflicts', s.summary.conflicts], ['Duplicates', s.summary.duplicates],
            ['Approximate', (s.summary.certainty || {}).APPROXIMATE || 0], ['Untimed rows', s.summary.untimed_rows], ['Alternative timelines', s.summary.alternative_timelines]]
            .map(([k, v]) => h('div', { class: 'stat' }, h('span', { class: 'value' }, num(v)), h('span', { class: 'label' }, k)))),
        h('p', { class: 'faint' }, `${utc(s.summary.first_utc)} → ${utc(s.summary.last_utc)}`),
        h('p', { class: 'notice' }, s.interpretation)), { empty: 'No timeline yet: run the investigation workflow.' });
    if (!sum) return;
    ctx.root.append(tabs([{ id: 'events', label: 'Events' }, { id: 'conflicts', label: 'Conflicts' }, { id: 'gaps', label: 'Gaps' },
        { id: 'relations', label: 'Sequences' }], (id) => draw(id)), panel);

    const f = { event_type: '', domain: '', certainty: '', entity_id: '', start: '', end: '' };
    async function events() {
        const detail = h('div');
        const listBox = h('div'); const chartBox = h('div');
        const sel = (k, opts) => { const el = h('select', { 'aria-label': humanize(k) }, opts.map((o) => h('option', { value: o, selected: f[k] === o }, o ? humanize(o) : `Any ${humanize(k).toLowerCase()}`)));
            el.addEventListener('change', () => { f[k] = el.value; load(); }); return el; };
        const date = (k) => { const el = h('input', { type: 'date', 'aria-label': humanize(k), value: f[k] });
            el.addEventListener('change', () => { f[k] = el.value; load(); }); return el; };
        const ent = h('input', { type: 'search', placeholder: 'Entity id (ENT-…)', value: f.entity_id, 'aria-label': 'Entity id' });
        ent.addEventListener('change', () => { f.entity_id = ent.value.trim(); load(); });
        panel.replaceChildren(card('Filters', h('div', { class: 'toolbar' }, sel('event_type', ['', 'CALL', 'SMS', 'IP_SESSION', 'TRANSACTION', 'SOCIAL', 'EMAIL']),
            sel('domain', ['', ...Object.keys(sum.summary.by_domain || {})]), sel('certainty', ['', 'EXACT', 'APPROXIMATE']), ent, date('start'), date('end'))),
        chartBox, h('div', { class: 'split' }, card('Events', listBox), detail));
        async function load() {
            await section(listBox, async () => {
                const query = { ...f, start: f.start ? `${f.start}T00:00:00Z` : '', end: f.end ? `${f.end}T23:59:59Z` : '', limit: 1000 };
                const first = await api.get(B, { query });
                const items = [...first.items];
                for (let off = items.length; off < Math.min(first.total, 5000); off += 1000) {
                    items.push(...(await api.get(B, { query: { ...query, offset: off } })).items);
                }
                return { ...first, items };
            }, (d) => {
                const perDay = {};
                for (const e of d.items) {
                    const day = (e.time.start_utc || '').slice(0, 10); if (!day) continue;
                    perDay[day] = perDay[day] || { day, counts: {}, approximate: 0, conflict: false };
                    perDay[day].counts[e.domain] = (perDay[day].counts[e.domain] || 0) + 1;
                    if (e.time.certainty !== 'EXACT') perDay[day].approximate += 1;
                    if ((e.time.flags || []).length || e.duplicate_kind) perDay[day].conflict = perDay[day].conflict || (e.time.flags || []).includes('CONFLICTING_TIMESTAMP');
                }
                chartBox.replaceChildren(card('Events per day', daily(Object.values(perDay).sort((a, b) => a.day.localeCompare(b.day)))));
                return h('div', h('p', { class: 'faint' }, `${num(d.total)} events match${d.items.length < d.total ? ` (showing first ${num(d.items.length)})` : ''}. ${d.note || ''}`),
                    virtualList({ items: d.items, rowHeight: 40, height: 480, label: 'Timeline events', onSelect: (e) => show(detail, e),
                        render: (e) => [h('code', { style: { minWidth: '150px' } }, utc(e.time.start_utc).slice(0, 19)), badge(e.time.certainty),
                            h('span', { style: { minWidth: '90px' } }, humanize(e.event_type)), h('span', { class: 'faint' }, e.domain),
                            h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } },
                                `${e.entities.actor_label || '—'} → ${(e.entities.counterpart_labels || []).join(', ') || '—'}`),
                            (e.time.flags || []).length ? badge('UNCERTAIN', (e.time.flags || []).map(humanize).join(', ')) : null] }));
            }, { empty: 'No events match these filters.' });
        }
        load();
    }

    function show(container, e) {
        container.replaceChildren(card(`${humanize(e.event_type)} at ${utc(e.time.start_utc)}`,
            kv([['Certainty', badge(e.time.certainty)], ['Uncertainty interval', `${utc(e.time.earliest_utc)} → ${utc(e.time.latest_utc)}`],
                ['Original time', `${e.time.original} (${e.time.original_field})`], ['Time zone', `${e.time.declared_source_timezone || 'not declared'} · ${humanize(e.time.normalization_status || '')}`],
                ['Note', e.time.normalization_note], ['Flags', (e.time.flags || []).map(humanize).join(', ') || 'none'],
                ['Actor', `${e.entities.actor_label || '—'} (${e.entities.actor || '—'})`], ['Counterparts', (e.entities.counterpart_labels || []).join(', ') || '—'],
                ['Duplicate of', e.duplicate_of_record || '—']]),
            h('h3', 'Evidence'), kv([['Source', e.evidence_ref.source_name], ['Evidence id', h('code', e.evidence_ref.evidence_id)],
                ['Record', h('code', e.evidence_ref.record_id)], ['Row in source', JSON.stringify(e.evidence_ref.pointer)],
                ['Row SHA-256', h('code', e.evidence_ref.row_sha256)]])));
    }

    async function sectionTable(name, title, columns) {
        await section(panel, () => api.get(`${B}/${name}`, { query: { limit: 1000 } }), (d) => card(title, d.interpretation ? h('p', { class: 'notice' }, d.interpretation) : null,
            table({ rows: d.items, pageSize: 12, caption: title, columns })), { empty: `No ${title.toLowerCase()}.` });
    }

    function draw(id) {
        if (id === 'events') return events();
        if (id === 'conflicts') return sectionTable('conflicts', 'Conflicting timestamps', [
            { label: 'Statement', key: 'statement' }, { label: 'Difference', num: true, render: (c) => `${Math.round(c.difference_seconds / 60)} min` },
            { label: 'Alternatives', render: (c) => (c.alternatives || []).map((a) => h('div', `${utc(a.start_utc)} (${a.source || ''})`)) },
            { label: 'Explained by', render: (c) => c.explained_by ? badge('INFERRED', 'clock offset') : badge('CONFLICT', 'unexplained') }]);
        if (id === 'gaps') return sectionTable('gaps', 'Evidence gaps', [
            { label: 'Kind', render: (g) => badge('UNCERTAIN', humanize(g.kind)) }, { label: 'Source', key: 'source_name' }, { label: 'Statement', key: 'statement' },
            { label: 'LDRA candidates', num: true, render: (g) => (g.ldra_candidates || []).length }]);
        return sectionTable('relations', 'Same-party sequences', [
            { label: 'Statement', key: 'statement' }, { label: 'Records', num: true, render: (r) => (r.evidence_refs || []).length }]);
    }
    draw('events');
}
