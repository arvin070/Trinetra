// M13.12 LDRA management - evidence gaps, draft requests, authorized review and approval, document
// export and lifecycle history. TRINETRA never sends a request; issue is recorded after it happens outside.
import { h } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, section, table, tabs } from '../core/ui.mjs';
import { humanize, utc } from '../core/format.mjs';
import { download } from './reports.mjs';

const AUTHORITY = ['COURT_ORDER', 'WARRANT', 'SUBPOENA', 'STATUTORY_DIRECTIVE', 'EMERGENCY_PROVISION'];

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/ldra`;
    const canDraft = me.permissions.includes('CREATE_REQUEST') && !ctx.archived;
    const canReview = me.designated_approver && !ctx.archived;
    const panel = h('div');
    const tabBar = tabs([{ id: 'requests', label: 'Requests' }, { id: 'gaps', label: 'Evidence gaps' },
        { id: 'recommendations', label: 'Recommendations' }], (id) => draw(id));
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Legal data requests'),
        h('p', 'Requests are prepared and reviewed here. TRINETRA never sends a request and supplies no legal wording of its own.')),
    h('span', { class: 'spacer' }), canDraft ? h('button', { onclick: analyse }, 'Analyse evidence gaps') : null),
    h('p', { class: 'notice warn' }, 'Approval here is an internal record; issue happens outside TRINETRA by an authorized person.'),
    tabBar, panel);

    async function analyse() { if (await act(() => api.post(`${B}/gap-analysis`, {}), 'Gap analysis updated')) tabBar.select('gaps'); }

    function draw(id) { return id === 'requests' ? requests() : id === 'gaps' ? gaps() : recommendations(); }

    async function gaps() {
        await section(panel, () => api.get(`${B}/gaps`), (d) => card(`Evidence gaps (analysis ${d.version})`, h('p', { class: 'notice' }, d.interpretation),
            table({ rows: d.items, pageSize: 12, caption: 'Evidence gaps', columns: [
                { label: 'Kind', render: (g) => badge('UNCERTAIN', humanize(g.kind)) }, { label: 'Statement', key: 'statement' },
                { label: 'Status', render: (g) => badge(g.status || 'OPEN') }, { label: 'Recommendations', render: (g) => (g.recommendations || []).length },
            ] })), { empty: 'No gap analysis yet. Use "Analyse evidence gaps".' });
    }

    async function recommendations() {
        await section(panel, () => api.get(`${B}/recommendations`), (d) => card('Request recommendations', table({ rows: d.items, pageSize: 12, caption: 'Recommendations', columns: [
            { label: 'Objective', render: (r) => r.objective_text || humanize(r.objective) }, { label: 'Dataset', key: 'dataset_type' },
            { label: 'Status', render: (r) => badge(r.status) }, { label: 'Justification', render: (r) => h('span', { class: 'faint' }, (r.justification || '').slice(0, 200)) },
            { label: '', render: (r) => canDraft && r.status !== 'REDUNDANT' && r.status !== 'UNSUPPORTED' ?
                h('button', { onclick: () => draft(r) }, 'Draft request') : '' },
        ] })), { empty: 'No recommendations.' });
    }

    async function draft(r) {
        if (await act(() => api.post(`${B}/requests`, { recommendation_ids: [r.recommendation_id] }), 'Draft created')) tabBar.select('requests');
    }

    async function requests() {
        const detail = h('div');
        await section(panel, () => api.get(`${B}/requests`, { fresh: true }), (rows) => h('div', { class: 'split' },
            card('Requests', table({ rows, pageSize: 12, caption: 'Legal data requests', onSelect: (r) => show(detail, r.request_id), columns: [
                { label: 'Request', render: (r) => h('span', h('strong', r.request_number), h('br'), h('span', { class: 'faint' }, r.dataset_type)) },
                { label: 'Status', render: (r) => badge(r.status) }, { label: 'Version', num: true, key: 'current_version' },
                { label: 'Updated', render: (r) => utc(r.updated_at) },
            ] })), detail), { empty: 'No requests yet. Draft one from a recommendation.' });
    }

    async function show(container, id) {
        await section(container, () => Promise.all([api.get(`${B}/requests/${id}`, { fresh: true }), api.get(`${B}/requests/${id}/history`, { fresh: true })]), ([r, hist]) => {
            const req = r.request || r;
            const content = r.content || {};
            return card(req.request_number, kv([['Status', badge(req.status)], ['Version', req.current_version], ['Dataset', content.dataset_type],
                ['Objective', content.objective || 'manual'], ['Purpose', content.purpose], ['Template', content.template ? `${content.template.template_id} v${content.template.version}` : (content.template_id || '—')],]),
            h('h3', 'Scope'), table({ rows: content.targets || [], pageSize: 5, caption: 'Targets', columns: [
                { label: 'Target', render: (t) => `${t.target_type} ${t.target_value}` }, { label: 'Period (UTC)', render: (t) => `${utc(t.start_time)} → ${utc(t.end_time)}` },
                { label: 'Categories', render: (t) => (t.requested_categories || []).join(', ') }] }),
            h('div', { class: 'row' },
                canDraft && req.status === 'DRAFT' ? h('button', { onclick: () => submit(req) }, 'Submit for review') : null,
                canReview && req.status === 'UNDER_REVIEW' ? h('button', { class: 'primary', onclick: () => review(req) }, 'Review…') : null,
                h('button', { onclick: () => download(api, `${B}/requests/${id}/export`, { format: 'pdf' }) }, 'Export PDF'),
                h('button', { onclick: () => download(api, `${B}/requests/${id}/export`, { format: 'docx' }) }, 'Export DOCX'),
                h('button', { onclick: () => download(api, `${B}/requests/${id}/export`, { format: 'json' }) }, 'Export JSON')),
            h('h3', 'Lifecycle history'), h('p', { class: 'faint' }, `Hash chain ${(hist.chain || hist.integrity || {}).valid ? 'verified' : 'NOT verified'} · ${(hist.entries || []).length} entries`),
            table({ rows: hist.entries || hist.history || [], pageSize: 10, caption: 'Request history', columns: [
                { label: 'When', render: (e) => utc(e.at) }, { label: 'Who', key: 'actor' }, { label: 'Action', render: (e) => humanize(e.action) },
                { label: 'Status', render: (e) => `${e.from_status || '—'} → ${e.to_status}` }, { label: 'v', num: true, key: 'request_version' }] }));
        });
    }

    async function submit(req) {
        if (await act(() => api.post(`${B}/requests/${req.request_id}/submit`, { note: 'Submitted from the Command Centre' }), 'Submitted')) draw('requests');
    }
    async function review(req) {
        const v = await formDialog({ title: `Review ${req.request_number}`, submit: 'Record decision',
            description: 'Approval needs the authority details; separation of duties applies (the author cannot approve).', fields: [
                { name: 'decision', label: 'Decision', type: 'select', options: ['APPROVE', 'REQUEST_REVISION', 'REJECT'], required: true },
                { name: 'comment', label: 'Comment', type: 'textarea', required: true, min: 3 },
                { name: 'authority_type', label: 'Authority type (approval only)', type: 'select', options: AUTHORITY },
                { name: 'authority_reference', label: 'Authority reference (approval only)' },
                { name: 'issuing_authority', label: 'Issuing authority (approval only)' }] });
        if (!v) return;
        const body = { decision: v.decision, comment: v.comment, expected_version: req.current_version };
        if (v.decision === 'APPROVE') body.authorization = { authority_type: v.authority_type, authority_reference: v.authority_reference, issuing_authority: v.issuing_authority };
        if (await act(() => api.post(`${B}/requests/${req.request_id}/review`, body), 'Decision recorded')) draw('requests');
    }

    draw('requests');
}
