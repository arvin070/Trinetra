// M13.03 Main dashboard - live figures from GET /command-centre/overview (no sample data).
import { h, clear } from '../core/dom.mjs';
import { badge, card, section, stat, table } from '../core/ui.mjs';
import { humanize, num, utc } from '../core/format.mjs';

export async function render(ctx) {
    const head = h('div', { class: 'page-head' }, h('div', h('h1', 'Investigation dashboard'),
        h('p', 'Live figures for the cases assigned to you.')), h('span', { class: 'spacer' }),
    h('button', { onclick: () => load(true) }, 'Refresh'));
    const body = h('div', { class: 'stack' });
    ctx.root.append(head, body);
    let timer = null;

    async function load(fresh = false) {
        await section(body, () => ctx.api.get('/command-centre/overview', { fresh }), draw);
    }

    function draw(o) {
        const t = o.totals || {};
        const out = h('div', { class: 'stack' });
        out.append(h('div', { class: 'grid cols-4' },
            stat('Active cases', num(t.active_cases), `${num(t.cases)} assigned in total`),
            stat('Evidence items', num(t.evidence_items), `${num(t.records)} normalized records`),
            stat('Integrity failures', num(t.integrity_failed), `${num(t.integrity_not_verified)} not yet verified`,
                { class: t.integrity_failed ? 'card stat bad' : 'card stat' }),
            stat('Workflows in progress', num(t.workflows_running), 'running or waiting for approval'),
            stat('Awaiting human review', num(t.awaiting_review), 'approvals, reports, admissions, anomalies, entities'),
            stat('Pending legal requests', num(t.ldra_pending), 'draft, under review or approved')));
        out.append(card('Cases', table({
            caption: 'Assigned cases', rows: o.cases, pageSize: 10,
            onSelect: (r) => { ctx.selectCase(r.case_id); ctx.navigate('#/evidence'); },
            columns: [
                { label: 'Case', render: (r) => h('span', h('strong', r.case_number), h('br'), h('span', { class: 'faint' }, r.title)) },
                { label: 'Status', render: (r) => badge(r.status) },
                { label: 'Evidence', num: true, render: (r) => r.evidence && r.evidence.available !== false ? num(r.evidence.items) : '—' },
                { label: 'Integrity', render: (r) => integrity(r.evidence) },
                { label: 'Workflows', num: true, render: (r) => r.workflows && r.workflows.available !== false ? num(r.workflows.running) : '—' },
                { label: 'Review queue', render: (r) => reviewList(r.review) },
                { label: 'LDRA pending', num: true, render: (r) => r.ldra && r.ldra.available !== false ? num(r.ldra.pending) : '—' },
            ] })));
        out.append(h('div', { class: 'grid cols-2' },
            card('AI agents', table({ rows: o.agents, pageSize: 12, caption: 'Registered agents', columns: [
                { label: 'Agent', render: (a) => h('span', a.name, h('br'), h('code', a.agent_id)) },
                { label: 'State', render: (a) => badge(a.state) },
                { label: 'Depends on', render: (a) => a.depends_on.map(humanize).join(', ') || '—' },
            ] })),
            card('Recent activity', o.recent_activity.length ? h('ol', { class: 'stack', style: { listStyle: 'none', padding: 0, margin: 0 } },
                o.recent_activity.slice(0, 14).map((e) => h('li', { class: 'statement' },
                    h('div', h('strong', humanize(e.event_type)), ' ', Object.entries(e.summary).slice(0, 3).map(([k, v]) =>
                        h('span', { class: 'badge plain', style: { marginLeft: '4px' } }, `${humanize(k)}: ${v}`))),
                    h('div', { class: 'meta' }, `${utc(e.created_at)} · ${e.case_id} · ${e.source}`)))) :
                h('div', { class: 'state' }, 'No recorded activity yet.'))));
        out.append(h('p', { class: 'faint' }, `Data mode: ${o.data_mode}. Figures are read from the TRINETRA stores at request time.`));
        return out;
    }

    function integrity(ev) {
        if (!ev || ev.available === false) return '—';
        const i = ev.integrity || {};
        return h('span', { class: 'row' }, ...Object.entries(i).map(([k, v]) => badge(k, `${humanize(k)} ${v}`)));
    }
    function reviewList(rv) {
        const items = Object.entries(rv || {}).filter(([, v]) => typeof v === 'number' && v > 0);
        return items.length ? h('span', { class: 'row' }, items.map(([k, v]) => badge('PENDING', `${humanize(k)} ${v}`))) : h('span', { class: 'faint' }, 'none');
    }

    ctx.onEvent(() => { clearTimeout(timer); timer = setTimeout(() => load(true), 1500); });
    await load();
    return () => { clearTimeout(timer); clear(body); };
}
