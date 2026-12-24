// Safe DOM construction. Data is only ever written as text (textContent / attribute values): the Command
// Centre never assigns innerHTML from data, so evidence content cannot inject markup or script.
const SVG_NS = 'http://www.w3.org/2000/svg';
const URL_ATTRS = new Set(['href', 'src', 'action', 'formaction', 'xlink:href']);

export function safeUrl(value) {
    const s = String(value ?? '').trim();
    if (s.startsWith('#') || s.startsWith('/')) return s.startsWith('//') ? '#' : s;
    if (/^(https?:|blob:)/i.test(s)) return s;
    return '#';   // javascript:, data:, vbscript: and anything else is neutralised
}

function apply(node, attrs) {
    for (const [k, v] of Object.entries(attrs || {})) {
        if (v === undefined || v === null || v === false) continue;
        if (k.startsWith('on') && typeof v === 'function') { node.addEventListener(k.slice(2).toLowerCase(), v); continue; }
        if (k === 'class') { node.setAttribute('class', Array.isArray(v) ? v.filter(Boolean).join(' ') : v); continue; }
        if (k === 'style' && typeof v === 'object') { Object.assign(node.style, v); continue; }
        if (k === 'dataset') { Object.assign(node.dataset, v); continue; }
        if (k.startsWith('on')) continue;   // string event handlers are never set
        node.setAttribute(k, URL_ATTRS.has(k) ? safeUrl(v) : (v === true ? '' : String(v)));
    }
}

function append(node, children) {
    for (const c of children.flat(Infinity)) {
        if (c === null || c === undefined || c === false) continue;
        node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
}

/** h('div', {class: 'card'}, 'text', child) */
export function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    // a second argument that is not a plain attribute object is the first child (including 0 and '')
    if (attrs !== null && attrs !== undefined && (typeof attrs !== 'object' || attrs instanceof Node || Array.isArray(attrs))) {
        children.unshift(attrs);
    } else apply(node, attrs);
    append(node, children);
    return node;
}

export function s(tag, attrs, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
        if (v !== undefined && v !== null && !k.startsWith('on')) node.setAttribute(k, String(v));
    }
    for (const c of children.flat(Infinity)) {
        if (c === null || c === undefined || c === false) continue;
        node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
}

export function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

const ICONS = {
    dashboard: 'M3 3h8v8H3zM13 3h8v5h-8zM13 10h8v11h-8zM3 13h8v8H3z',
    cases: 'M4 6h16v14H4zM9 6V4h6v2',
    evidence: 'M6 2h9l5 5v15H6zM14 2v6h6',
    entities: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c0-4 4-6 8-6s8 2 8 6',
    graph: 'M5 5a2 2 0 1 0 0 .1M19 7a2 2 0 1 0 0 .1M12 19a2 2 0 1 0 0 .1M6 6l11 1M6 6l5 12M18 8l-5 10',
    behaviour: 'M3 17l5-6 4 3 5-8 4 5',
    anomaly: 'M12 3l10 18H2zM12 10v5M12 18v.1',
    timeline: 'M4 12h16M7 8v8M12 6v12M17 9v6',
    agents: 'M8 3h8v4H8zM5 9h14v12H5zM9 13h.1M15 13h.1M9 17h6',
    ldra: 'M5 3h14v18H5zM8 8h8M8 12h8M8 16h5',
    report: 'M6 2h12v20H6zM9 7h6M9 11h6M9 15h4',
    assistant: 'M4 4h16v12H9l-5 4zM8 9h8M8 12h5',
    audit: 'M12 2l8 4v6c0 5-4 9-8 10-4-1-8-5-8-10V6z',
    sun: 'M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM12 1v3M12 20v3M1 12h3M20 12h3',
    menu: 'M3 6h18M3 12h18M3 18h18',
};
export function icon(name, cls = 'nav-icon') {
    return s('svg', { class: cls, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.8,
        'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false' },
    s('path', { d: ICONS[name] || ICONS.dashboard }));
}
