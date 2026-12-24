// TRINETRA Investigation Command Centre - boot, session, navigation, case context and live events.
import { h, clear, icon } from './core/dom.mjs';
import { createApi, friendly } from './core/api.mjs';
import { CaseStream } from './core/realtime.mjs';
import { toast, states } from './core/ui.mjs';

export const PAGES = [
    { id: 'dashboard', label: 'Dashboard', icon: 'dashboard', group: 'Overview' },
    { id: 'cases', label: 'Cases', icon: 'cases', group: 'Overview' },
    { id: 'evidence', label: 'Evidence', icon: 'evidence', group: 'Investigation', needsCase: true },
    { id: 'entities', label: 'Entity explorer', icon: 'entities', group: 'Investigation', needsCase: true },
    { id: 'graph', label: 'Knowledge graph', icon: 'graph', group: 'Investigation', needsCase: true },
    { id: 'assistant', label: 'Assistant', icon: 'assistant', group: 'Investigation', needsCase: true },
    { id: 'behaviour', label: 'Behaviour', icon: 'behaviour', group: 'Analysis', needsCase: true },
    { id: 'anomalies', label: 'Anomalies', icon: 'anomaly', group: 'Analysis', needsCase: true },
    { id: 'timeline', label: 'Timeline', icon: 'timeline', group: 'Analysis', needsCase: true },
    { id: 'agents', label: 'AI agents', icon: 'agents', group: 'Operations', needsCase: true },
    { id: 'ldra', label: 'Legal requests', icon: 'ldra', group: 'Operations', needsCase: true },
    { id: 'reports', label: 'Reports', icon: 'report', group: 'Operations', needsCase: true },
    { id: 'audit', label: 'Audit & security', icon: 'audit', group: 'Operations', needsCase: true },
];
const SESSION_KEY = 'trinetra.session';   // sessionStorage: cleared when the tab closes; never localStorage

const state = { token: null, me: null, cases: [], caseId: null, stream: null, listeners: new Set(), cleanup: null,
    connection: 'closed' };
const api = createApi({ token: () => state.token, onUnauthorized: () => signOut('Your session ended. Sign in again.') });

function theme(next) {
    const t = next || sessionStorage.getItem('trinetra.theme') ||
        (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    document.documentElement.dataset.theme = t;
    sessionStorage.setItem('trinetra.theme', t);
}

function signOut(message) {
    if (state.stream) state.stream.close();
    Object.assign(state, { token: null, me: null, cases: [], caseId: null, stream: null });
    sessionStorage.removeItem(SESSION_KEY);
    api.invalidate();
    renderLogin(message);
}

function renderLogin(message) {
    const app = clear(document.getElementById('app'));
    const input = h('input', { type: 'password', name: 'token', autocomplete: 'off', required: true, id: 'token',
        'aria-describedby': 'token-help' });
    const err = h('p', { class: 'state error hidden', role: 'alert' });
    const form = h('form', { class: 'card form login', 'aria-labelledby': 'login-title' },
        h('div', { class: 'brand' }, h('img', { src: '/img/trinetra.svg', alt: '', class: 'brand-mark' }),
            h('span', 'TRINETRA', h('small', 'Investigation Command Centre'))),
        h('h1', { id: 'login-title' }, 'Sign in'),
        message ? h('p', { class: 'notice warn' }, message) : null,
        h('label', { for: 'token' }, 'Access token', input),
        h('p', { id: 'token-help', class: 'faint' }, 'Use the token your organisation issued. It is kept only for this browser tab.'),
        err, h('button', { class: 'primary', type: 'submit' }, 'Sign in'));
    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        state.token = input.value.trim();
        try {
            await boot();
            sessionStorage.setItem(SESSION_KEY, state.token);
        } catch (ex) {
            state.token = null;
            err.textContent = ex.status === 401 ? 'The token was not accepted.' : friendly(ex);
            err.classList.remove('hidden');
        }
    });
    app.append(h('main', { id: 'main' }, form));
    input.focus();
}

function setConnection(s) {
    state.connection = s;
    const el = document.getElementById('conn');
    if (!el) return;
    const label = { live: 'Live', connecting: 'Connecting', reconnecting: 'Reconnecting', offline: 'Offline - retrying',
        denied: 'Live updates not permitted', closed: 'No case selected' }[s] || s;
    el.className = `badge conn ${s === 'live' ? 'ok' : s === 'denied' ? 'bad' : 'warn'}`;
    el.textContent = label;
}

function connect() {
    if (state.stream) state.stream.close();
    state.stream = null;
    if (!state.caseId) { setConnection('closed'); return; }
    const c = state.cases.find((x) => x.case_id === state.caseId);
    if (!c || c.status !== 'ACTIVE' || !state.me.permissions.includes('VERIFY_EVIDENCE')) { setConnection('denied'); return; }
    state.stream = new CaseStream({ caseId: state.caseId, token: () => state.token, onState: setConnection,
        onEvent: (ev) => {
            api.invalidate();
            for (const fn of state.listeners) { try { fn(ev); } catch { /* a page listener must not break others */ } }
        } });
    state.stream.open();
}

async function boot() {
    const [me, cases] = await Promise.all([api.get('/me', { fresh: true }), api.get('/cases', { fresh: true })]);
    state.me = me; state.cases = cases;
    const remembered = sessionStorage.getItem('trinetra.case');
    state.caseId = cases.some((c) => c.case_id === remembered) ? remembered :
        (cases.find((c) => c.status === 'ACTIVE') || cases[0] || {}).case_id || null;
    renderShell();
    connect();
    if (!location.hash) location.hash = '#/dashboard';
    route();
}

