// M13.13 Forensic reporting centre - generate and preview drafts, supporting evidence references,
// investigator review, authorized approval and finalization, downloads and version history.
import { h } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, section, table, tabs, toast } from '../core/ui.mjs';
import { humanize, shortHash, utc } from '../core/format.mjs';
import { friendly } from '../core/api.mjs';

/** Authenticated download: fetch with the bearer header, then save via a short-lived blob URL. */
export async function download(api, path, query) {
    try {
        const res = await api.download(path, query);
        const blob = await res.blob();
        const name = ((res.headers.get('content-disposition') || '').match(/filename="([^"]+)"/) || [])[1] || 'trinetra-export';
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = name.replace(/[^A-Za-z0-9._-]/g, '_');
        document.body.append(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 30000);
        toast(`Downloaded ${a.download}`, 'ok');
    } catch (err) { toast(friendly(err), 'bad'); }
}

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/reports`;
    const canWrite = me.permissions.includes('VERIFY_EVIDENCE') && !ctx.archived;
    const canApprove = me.designated_approver && me.permissions.includes('AUTHORIZE_REQUEST') && !ctx.archived;
    // finalization re-verifies every cited evidence item, so it also needs evidence-read permission (supervisors)
    const canFinalize = canApprove && me.permissions.includes('VERIFY_EVIDENCE');
    const list = h('div'); const detail = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Forensic reports'),
        h('p', 'Every statement cites validated evidence. A citation shows a record exists unchanged; it does not prove the statement true.')),
    h('span', { class: 'spacer' }), canWrite ? h('button', { class: 'primary', onclick: generate }, 'Generate draft report') : null),
    h('div', { class: 'split' }, card('Reports', list), detail));

    async function generate() {
        const v = await formDialog({ title: 'Generate a draft report', submit: 'Generate', fields: [
            { name: 'template_id', label: 'Template', type: 'select', options: [{ value: 'TECHNICAL-DETAILED', label: 'Detailed technical report' },
                { value: 'EXECUTIVE-SUMMARY', label: 'Executive report' }] },
            { name: 'objective', label: 'Objective for this report', type: 'textarea' }] });
        if (!v) return;
        const r = await act(() => api.post(B, { template_id: v.template_id, objectives: v.objective ? [v.objective] : undefined }), 'Draft generated');
        if (r) { await load(); show(r.report_id); }
    }

    async function load() {
        await section(list, () => api.get(B, { fresh: true }), (rows) => table({ rows, pageSize: 10, caption: 'Reports', onSelect: (r) => show(r.report_id), columns: [
            { label: 'Report', render: (r) => h('span', h('strong', r.report_number), h('br'), h('span', { class: 'faint' }, r.template.title)) },
            { label: 'Status', render: (r) => badge(r.status) }, { label: 'v', num: true, key: 'current_version' },
            { label: 'Facts verified', render: (r) => `${r.validation.facts_with_verified_citations}/${r.validation.facts}` },
        ] }), { empty: 'No reports yet.' });
    }

    async function show(id) {
        let view = 'preview';
        const body = h('div');
        await section(detail, () => Promise.all([api.get(`${B}/${id}`, { fresh: true }), api.get(`${B}/${id}/versions`, { fresh: true }),
            api.get(`${B}/${id}/history`, { fresh: true })]), ([rep, versions, hist]) => {
            const c = rep.content; const v = c.validation;
            const draw = () => {
                if (view === 'preview') body.replaceChildren(...c.sections.filter((sct) => c.template.sections.includes(sct.section_id)).map((sct) =>
                    h('section', { class: 'stack' }, h('h3', sct.title), ...sct.statements.slice(0, 40).map((st) => h('div', { class: 'statement' },
                        h('span', { class: `class-${st.classification}` }, `${st.classification} `), st.text,
                        h('div', { class: 'meta' }, `${st.statement_id}${st.citations.length ? ` · cites ${st.citations.slice(0, 6).join(', ')}${st.citations.length > 6 ? ` +${st.citations.length - 6}` : ''}` : ''}${(st.flags || []).length ? ` · ${st.flags.join(', ')}` : ''}`))),
                    sct.statements.length > 40 ? h('p', { class: 'faint' }, `${sct.statements.length - 40} more statements in the exports.`) : null)));
                else if (view === 'citations') body.replaceChildren(table({ rows: Object.values(c.citations), pageSize: 15, caption: 'Citations', columns: [
                    { label: 'Citation', key: 'citation_id' }, { label: 'Source', key: 'source_name' }, { label: 'Row', num: true, render: (x) => x.record_index ?? '—' },
                    { label: 'Record', render: (x) => h('code', shortHash(x.record_id, 16)) },
                    { label: 'Hash / token', render: (x) => h('code', shortHash(x.row_sha256 || x.citation_token)) }, { label: 'Status', render: (x) => badge(x.status) }] }));
                else if (view === 'excluded') body.replaceChildren(table({ rows: c.excluded_statements, pageSize: 10, caption: 'Excluded statements', empty: 'No statement was excluded.', columns: [
                    { label: 'Statement', key: 'text' }, { label: 'Why excluded', render: (e) => e.flags.map((f) => badge('FAILED', humanize(f))) }] }));
                else body.replaceChildren(table({ rows: versions, pageSize: 10, caption: 'Versions', columns: [
                    { label: 'v', num: true, key: 'version' }, { label: 'Reason', render: (x) => humanize(x.reason) }, { label: 'By', key: 'created_by' },
                    { label: 'When', render: (x) => utc(x.created_at) }, { label: 'SHA-256', render: (x) => h('code', shortHash(x.content_sha256)) }] }),
                h('h3', 'Review history'), h('p', { class: 'faint' }, `Hash chain ${hist.integrity.valid ? 'verified' : 'BROKEN'}`),
                table({ rows: hist.entries, pageSize: 10, caption: 'Review history', columns: [
                    { label: 'When', render: (e) => utc(e.at) }, { label: 'Who', key: 'actor' }, { label: 'Action', render: (e) => humanize(e.action) },
                    { label: 'Status', render: (e) => `${e.from_status || '—'} → ${e.to_status}` }] }));
            };
            draw();
            const st = rep.status;
            return card(rep.report_number,
                kv([['Status', badge(st)], ['Version', rep.current_version], ['Redaction shown', badge(rep.redaction.policy === 'NONE' ? 'INFO' : 'PENDING', rep.redaction.policy)],
                    ['Facts', `${v.facts} (${v.facts_with_verified_citations} with verified citations)`], ['Hypotheses / conflicts', `${v.hypotheses} / ${v.conflicts}`],
                    ['Excluded statements', v.excluded], ['Citations verified', `${v.citations_verified} of ${v.citations}`], ['Factual accuracy', humanize(v.factual_accuracy)],
                    ['Approval', rep.approval ? `${rep.approval.approved_by} · ${utc(rep.approval.approved_at)}` : 'not approved']]),
                h('div', { class: 'row' },
                    canWrite && ['DRAFT', 'REVISION_REQUESTED'].includes(st) ? h('button', { onclick: () => review(rep) }, 'Investigator review…') : null,
                    canWrite && st === 'DRAFT' ? h('button', { onclick: () => submit(rep) }, 'Submit for approval') : null,
                    canApprove && st === 'UNDER_REVIEW' ? h('button', { class: 'primary', onclick: () => decide(rep, 'APPROVE') }, 'Approve') : null,
                    canApprove && ['UNDER_REVIEW', 'APPROVED'].includes(st) ? h('button', { onclick: () => decide(rep, 'REQUEST_REVISION') }, 'Request revision') : null,
                    canFinalize && st === 'APPROVED' ? h('button', { class: 'primary', onclick: () => finalize(rep) }, 'Finalize') : null,
                    !canFinalize && canApprove && st === 'APPROVED' ? h('span', { class: 'faint' }, 'A supervisor finalizes (it re-verifies the evidence).') : null),
                h('div', { class: 'row' }, ...['pdf', 'docx', 'json'].map((fmt) => h('button', { onclick: () => exportAs(rep, fmt) }, `Download ${fmt.toUpperCase()}`))),
                tabs([{ id: 'preview', label: 'Preview' }, { id: 'citations', label: 'Evidence references' }, { id: 'excluded', label: 'Excluded' },
                    { id: 'versions', label: 'Versions & history' }], (t) => { view = t; draw(); }), body);
        });
    }

    async function exportAs(rep, format) {
        const v = await formDialog({ title: `Download ${format.toUpperCase()}`, submit: 'Download', fields: [
            { name: 'redaction', label: 'Redaction', type: 'select', options: me.report_redaction, value: me.report_redaction[0] }] });
        if (v) download(api, `${B}/${rep.report_id}/export`, { format, redaction: v.redaction });
    }
    async function review(rep) {
        const v = await formDialog({ title: 'Investigator review', submit: 'Save as new version',
            description: 'Observations are labelled as yours and not verified by TRINETRA.', fields: [
                { name: 'observation', label: 'Observation (optional)', type: 'textarea' }, { name: 'note', label: 'Review note', type: 'textarea' }] });
        if (v && await act(() => api.post(`${B}/${rep.report_id}/investigator-review`, { expected_version: rep.current_version,
            observations: v.observation ? [v.observation] : [], note: v.note }), 'Review saved')) { load(); show(rep.report_id); }
    }
    async function submit(rep) {
        if (await act(() => api.post(`${B}/${rep.report_id}/submit`, { expected_version: rep.current_version }), 'Submitted for approval')) { load(); show(rep.report_id); }
    }
    async function decide(rep, decision) {
        const v = await formDialog({ title: decision === 'APPROVE' ? 'Approve report' : 'Request revision', submit: humanize(decision),
            description: decision === 'APPROVE' ? 'Your approval is bound to this exact version (content SHA-256).' : undefined,
            fields: [{ name: 'comment', label: 'Comment', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`${B}/${rep.report_id}/review`, { expected_version: rep.current_version, decision, comment: v.comment }), 'Decision recorded')) { load(); show(rep.report_id); }
    }
    async function finalize(rep) {
        const v = await formDialog({ title: 'Finalize report', submit: 'Finalize', description: 'Every cited evidence item is re-verified first. A finalized report cannot change.',
            fields: [{ name: 'comment', label: 'Comment', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`${B}/${rep.report_id}/finalize`, { expected_version: rep.current_version, comment: v.comment }), 'Report finalized')) { load(); show(rep.report_id); }
    }

    await load();
}
