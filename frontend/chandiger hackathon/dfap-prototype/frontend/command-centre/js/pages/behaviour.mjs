// M13.08 Behaviour analysis - observed activity patterns, baselines, significant deviations, with evidence
// references and the analysis's own limitations.
import { h } from '../core/dom.mjs';
import { badge, card, kv, section, table } from '../core/ui.mjs';
import { hours } from '../core/charts.mjs';
import { humanize, num, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, caseId } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/behaviour`;
    const top = h('div'); const body = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Behaviour analysis'),
        h('p', 'What the recorded activity shows: frequencies, timing and changes. Not an assessment of anyone\'s character or intent.'))), top, body);

    const run = await section(top, () => api.get(B), (r) => card(`Behaviour run ${r.version}`,
        kv([['Algorithm', r.behaviour_version], ['Subjects', num(r.summary.subjects)], ['Findings', num(r.summary.findings)],
            ['Baselines established', num(r.summary.baselines_established)], ['Insufficient data', num(r.summary.insufficient_data)],
            ['Interval', r.interval], ['Created', `${utc(r.created_at)} by ${r.created_by}`]]),
        h('p', { class: 'notice' }, r.interpretation)), { empty: 'No behaviour analysis yet: run the investigation workflow.' });
    if (!run) return;

    const detail = h('div');
    await section(body, () => Promise.all([api.get(`${B}/subjects`), api.get(`${B}/findings`)]), ([subjects, findings]) => h('div', { class: 'stack' },
        h('div', { class: 'split' }, card('Subjects', table({ rows: subjects.items, pageSize: 10, caption: 'Behaviour subjects', onSelect: (s) => showSubject(s), columns: [
            { label: 'Subject', render: (s) => h('span', h('strong', s.label), h('br'), h('span', { class: 'faint' }, humanize(s.entity_type))) },
            { label: 'Events', num: true, render: (s) => num(s.temporal_profile.events) },
            { label: 'Active days', num: true, render: (s) => num(s.temporal_profile.active_days) },
            { label: 'Night share (UTC)', num: true, render: (s) => `${Math.round((s.temporal_profile.night_share_utc || 0) * 100)}%` },
        ] })), detail),
        card('Findings: patterns and deviations', table({ rows: findings.items, pageSize: 10, caption: 'Behaviour findings', columns: [
            { label: 'Subject', key: 'entity_label' }, { label: 'Pattern', render: (f) => badge('INFERRED', humanize(f.kind)) },
            { label: 'Statement', render: (f) => h('span', f.statement, h('div', { class: 'faint' }, `Method: ${f.method}`)) },
            { label: 'Uncertainty', render: (f) => Object.entries(f.uncertainty || {}).map(([k, v]) => h('div', `${humanize(k)}: ${v}`)) },
            { label: 'Evidence', num: true, render: (f) => num((f.evidence_refs || []).length) },
            { label: 'Other explanations', render: (f) => h('ul', { style: { margin: 0, paddingLeft: '16px' } }, (f.alternative_explanations || []).map((a) => h('li', { class: 'faint' }, a))) },
        ] }), { empty: 'No significant patterns were found.' })));

    async function showSubject(s) {
        await section(detail, () => api.get(`${B}/subjects/${s.entity_id}`), (d) => {
            const subj = d.subject || d;
            const tp = subj.temporal_profile || s.temporal_profile;
            return card(s.label, hours(tp.hour_histogram_utc || [], { title: `Recorded events by UTC hour - ${s.label}` }),
                h('p', { class: 'faint' }, tp.note || ''),
                kv([['Events', num(tp.events)], ['Active days', num(tp.active_days)], ['First / last seen', `${utc(tp.first_seen)} / ${utc(tp.last_seen)}`],
                    ['Weekday counts (Mon-Sun)', (tp.weekday_histogram || []).join(' · ')], ['Undated records', num(subj.undated_records ?? s.undated_records)]]),
                d.baseline ? h('div', h('h3', 'Baseline comparison'), kv(Object.entries(d.baseline).slice(0, 10).map(([k, v]) => [humanize(k), typeof v === 'object' ? JSON.stringify(v) : String(v)]))) :
                    h('p', { class: 'faint' }, 'No baseline: too little history for this subject to compare against.'));
        });
    }
}
