// M13.11 Multi-AI agent command centre - registered agents with availability, the latest workflow's steps
// (state, progress, dependencies, findings, errors, duration) and authorized start / cancel / retry.
import { h } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, progress, section, table } from '../core/ui.mjs';
import { duration, humanize, num, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const canRun = me.permissions.includes('VERIFY_EVIDENCE') && !ctx.archived;
    const board = h('div'); const approvals = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'AI agent command centre'),
        h('p', 'Agents run deterministic analyses on the case evidence; consequential steps wait for a designated human approver.')),
    h('span', { class: 'spacer' }), canRun ? h('button', { class: 'primary', onclick: start }, 'Start workflow') : null), board, approvals);

    async function start() {
        const defs = await act(() => api.get('/workflow-definitions'));
        if (!defs) return;
        const list = Array.isArray(defs) ? defs : defs.items || [];
        const v = await formDialog({ title: 'Start an investigation workflow', submit: 'Start', fields: [
            { name: 'workflow', label: 'Workflow', type: 'select', required: true, value: 'STANDARD_INVESTIGATION',
                options: list.map((d) => ({ value: d.name, label: `${humanize(d.name)} - ${d.description}` })) },
            { name: 'objective', label: 'Objective', type: 'textarea', required: true, min: 3 },
            { name: 'report_template', label: 'Report template', type: 'select', value: 'TECHNICAL-DETAILED',
                options: [{ value: 'TECHNICAL-DETAILED', label: 'Detailed technical report' }, { value: 'EXECUTIVE-SUMMARY', label: 'Executive report' }] },
        ] });
        if (!v) return;
        const parameters = v.workflow === 'STANDARD_INVESTIGATION' ? { report_template: v.report_template } : {};
        if (await act(() => api.post('/workflows', { case_id: caseId, workflow: v.workflow, objective: v.objective, parameters }), 'Workflow started')) load();
    }

    async function load() {
        await section(board, () => api.get(`/cases/${encodeURIComponent(caseId)}/agent-board`, { fresh: true }), (b) => {
            const wf = b.workflow;
            const done = b.steps.filter((s) => ['COMPLETED', 'SKIPPED'].includes(s.state)).length;
            return h('div', { class: 'stack' },
                wf ? card(`Latest workflow: ${humanize(wf.name)}`, kv([['Workflow', h('code', wf.workflow_id)], ['Status', badge(wf.status)],
                    ['Objective', wf.objective], ['Started by', `${wf.requested_by} at ${utc(wf.created_at)}`],
                    ['Progress', h('span', { class: 'row' }, progress(b.steps.length ? done / b.steps.length : 0, 'Workflow progress'), `${done} of ${b.steps.length} steps`)]]),
                h('div', { class: 'row' },
                    canRun && ['PENDING', 'RUNNING', 'WAITING_FOR_APPROVAL'].includes(wf.status) ? h('button', { class: 'danger', onclick: () => control(wf, 'cancel') }, 'Cancel workflow') : null,
                    canRun && ['FAILED', 'BLOCKED'].includes(wf.status) ? h('button', { onclick: () => control(wf, 'retry') }, 'Retry failed steps') : null),
                table({ rows: b.steps, pageSize: 20, caption: 'Workflow steps', columns: [
                    { label: 'Step', render: (s) => h('span', h('strong', humanize(s.step_id)), h('br'), h('span', { class: 'faint' }, s.agent_name || humanize(s.capability))) },
                    { label: 'State', render: (s) => h('span', badge(s.state), s.reason ? h('div', { class: 'faint' }, s.reason.slice(0, 120)) : null) },
                    { label: 'Progress', render: (s) => progress(s.progress, `${s.step_id} progress`) },
                    { label: 'Depends on', render: (s) => s.depends_on.map(humanize).join(', ') || '—' },
                    { label: 'Findings', num: true, render: (s) => s.findings === null ? '—' : num(s.findings) },
                    { label: 'Errors', render: (s) => s.errors.length ? h('span', { class: 'class-CONFLICT' }, s.errors.join('; ')) : '—' },
                    { label: 'Duration', num: true, render: (s) => duration(s.duration_seconds) },
                    { label: 'Attempts', num: true, render: (s) => num(s.attempts) },
                ] })) : h('div', { class: 'state' }, 'No workflow has run in this case yet.'),
                card('Registered agents', table({ rows: b.agents, pageSize: 20, caption: 'Registered agents', columns: [
                    { label: 'Agent', render: (a) => h('span', h('strong', a.name), h('br'), h('code', a.agent_id)) },
                    { label: 'Version', key: 'version' }, { label: 'Availability', render: (a) => badge(a.state) },
                    { label: 'Capabilities', render: (a) => a.capabilities.map(humanize).join(', ') },
                    { label: 'Depends on', render: (a) => a.depends_on.map(humanize).join(', ') || '—' },
                ] })));
        });
        await section(approvals, () => api.get('/approvals', { query: { case_id: caseId, status: 'PENDING' }, fresh: true }), (d) =>
            card('Waiting for human approval', table({ rows: d.items, pageSize: 10, caption: 'Pending approvals', columns: [
                { label: 'Kind', render: (a) => badge('PENDING', humanize(a.kind)) }, { label: 'Reason', key: 'reason' },
                { label: 'Requested', render: (a) => `${a.requested_by} · ${utc(a.requested_at)}` }, { label: 'Expires', render: (a) => utc(a.expires_at) },
                { label: '', render: (a) => a.kind === 'FINAL_REPORT' ? h('a', { href: '#/reports' }, 'Review the report') :
                    me.designated_approver || a.kind === 'AMBIGUOUS_ENTITY_MERGE' ? h('span', { class: 'row' },
                        h('button', { class: 'primary', onclick: () => decide(a, 'approve') }, 'Approve'),
                        h('button', { class: 'danger', onclick: () => decide(a, 'reject') }, 'Reject')) : '' },
            ] })), { empty: 'No approvals are waiting.' });
    }

    async function control(wf, action) {
        const v = await formDialog({ title: `${humanize(action)} workflow`, danger: action === 'cancel', submit: humanize(action),
            fields: [{ name: 'reason', label: 'Reason', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`/workflows/${wf.workflow_id}/${action}`, { reason: v.reason }), `Workflow ${action} requested`)) load();
    }
    async function decide(a, action) {
        const v = await formDialog({ title: `${humanize(action)}: ${humanize(a.kind)}`, danger: action === 'reject', submit: humanize(action),
            description: a.reason, fields: [{ name: 'comment', label: 'Comment', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`/approvals/${a.approval_id}/${action}`, { comment: v.comment, expected_subject_sha256: a.subject_sha256 }), 'Decision recorded')) load();
    }

    let t = null;
    ctx.onEvent(() => { clearTimeout(t); t = setTimeout(load, 600); });
    await load();
    return () => clearTimeout(t);
}