function renderShell() {
    const app = clear(document.getElementById('app'));
    const picker = h('select', { class: 'case-picker', 'aria-label': 'Active case', id: 'case-picker' },
        state.cases.length ? null : h('option', { value: '' }, 'No cases assigned'),
        state.cases.map((c) => h('option', { value: c.case_id, selected: c.case_id === state.caseId },
            `${c.case_number} - ${c.title}${c.status === 'ARCHIVED' ? ' (archived)' : ''}`)));
    picker.addEventListener('change', () => { selectCase(picker.value); });
    const nav = h('nav', { class: 'nav', id: 'nav', 'aria-label': 'Main' });
    let group = null; const list = h('ul');
    for (const p of PAGES) {
        if (p.group !== group) { group = p.group; list.append(h('li', { class: 'nav-group' }, group)); }
        list.append(h('li', h('a', { href: `#/${p.id}`, 'data-page': p.id }, icon(p.icon), p.label)));
    }
    nav.append(list);
    const toggle = h('button', { class: 'nav-toggle', 'aria-label': 'Menu', 'aria-controls': 'nav', 'aria-expanded': 'false',
        onclick: () => { const open = nav.dataset.open !== 'true'; nav.dataset.open = String(open); toggle.setAttribute('aria-expanded', String(open)); } },
    icon('menu'));
    const shell = h('div', { class: 'shell' },
        h('header', { class: 'topbar' }, toggle,
            h('div', { class: 'brand' }, h('img', { src: '/img/trinetra.svg', alt: '', class: 'brand-mark' }),
                h('span', 'TRINETRA', h('small', 'Investigation Command Centre'))),
            h('span', { class: 'spacer' }), picker,
            h('span', { id: 'conn', class: 'badge conn warn', role: 'status' }, '…'),
            h('button', { 'aria-label': 'Switch colour theme', title: 'Switch colour theme',
                onclick: () => theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark') }, icon('sun')),
            h('span', { class: 'muted user-label', title: state.me.permissions.join(', ') }, `${state.me.username} · ${state.me.role.replace('_', ' ').toLowerCase()}`),
            h('button', { onclick: () => signOut('You signed out.') }, 'Sign out')),
        state.me.demo_mode ? h('div', { class: 'demo-banner', role: 'note' },
            'SYNTHETIC DEMONSTRATION MODE - mock identities and synthetic evidence only. Not for real investigations.') : null,
        nav, h('main', { class: 'main', id: 'main', tabindex: -1 }));
    app.append(shell);
    setConnection(state.connection);
}

export function selectCase(caseId) {
    state.caseId = caseId || null;
    sessionStorage.setItem('trinetra.case', state.caseId || '');
    const picker = document.getElementById('case-picker');
    if (picker && picker.value !== caseId) picker.value = caseId;
    connect(); route();
}

async function refreshCases(selectId) {
    state.cases = await api.get('/cases', { fresh: true });
    renderShell();
    if (selectId) selectCase(selectId); else route();
}

let routeToken = 0;
async function route() {
    if (!state.me) return;
    const id = (location.hash.match(/^#\/([a-z]+)/) || [])[1] || 'dashboard';
    const pageDef = PAGES.find((p) => p.id === id) || PAGES[0];
    document.querySelectorAll('.nav a').forEach((a) => a.setAttribute('aria-current', a.dataset.page === pageDef.id ? 'page' : 'false'));
    const nav = document.getElementById('nav'); if (nav) nav.dataset.open = 'false';
    const main = document.getElementById('main');
    if (state.cleanup) { try { state.cleanup(); } catch { /* ignore */ } state.cleanup = null; }
    state.listeners.clear();
    clear(main).append(states.loading('Loading page'));
    document.title = `${pageDef.label} · TRINETRA`;
    const my = ++routeToken;
    const caseInfo = state.cases.find((c) => c.case_id === state.caseId) || null;
    if (pageDef.needsCase && !caseInfo) {
        clear(main).append(h('div', { class: 'state' }, 'Select a case first (top bar), or create one under Cases.'));
        return;
    }
    try {
        const mod = await import(`./pages/${pageDef.id}.mjs`);   // pages load lazily, once each
        if (my !== routeToken) return;
        clear(main);
        const ctx = { root: main, api, me: state.me, caseId: state.caseId, caseInfo, cases: state.cases,
            navigate: (hash) => { location.hash = hash; }, onEvent: (fn) => state.listeners.add(fn),
            refreshCases, selectCase, archived: caseInfo && caseInfo.status !== 'ACTIVE' };
        state.cleanup = await mod.render(ctx) || null;
        main.focus({ preventScroll: true });
    } catch (err) {
        if (my !== routeToken) return;
        clear(main).append(states.error(err, route));
        if (!(err && err.status)) console.error(err);   // eslint-disable-line no-console
    }
}

window.addEventListener('hashchange', route);
window.addEventListener('keydown', (e) => {   // Escape closes the small-screen menu
    const nav = document.getElementById('nav');
    if (e.key === 'Escape' && nav && nav.dataset.open === 'true') {
        nav.dataset.open = 'false';
        const t = document.querySelector('.nav-toggle'); if (t) { t.setAttribute('aria-expanded', 'false'); t.focus(); }
    }
});
window.addEventListener('DOMContentLoaded', async () => {
    theme();
    state.token = sessionStorage.getItem(SESSION_KEY);
    if (!state.token) { renderLogin(); return; }
    try { await boot(); } catch (err) { signOut(err.status === 401 ? 'Your session ended. Sign in again.' : friendly(err)); }
});
window.addEventListener('unhandledrejection', (e) => { toast(friendly(e.reason), 'bad'); });
