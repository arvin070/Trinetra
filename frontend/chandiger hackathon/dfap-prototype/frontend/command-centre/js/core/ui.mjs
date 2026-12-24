// Reusable Command Centre components (DOM). All text goes through h(), never innerHTML.
import { h, clear } from './dom.mjs';
import { humanize, page, tone, windowRange } from './format.mjs';
import { friendly } from './api.mjs';

export function badge(status, label) {
    return h('span', { class: `badge ${tone(status)}` }, label ?? humanize(status));
}

export function stat(label, value, sub, attrs = {}) {
    return h('div', { class: 'card stat', ...attrs }, h('span', { class: 'value' }, value ?? '—'),
        h('span', { class: 'label' }, label), sub ? h('span', { class: 'sub' }, sub) : null);
}

export function card(title, ...children) {
    return h('section', { class: 'card stack', 'aria-label': typeof title === 'string' ? title : undefined },
        typeof title === 'string' ? h('h2', title) : title, ...children);
}

export function kv(pairs) {
    return h('dl', { class: 'kv' }, pairs.filter(Boolean).flatMap(([k, v]) => [h('dt', k), h('dd', v ?? '—')]));
}

export function progress(fraction, label) {
    const pct = Math.round(Math.max(0, Math.min(1, Number(fraction) || 0)) * 100);
    return h('div', { class: 'progress', role: 'progressbar', 'aria-valuenow': pct, 'aria-valuemin': 0,
        'aria-valuemax': 100, 'aria-label': label || 'Progress' }, h('span', { style: { width: `${pct}%` } }));
}

export const states = {
    loading: (label = 'Loading…') => h('div', { class: 'stack', role: 'status', 'aria-live': 'polite' },
        h('span', { class: 'sr-only' }, label), h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }),
        h('div', { class: 'skeleton', style: { width: '60%' } })),
    empty: (text) => h('div', { class: 'state' }, text),
    error: (err, retry) => h('div', { class: 'state error', role: 'alert' }, friendly(err),
        retry ? h('div', h('button', { onclick: retry, style: { marginTop: '8px' } }, 'Retry')) : null),
};

/** Render an async section with loading, empty and error states. */
export async function section(container, load, render, { empty = 'Nothing to show yet.' } = {}) {
    clear(container).append(states.loading());
    try {
        const data = await load();
        clear(container);
        const isEmpty = data === null || data === undefined || (Array.isArray(data) && !data.length);
        container.append(isEmpty ? states.empty(empty) : render(data));
        return data;
    } catch (err) {
        clear(container).append(states.error(err, () => section(container, load, render, { empty })));
        return null;
    }
}

/** Paged table. columns: [{key, label, render?(row), num?}] */
export function table({ columns, rows, pageSize = 25, onSelect, caption, empty = 'No rows.' }) {
    const wrap = h('div');
    let p = 0, selected = null;
    function draw() {
        clear(wrap);
        if (!rows.length) { wrap.append(states.empty(empty)); return; }
        const pg = page(rows, p, pageSize);
        const tbody = h('tbody', pg.items.map((r) => {
            const tr = h('tr', { tabindex: onSelect ? 0 : undefined, 'aria-selected': selected === r ? 'true' : undefined },
                columns.map((c) => h('td', { class: c.num ? 'num' : undefined }, c.render ? c.render(r) : (r[c.key] ?? '—'))));
            if (onSelect) {
                const pick = () => { selected = r; onSelect(r); draw(); };
                tr.addEventListener('click', pick);
                tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
            }
            return tr;
        }));
        wrap.append(h('div', { class: 'table-wrap' }, h('table', caption ? h('caption', { class: 'sr-only' }, caption) : null,
            h('thead', h('tr', columns.map((c) => h('th', { scope: 'col', class: c.num ? 'num' : undefined }, c.label)))),
            tbody)));
        if (pg.pages > 1) {
            wrap.append(h('nav', { class: 'pager', 'aria-label': 'Pagination' },
                h('button', { onclick: () => { p -= 1; draw(); }, disabled: pg.page === 0 }, 'Previous'),
                h('span', `Page ${pg.page + 1} of ${pg.pages} (${pg.total} rows)`),
                h('button', { onclick: () => { p += 1; draw(); }, disabled: pg.page >= pg.pages - 1 }, 'Next')));
        }
    }
    draw();
    return wrap;
}

