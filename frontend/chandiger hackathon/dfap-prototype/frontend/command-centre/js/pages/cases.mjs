// M13.04 Case management - create cases, assignments, objectives and notes, archival, history.
import { h, clear } from '../core/dom.mjs';
import { act, badge, card, formDialog, kv, section, table } from '../core/ui.mjs';
import { humanize, utc } from '../core/format.mjs';

const ROLES = ['INVESTIGATOR', 'ANALYST', 'LEGAL_REVIEWER', 'SUPERVISOR', 'OBSERVER'];

export async function render(ctx) {
    const { api, me } = ctx;
    const detail = h('div');
    const list = h('div');
    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Cases'), h('p', 'Assignments decide who may work on a case; roles decide what they may do.')),
        h('span', { class: 'spacer' }),
        me.can_create_cases ? h('button', { class: 'primary', onclick: create }, 'New case') : null),
    h('div', { class: 'split' }, card('Your cases', list), detail));

    async function create() {
        const v = await formDialog({ title: 'New case', submit: 'Create case', fields: [
            { name: 'case_number', label: 'Case number (e.g. FIR-123/2026)', required: true, min: 2 },
            { name: 'title', label: 'Title', required: true, min: 3 },
            { name: 'description', label: 'Description', type: 'textarea' },
            { name: 'objective', label: 'First investigation objective', type: 'textarea' },
        ] });
        if (!v) return;
        const c = await act(() => api.post('/cases', { case_number: v.case_number, title: v.title, description: v.description,
            objectives: v.objective ? [v.objective] : [] }), 'Case created');
        if (c) await ctx.refreshCases(c.case_id);
    }

    function drawList() {
        clear(list).append(table({ rows: ctx.cases, pageSize: 12, caption: 'Cases', onSelect: (c) => show(c.case_id), columns: [
            { label: 'Case', render: (c) => h('span', h('strong', c.case_number), h('br'), h('span', { class: 'faint' }, c.title)) },
            { label: 'Status', render: (c) => badge(c.status) },
            { label: 'Managed by', render: (c) => humanize(c.managed_by) },
            { label: 'Lead', key: 'lead_user' },
        ], empty: 'No cases are assigned to you.' }));
    }

    async function show(caseId) {
        await section(detail, () => api.get(`/cases/${encodeURIComponent(caseId)}`, { fresh: true }), (c) => {
            const managed = c.managed_by === 'TRINETRA';
            const canManage = managed && (me.role === 'ADMIN' || c.lead_user === me.user_id ||
                (me.role === 'SUPERVISOR' && c.members.some((m) => m.user_id === me.user_id)));
            const out = card(`${c.case_number}`,
                kv([['Title', c.title], ['Status', badge(c.status)], ['Lead', c.lead_user], ['Managed by', humanize(c.managed_by)],
                    ['Created', c.created_at ? `${utc(c.created_at)} by ${c.created_by}` : 'host case system'],
                    ['Your permissions here', Object.entries(c.permissions).filter(([, v]) => v).map(([k]) => humanize(k)).join(', ') || 'none']]),
                c.description ? h('p', c.description) : null,
                h('div', { class: 'row' },
                    h('button', { onclick: () => { ctx.selectCase(c.case_id); ctx.navigate('#/evidence'); }, disabled: c.status !== 'ACTIVE' }, 'Open case'),
                    canManage ? h('button', { onclick: () => assign(c) }, 'Assign member') : null,
                    canManage ? h('button', { class: c.status === 'ACTIVE' ? 'danger' : '', onclick: () => status(c) },
                        c.status === 'ACTIVE' ? 'Archive case' : 'Reopen case') : null),
                h('h3', 'Members'),
                table({ rows: c.members, pageSize: 20, caption: 'Members', columns: [
                    { label: 'User', key: 'user_id' }, { label: 'Case role', render: (m) => humanize(m.case_role) },
                    { label: '', render: (m) => canManage && m.user_id !== c.lead_user ?
                        h('button', { class: 'link', onclick: () => remove(c, m.user_id) }, 'Remove') : '' },
                ] }),
                h('h3', 'Objectives and notes'),
                managed ? h('div', { class: 'row' },
                    h('button', { onclick: () => note(c, 'OBJECTIVE'), disabled: c.status !== 'ACTIVE' }, 'Add objective'),
                    h('button', { onclick: () => note(c, 'NOTE'), disabled: c.status !== 'ACTIVE' }, 'Add note')) :
                    h('p', { class: 'faint' }, 'Notes are kept for TRINETRA-managed cases.'),
                c.notes.length ? h('div', c.notes.map((n) => h('div', { class: 'statement' }, badge(n.kind === 'OBJECTIVE' ? 'INFERRED' : 'METHOD', humanize(n.kind)),
                    ' ', n.text, h('div', { class: 'meta' }, `${n.author} · ${utc(n.created_at)}`)))) : h('p', { class: 'faint' }, 'None yet.'),
                h('h3', 'Case history'), h('p', { class: 'faint' }, `Hash chain ${c.history.valid ? 'verified' : 'BROKEN'} · ${c.history.entries.length} entries`),
                table({ rows: [...c.history.entries].reverse(), pageSize: 8, caption: 'History', columns: [
                    { label: 'When', render: (e) => utc(e.at) }, { label: 'Who', key: 'actor' }, { label: 'Action', render: (e) => humanize(e.action) },
                ] }));
            return out;
        });
    }

    async function assign(c) {
        const v = await formDialog({ title: `Assign to ${c.case_number}`, submit: 'Assign', fields: [
            { name: 'user_id', label: 'User id', required: true }, { name: 'case_role', label: 'Case role', type: 'select', options: ROLES, required: true },
        ] });
        if (v && await act(() => api.post(`/cases/${c.case_id}/members`, v), 'Member assigned')) show(c.case_id);
    }
    async function remove(c, userId) {
        if (await act(() => api.del(`/cases/${c.case_id}/members/${encodeURIComponent(userId)}`), 'Member removed')) show(c.case_id);
    }
    async function note(c, kind) {
        const v = await formDialog({ title: kind === 'OBJECTIVE' ? 'Add objective' : 'Add note', submit: 'Save',
            fields: [{ name: 'text', label: 'Text', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`/cases/${c.case_id}/notes`, { kind, text: v.text }), 'Saved')) show(c.case_id);
    }
    async function status(c) {
        const target = c.status === 'ACTIVE' ? 'ARCHIVED' : 'ACTIVE';
        const v = await formDialog({ title: target === 'ARCHIVED' ? 'Archive case' : 'Reopen case', danger: target === 'ARCHIVED',
            description: target === 'ARCHIVED' ? 'An archived case is read-only for everyone until it is reopened.' : undefined,
            submit: target === 'ARCHIVED' ? 'Archive' : 'Reopen', fields: [{ name: 'reason', label: 'Reason', type: 'textarea', required: true, min: 3 }] });
        if (v && await act(() => api.post(`/cases/${c.case_id}/status`, { status: target, reason: v.reason }), 'Case updated')) {
            await ctx.refreshCases();
        }
    }

    drawList();
    if (ctx.caseId) show(ctx.caseId);
}
