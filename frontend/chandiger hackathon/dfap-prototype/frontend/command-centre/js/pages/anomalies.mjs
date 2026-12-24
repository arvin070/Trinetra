// M13.09 Anomaly investigation - findings, scores relative to thresholds, feature explanations, reviewer
// feedback. No person is labelled "high risk": an anomaly is a statistical deviation for review.
import { h } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, section, table } from '../core/ui.mjs';
import { bars } from '../core/charts.mjs';
import { humanize, num, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/anomalies`;
    const canReview = me.permissions.includes('VERIFY_EVIDENCE') && !ctx.archived;
    const top = h('div'); const body = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Anomaly investigation'),
        h('p', 'Statistical deviations in recorded activity. An anomaly needs review; it is not evidence of wrongdoing and not a risk label.'))), top, body);

    const sum = await section(top, () => api.get(`${B}/summary`), (s) => card(`Anomaly run ${s.version}`, h('div', { class: 'grid cols-4' },
        ...[['Anomalies', s.summary.anomalies], ['New in this run', s.summary.new], ['No longer detected', s.summary.no_longer_detected], ['Subjects', s.summary.subjects]]
            .map(([k, v]) => h('div', { class: 'stat' }, h('span', { class: 'value' }, num(v)), h('span', { class: 'label' }, k)))),
    table({ rows: Object.entries(s.detectors).map(([name, d]) => ({ name, ...d })), pageSize: 10, caption: 'Detectors', columns: [
        { label: 'Detector', render: (d) => humanize(d.name) }, { label: 'Kind', render: (d) => humanize(d.kind) }, { label: 'Status', render: (d) => badge(d.status === 'RAN' ? 'COMPLETED' : 'SKIPPED', d.status) },
        { label: 'Units scored', num: true, render: (d) => num(d.units_scored) }, { label: 'Anomalies', num: true, render: (d) => num(d.anomalies) },
        { label: 'Note', render: (d) => h('span', { class: 'faint' }, d.note || (d.insufficient_groups ? `${d.insufficient_groups} groups had too little data` : '')) },
    ] })), { empty: 'No anomaly detection run yet: run the investigation workflow.' });
    if (!sum) return;

    const detail = h('div');
    await section(body, () => api.get(B, { query: { limit: 500 }, fresh: true }), (d) => h('div', { class: 'stack' },
        d.items.length ? card('Severity relative to detector threshold', bars(d.items.slice(0, 12).map((a) => ({ label: a.entity_label || a.entity_id || a.anomaly_id,
            value: a.severity_ratio, colour: a.level === 'HIGH' ? 'var(--c-bad)' : a.level === 'MEDIUM' ? 'var(--c-warn)' : 'var(--c-info)' })),
        { title: 'Anomaly severity ratio (score / threshold)', valueLabel: (v) => `${v.toFixed(2)}×` })) : null,
        h('div', { class: 'split' }, card('Anomalies', table({ rows: d.items, pageSize: 12, caption: 'Anomalies', onSelect: (a) => show(a.anomaly_id), columns: [
            { label: 'Subject', render: (a) => a.entity_label || h('code', a.entity_id || '—') }, { label: 'Detector', render: (a) => humanize(a.detector) },
            { label: 'Level', render: (a) => badge(a.level) }, { label: 'Severity', num: true, render: (a) => `${Number(a.severity_ratio).toFixed(2)}×` },
            { label: 'Status', render: (a) => badge(a.status) },
        ] })), detail)), { empty: 'No anomalies were detected in this run.' });

    async function show(id) {
        await section(detail, () => Promise.all([api.get(`${B}/${id}`), api.get(`${B}/${id}/reviews`, { fresh: true })]), ([a, reviews]) => card(humanize(a.detector),
            h('p', a.statement),
            kv([['Subject', a.entity_label || a.entity_id], ['Score', `${a.score} (${a.score_type}); threshold ${a.threshold}`],
                ['Severity ratio', `${a.severity_ratio}× - not a probability`], ['Direction', a.direction], ['Domain', a.domain],
                ['First detected in run', a.first_detected_version]]),
            h('h3', 'Feature explanation'), table({ rows: a.features || [], pageSize: 10, caption: 'Contributing features', columns: [
                { label: 'Feature', render: (f) => humanize(f.feature || f.name || '') }, { label: 'Value', render: (f) => String(f.value ?? '—') },
                { label: 'Reference', render: (f) => `${f.reference ?? '—'} ${f.reference_kind ? `(${f.reference_kind})` : ''}` },
                { label: 'Contribution', render: (f) => String(f.contribution ?? f.z ?? f.deviation ?? '—') },
            ] }),
            h('h3', 'Other explanations to rule out'), h('ul', (a.alternative_explanations || []).map((x) => h('li', x))),
            h('p', { class: 'notice' }, a.interpretation),
            h('h3', `Evidence (${(a.evidence_refs || []).length} records)`),
            h('h3', 'Reviews'), table({ rows: Array.isArray(reviews) ? reviews : (reviews.items || []), pageSize: 5, caption: 'Reviews', columns: [
                { label: 'Decision', render: (r) => badge(r.decision) }, { label: 'Reason', key: 'reason' }, { label: 'Reviewer', key: 'reviewer' }, { label: 'When', render: (r) => utc(r.created_at) },
            ], empty: 'Not reviewed yet.' }),
            canReview ? h('button', { class: 'primary', onclick: () => review(a) }, 'Record review') : null));
    }

    async function review(a) {
        const v = await formDialog({ title: 'Review anomaly', submit: 'Save review', fields: [
            { name: 'decision', label: 'Decision', type: 'select', options: ['ACCEPTED', 'REJECTED_FALSE_POSITIVE', 'NEEDS_MORE_REVIEW'], required: true },
            { name: 'reason', label: 'Reason', type: 'textarea', required: true, min: 5 }] });
        if (v && await act(() => api.post(`${B}/${a.anomaly_id}/reviews`, v), 'Review recorded')) show(a.anomaly_id);
    }
}