/** Virtualized list: renders only the visible rows (thousands of timeline events stay responsive). */
export function virtualList({ items, rowHeight = 36, height = 480, render, onSelect, label = 'List' }) {
    const box = h('div', { class: 'virtual', style: { height: `${height}px` }, role: 'listbox', tabindex: 0, 'aria-label': label });
    const spacer = h('div', { style: { position: 'relative' } });
    box.append(spacer);
    let selected = -1;
    function draw() {
        const r = windowRange(box.scrollTop, height, rowHeight, items.length);
        spacer.style.height = `${r.height}px`;
        clear(spacer);
        for (let i = r.first; i < r.last; i++) {
            const row = h('div', { class: 'v-row', role: 'option', 'aria-selected': i === selected ? 'true' : 'false',
                style: { top: `${i * rowHeight}px`, height: `${rowHeight}px` } }, render(items[i], i));
            row.addEventListener('click', () => { selected = i; onSelect && onSelect(items[i], i); draw(); });
            spacer.append(row);
        }
    }
    box.addEventListener('scroll', () => requestAnimationFrame(draw), { passive: true });
    box.addEventListener('keydown', (e) => {
        if (!['ArrowDown', 'ArrowUp', 'Enter'].includes(e.key) || !items.length) return;
        e.preventDefault();
        if (e.key === 'Enter') { if (selected >= 0 && onSelect) onSelect(items[selected], selected); return; }
        selected = Math.max(0, Math.min(items.length - 1, selected + (e.key === 'ArrowDown' ? 1 : -1)));
        const top = selected * rowHeight;
        if (top < box.scrollTop) box.scrollTop = top;
        if (top + rowHeight > box.scrollTop + height) box.scrollTop = top + rowHeight - height;
        draw();
        onSelect && onSelect(items[selected], selected);
    });
    requestAnimationFrame(draw);
    return box;
}

let toastBox;
export function toast(message, kind = 'info') {
    if (!toastBox) { toastBox = h('div', { class: 'toasts', role: 'status', 'aria-live': 'polite' }); document.body.append(toastBox); }
    const t = h('div', { class: `toast ${kind}` }, message);
    toastBox.append(t);
    setTimeout(() => t.remove(), kind === 'bad' ? 9000 : 5000);
}

/** Modal form. fields: [{name, label, type?, options?, required?, value?, min?, placeholder?}]. Resolves values or null. */
export function formDialog({ title, description, fields, submit = 'Submit', danger = false }) {
    return new Promise((resolve) => {
        const inputs = {};
        const form = h('form', { class: 'form', method: 'dialog' },
            h('h2', title), description ? h('p', { class: 'muted' }, description) : null,
            fields.map((f) => {
                let input;
                if (f.type === 'select') {
                    input = h('select', { name: f.name, required: f.required }, f.options.map((o) =>
                        h('option', { value: typeof o === 'string' ? o : o.value, selected: (typeof o === 'string' ? o : o.value) === f.value },
                            typeof o === 'string' ? humanize(o) : o.label)));
                } else if (f.type === 'textarea') {
                    input = h('textarea', { name: f.name, required: f.required, minlength: f.min, placeholder: f.placeholder }, f.value || '');
                } else {
                    input = h('input', { name: f.name, type: f.type || 'text', required: f.required, minlength: f.min,
                        placeholder: f.placeholder, value: f.value, accept: f.accept });
                }
                inputs[f.name] = input;
                return h('label', f.label, input, f.help ? h('span', { class: 'faint' }, f.help) : null);
            }),
            h('div', { class: 'row', style: { justifyContent: 'flex-end' } },
                h('button', { type: 'button', value: 'cancel', onclick: () => { dlg.close(); resolve(null); } }, 'Cancel'),
                h('button', { type: 'submit', class: danger ? 'danger' : 'primary' }, submit)));
        const dlg = h('dialog', { 'aria-label': title }, form);
        form.addEventListener('submit', (e) => {
            e.preventDefault();
            if (!form.reportValidity()) return;
            const out = {};
            for (const [k, el] of Object.entries(inputs)) out[k] = el.type === 'file' ? el.files[0] : el.value;
            dlg.close(); dlg.remove(); resolve(out);
        });
        dlg.addEventListener('cancel', () => { dlg.remove(); resolve(null); });
        document.body.append(dlg);
        dlg.showModal();
    });
}

export function tabs(items, onChange, selectedId) {
    const bar = h('div', { class: 'tabs', role: 'tablist' });
    const first = Math.max(0, items.findIndex((it) => it.id === selectedId));
    const buttons = items.map((it, i) => h('button', { role: 'tab', 'aria-selected': i === first ? 'true' : 'false',
        id: `tab-${it.id}`, onclick: () => select(i), onkeydown: (e) => {
            if (e.key === 'ArrowRight') select((i + 1) % items.length);
            if (e.key === 'ArrowLeft') select((i - 1 + items.length) % items.length);
        } }, it.label));
    function select(i) {
        buttons.forEach((b, j) => b.setAttribute('aria-selected', i === j ? 'true' : 'false'));
        buttons[i].focus();
        onChange(items[i].id);
    }
    bar.append(...buttons);
    bar.select = (id) => { const i = items.findIndex((it) => it.id === id); if (i >= 0) select(i); };
    return bar;
}

/** Wrap an action: authorization stays with the API; the UI reports the API's decision. */
export async function act(fn, success) {
    try {
        const out = await fn();
        if (success) toast(success, 'ok');
        return out;
    } catch (err) {
        toast(friendly(err), 'bad');
        return null;
    }
}
