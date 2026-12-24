// M13.14 Audit and security - authorized audit log, evidence integrity results, agent execution history and
// the case's access assignments (managed under Cases). The API decides who may see what.
import { h } from '../core/dom.mjs';
import { badge, card, kv, section, table, tabs } from '../core/ui.mjs';
import { humanize, utc } from '../core/format.mjs';

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const panel = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Audit and security'),
        h('p', 'Tamper-evident records of what happened in this case and who may act on it.'))),
    tabs([{ id: 'security', label: 'Integrity and access' }, { id: 'audit', label: 'Audit log' }], (id) => (id === 'audit' ? audit() : security())), panel);

    async function security() {
        await section(panel, () => api.get(`/cases/${encodeURIComponent(caseId)}/security`, { fresh: true }), (s) => h('div', { class: 'stack' },
            h('div', { class: 'grid cols-2' },
                card('Chain of custody', kv([['Chain', badge(s.custody.valid ? 'VERIFIED' : 'FAILED', s.custody.valid ? 'valid' : 'broken')],
                    ['Entries', s.custody.entries], ['Checkpoints verified', `${s.custody.checkpoints_verified} of ${s.custody.checkpoints}`],
                    ['Audit journal', badge(s.custody.audit_journal_valid === false ? 'FAILED' : 'VERIFIED', s.custody.audit_journal_valid === false ? 'invalid' : 'valid')]]),
                (s.custody.problems || []).length ? h('p', { class: 'notice bad' }, s.custody.problems.map((p) => p.code).join(', ')) : null),
                card('Your access', kv([['Role', humanize(s.access.your_role)], ['Permissions', s.access.your_permissions.map(humanize).join(', ')],
                    ['Case members', s.access.members ? Object.entries(s.access.members).map(([u, r]) => `${u} (${humanize(r)})`).join(', ') : 'managed by the host case system']]),
                h('p', { class: 'faint' }, 'Assignments are changed by the case lead, an assigned supervisor or an administrator under Cases.'))),
            card('Evidence integrity', table({ rows: s.integrity, pageSize: 15, caption: 'Evidence integrity', columns: [
                { label: 'Source', key: 'source_name' }, { label: 'Status', render: (e) => badge(e.status) }, { label: 'Integrity', render: (e) => badge(e.integrity) },
                { label: 'Last check', render: (e) => (e.last_check ? `${utc(e.last_check.checked_at)} by ${e.last_check.checked_by}` : 'never') },
                { label: 'SHA-256', render: (e) => h('code', e.source_sha256) }] })),
            card('Agent execution history', table({ rows: s.workflow_history, pageSize: 10, caption: 'Workflow history', columns: [
                { label: 'Workflow', render: (w) => h('span', humanize(w.name), h('br'), h('code', w.workflow_id)) }, { label: 'Status', render: (w) => badge(w.status) },
                { label: 'Outcome', render: (w) => humanize(w.outcome || '—') }, { label: 'Started', render: (w) => `${w.requested_by} · ${utc(w.created_at)}` },
                { label: 'Finished', render: (w) => utc(w.finished_at) }] }))));
    }

    async function audit() {
        const canCase = me.designated_approver || me.can_view_system_audit;
        if (!canCase) { panel.replaceChildren(h('div', { class: 'state' }, 'The audit log is available to designated approvers of the case and system auditors.')); return; }
        await section(panel, () => api.get('/audit', { query: { case_id: caseId, limit: 500 }, fresh: true }), (d) => card(`Audit entries for this case (${d.total})`,
            h('p', badge(d.integrity_valid ? 'VERIFIED' : 'FAILED', d.integrity_valid ? 'Audit journal HMAC chain valid' : 'AUDIT JOURNAL INTEGRITY FAILURE')),
            table({ rows: d.items, pageSize: 25, caption: 'Audit entries', columns: [
                { label: '#', num: true, key: 'sequence' }, { label: 'When', render: (e) => utc(e.at) }, { label: 'Actor', key: 'actor' },
                { label: 'Action', render: (e) => e.security_alert ? badge('FAILED', humanize(e.metadata.reason || e.action)) : humanize(e.action) },
                { label: 'Subject', render: (e) => h('code', e.entity_id) }] })));
    }

    security();
}
