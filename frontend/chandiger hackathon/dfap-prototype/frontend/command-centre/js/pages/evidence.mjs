// M13.05 Evidence management - admission (upload, approval, ingestion), progress, validation errors,
// metadata and hash verification, chain of custody.
import { h, clear } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, progress, section, table, tabs, toast } from '../core/ui.mjs';
import { bytes, humanize, shortHash, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, me, caseId } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}`;
    const canIngest = me.permissions.includes('INGEST_DATASET');
    const canApprove = me.designated_approver && me.permissions.includes('AUTHORIZE_REQUEST');
    const canRead = me.permissions.includes('VERIFY_EVIDENCE');
    const panel = h('div');
    const jobs = h('div', { class: 'stack', 'aria-live': 'polite' });   // ingestion progress survives list redraws
    const views = [{ id: 'items', label: 'Evidence' }, { id: 'admission', label: 'Admission requests' },
        { id: 'custody', label: 'Chain of custody' }, { id: 'quarantine', label: 'Validation errors' }];
    let current = canRead ? 'items' : 'admission';
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Evidence'),
        h('p', 'Evidence enters only with a designated approver\'s admission decision bound to its exact bytes.')),
    h('span', { class: 'spacer' }),
    canIngest && !ctx.archived ? h('button', { class: 'primary', onclick: upload }, 'Upload evidence') : null,
    canRead && !ctx.archived ? h('button', { onclick: verifyAll }, 'Verify integrity now') : null),
    jobs, tabs(views, (id) => { current = id; draw(); }, current), panel);

    async function upload() {
        const v = await formDialog({ title: 'Request evidence admission', submit: 'Upload for approval',
            description: 'The file is hashed and held until a designated approver admits it. Only synthetic, anonymised or lawfully authorised data may be uploaded.',
            fields: [
                { name: 'file', label: 'File (CSV, JSON, XLSX, TXT...)', type: 'file', required: true },
                { name: 'evidence_basis', label: 'Evidence basis', type: 'select', options: ['SYNTHETIC', 'ANONYMISED', 'AUTHORISED'], required: true },
                { name: 'authority_reference', label: 'Authority reference (warrant, consent or dataset id)', required: true, min: 3 },
                { name: 'declared_domain', label: 'Declared domain (optional)', type: 'select',
                    options: [{ value: '', label: 'Detect automatically' }, ...['CDR', 'IPDR', 'FINANCIAL', 'SOCIAL', 'EMAIL', 'DEVICE_LOG', 'NETWORK_LOG', 'CASE_EVIDENCE'].map((d) => ({ value: d, label: d }))] },
                { name: 'source_timezone', label: 'Source time zone for times without an offset (optional, e.g. Asia/Kolkata)', placeholder: 'IANA zone' },
            ] });
        if (!v || !v.file) return;
        const out = await act(() => api.upload(`${B}/admissions`, v.file, { source_name: v.file.name, evidence_basis: v.evidence_basis,
            authority_reference: v.authority_reference, declared_domain: v.declared_domain, source_timezone: v.source_timezone }), 'Uploaded; waiting for an approver');
        if (out) { current = 'admission'; draw(); }
    }

    async function verifyAll() {
        const out = await act(() => api.post(`${B}/verification/integrity`, {}));
        if (out) { toast(`Integrity: ${out.verified} verified, ${out.failed} failed`, out.failed ? 'bad' : 'ok'); draw(); }
    }

    function draw() {
        if (current === 'items') return items();
        if (current === 'admission') return admissions();
        if (current === 'custody') return custody();
        return quarantine();
    }

    async function items() {
        const detail = h('div');
        await section(panel, async () => {
            const [ev, integ] = await Promise.all([api.get(`${B}/evidence`), api.get(`${B}/verification/integrity`)]);
            const byId = Object.fromEntries(integ.evidence.map((e) => [e.evidence_id, e]));
            return ev.map((e) => ({ ...e, integrity: (byId[e.evidence_id] || {}).integrity, last_check: (byId[e.evidence_id] || {}).last_check }));
        }, (rows) => h('div', { class: 'split' }, card('Evidence items', table({ rows, pageSize: 15, caption: 'Evidence', onSelect: (e) => showItem(detail, e),
            columns: [
                { label: 'Source', render: (e) => h('span', h('strong', e.source_name), h('br'), h('code', e.evidence_id)) },
                { label: 'Domain', key: 'detected_domain' }, { label: 'Size', num: true, render: (e) => bytes(e.size_bytes) },
                { label: 'Status', render: (e) => badge(e.status) }, { label: 'Integrity', render: (e) => badge(e.integrity || 'NOT_YET_VERIFIED') },
            ] })), detail), { empty: 'No evidence has been ingested in this case yet.' });
    }

    async function showItem(container, e) {
        await section(container, () => Promise.all([api.get(`${B}/verification/lineage/evidence/${e.evidence_id}`),
            api.get(`${B}/records`, { query: { evidence_id: e.evidence_id, limit: 5 } })]), ([lin, rec]) => card(e.source_name,
            kv([['Evidence id', h('code', e.evidence_id)], ['SHA-256', h('code', e.source_sha256)], ['Size', bytes(e.size_bytes)],
                ['Format / domain', `${e.detected_format} / ${e.detected_domain}`], ['Received', `${utc(e.received_at)} by ${e.received_by}`],
                ['Status', badge(e.status)], ['Integrity', badge(e.integrity || 'NOT_YET_VERIFIED')],
                ['Last check', e.last_check ? `${utc(e.last_check.checked_at)} by ${e.last_check.checked_by}` : 'never'],
                ['Records', `${lin.records} (showing ${rec.records.length})`], ['Admission', lin.evidence.evidence_basis + ' · grant ' + (lin.evidence.grant_id || '—')]]),
            h('h3', 'Derived analyses'), table({ rows: lin.derived_runs, pageSize: 8, caption: 'Derived runs', columns: [
                { label: 'Run', render: (r) => `${humanize(r.kind)} v${r.version}` }, { label: 'Algorithm', key: 'algorithm_version' },
                { label: 'Output', render: (r) => badge(r.stored_output_intact ? 'VERIFIED' : 'FAILED', r.stored_output_intact ? 'intact' : 'hash mismatch') },
            ] }),
            h('h3', 'First records'), table({ rows: rec.records, pageSize: 5, caption: 'Records', columns: [
                { label: 'Row', render: (r) => (r.pointer && r.pointer.row) ?? '—' }, { label: 'Type', key: 'event_type' },
                { label: 'Time (UTC)', render: (r) => utc(r.occurred_at) }, { label: 'Record', render: (r) => h('code', shortHash(r.record_id, 16)) },
            ] }),
            h('p', { class: 'faint' }, lin.meaning)));
    }

    async function admissions() {
        await section(panel, () => api.get(`${B}/admissions`, { fresh: true }), (rows) => card('Admission requests', table({ rows, pageSize: 15, caption: 'Admission requests', columns: [
            { label: 'File', render: (r) => h('span', h('strong', r.source_name), h('br'), h('code', shortHash(r.source_sha256, 16))) },
            { label: 'Basis', render: (r) => h('span', r.evidence_basis, h('br'), h('span', { class: 'faint' }, r.authority_reference)) },
            { label: 'Requested', render: (r) => h('span', r.requested_by, h('br'), h('span', { class: 'faint' }, utc(r.requested_at))) },
            { label: 'Status', render: (r) => badge(r.status) },
            { label: 'Decision', render: (r) => r.decided_by ? h('span', r.decided_by, h('br'), h('span', { class: 'faint' }, r.decision_note)) : '—' },
            { label: 'Action', render: (r) => h('span', { class: 'row' },
                r.status === 'PENDING' && canApprove && r.requested_by !== me.user_id ? [
                    h('button', { class: 'primary', onclick: () => decide(r, 'APPROVE') }, 'Admit'),
                    h('button', { class: 'danger', onclick: () => decide(r, 'REJECT') }, 'Reject')] : null,
                r.status === 'APPROVED' && canIngest ? h('button', { class: 'primary', onclick: () => ingest(r) }, 'Start ingestion') : null,
                r.job_id ? h('span', { class: 'faint' }, `job ${r.job_id}`) : null) },
        ] })), { empty: 'No admission requests in this case.' });
    }

    async function decide(r, decision) {
        const v = await formDialog({ title: decision === 'APPROVE' ? 'Admit evidence' : 'Reject evidence', danger: decision === 'REJECT',
            description: `${r.source_name} - SHA-256 ${r.source_sha256}`, submit: decision === 'APPROVE' ? 'Admit' : 'Reject',
            fields: [{ name: 'note', label: 'Decision note', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`${B}/admissions/${r.request_id}/decision`, { decision, note: v.note }), 'Decision recorded')) admissions();
    }

    async function ingest(r) {
        const out = await act(() => api.post(`${B}/admissions/${r.request_id}/ingest`, {}), 'Ingestion started');
        if (out && out.job) watchJob(out.job.job_id);
        admissions();
    }

    function watchJob(jobId) {
        const box = h('div', { class: 'card', role: 'status' }, h('strong', `Ingestion job ${jobId}`), progress(0.1, 'Ingestion'));
        jobs.prepend(box);
        const poll = async () => {
            try {
                const j = await api.get(`${B}/jobs/${jobId}`, { fresh: true });
                clear(box).append(h('strong', `Ingestion job ${jobId}: `), badge(j.status),
                    progress(['COMPLETED', 'COMPLETED_WITH_REJECTIONS', 'FAILED'].includes(j.status) ? 1 : 0.5, 'Ingestion'),
                    h('p', { class: 'faint' }, `accepted ${j.records_accepted ?? 0} · rejected ${j.records_rejected ?? 0} · duplicates ${j.records_duplicate ?? 0}`));
                if (!['COMPLETED', 'COMPLETED_WITH_REJECTIONS', 'FAILED', 'REJECTED'].includes(j.status)) setTimeout(poll, 800);
            } catch { setTimeout(poll, 2000); }
        };
        poll();
    }

    async function custody() {
        await section(panel, () => Promise.all([api.get(`${B}/verification/custody`, { fresh: true }), api.get(`${B}/verification/custody/verify`, { fresh: true })]),
            ([c, v]) => card('Chain of custody',
                h('p', badge(v.valid ? 'VERIFIED' : 'FAILED', v.valid ? 'Chain valid' : 'Chain broken'), ` ${v.entries} entries · ${v.checkpoints_verified} of ${v.checkpoints} checkpoints verified`),
                table({ rows: [...c.events].reverse(), pageSize: 20, caption: 'Custody entries', columns: [
                    { label: '#', num: true, key: 'case_seq' }, { label: 'When', render: (e) => utc(e.occurred_at) },
                    { label: 'Category', render: (e) => badge('INFO', humanize(e.category)) }, { label: 'Action', render: (e) => humanize(e.action) },
                    { label: 'Actor', key: 'actor' }, { label: 'Evidence', render: (e) => e.evidence_id ? h('code', e.evidence_id) : '—' },
                ] })));
    }

    async function quarantine() {
        await section(panel, () => api.get(`${B}/quarantine`), (rows) => card('Rows that could not be normalized', table({ rows, pageSize: 20, caption: 'Quarantine', columns: [
            { label: 'Evidence', render: (q) => h('code', q.evidence_id) }, { label: 'Where', render: (q) => q.pointer ? JSON.stringify(q.pointer) : q.scope },
            { label: 'Reason', render: (q) => badge('FAILED', humanize(q.reason_code)) }, { label: 'Detail', key: 'detail' },
        ] })), { empty: 'No validation errors.' });
    }

    ctx.onEvent((ev) => { if (ev.event_type === 'EVIDENCE_INGESTED' || ev.event_type === 'EVIDENCE_INTEGRITY_FAILED') draw(); });
    draw();
}
