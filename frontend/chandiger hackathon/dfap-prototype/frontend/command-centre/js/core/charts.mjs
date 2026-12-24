// Small accessible SVG charts: every chart has a title and a text alternative (role="img" + aria-label),
// and values are printed, so colour is never the only carrier of meaning.
import { s } from './dom.mjs';

export function bars(data, { title, width = 560, rowH = 24, valueLabel = (v) => String(v), colour = 'var(--c-accent)' } = {}) {
    const max = Math.max(1, ...data.map((d) => d.value));
    const height = Math.max(rowH, data.length * rowH) + 8;
    const labelW = 170;
    const svg = s('svg', { class: 'chart', viewBox: `0 0 ${width} ${height}`, role: 'img',
        'aria-label': `${title}: ${data.map((d) => `${d.label} ${valueLabel(d.value)}`).join('; ')}` }, s('title', {}, title));
    data.forEach((d, i) => {
        const y = 4 + i * rowH;
        const w = ((width - labelW - 70) * d.value) / max;
        svg.append(s('text', { x: 0, y: y + rowH * 0.65 }, String(d.label).slice(0, 26)),
            s('rect', { x: labelW, y: y + 4, width: Math.max(1, w), height: rowH - 8, rx: 3, fill: d.colour || colour }),
            s('text', { x: labelW + w + 6, y: y + rowH * 0.65 }, valueLabel(d.value)));
    });
    return svg;
}

export function hours(hist, { title = 'Activity by UTC hour', width = 560, height = 150 } = {}) {
    const max = Math.max(1, ...hist);
    const bw = (width - 30) / 24;
    const svg = s('svg', { class: 'chart', viewBox: `0 0 ${width} ${height}`, role: 'img',
        'aria-label': `${title}: ${hist.map((v, i) => `${i}h ${v}`).join(', ')}` }, s('title', {}, title));
    hist.forEach((v, i) => {
        const hgt = ((height - 30) * v) / max;
        svg.append(s('rect', { x: 20 + i * bw + 1, y: height - 20 - hgt, width: bw - 2, height: Math.max(0, hgt),
            fill: 'var(--c-accent)', rx: 2 }));
        if (i % 3 === 0) svg.append(s('text', { x: 20 + i * bw, y: height - 6 }, `${i}`));
    });
    svg.append(s('line', { class: 'axis', x1: 20, x2: width, y1: height - 20, y2: height - 20, stroke: 'currentColor' }));
    return svg;
}

const DOMAIN = { CDR: '#2e86ab', IPDR: '#d08c2a', FINANCIAL: '#3c9d5d', SOCIAL: '#7b4fa0', EMAIL: '#b84a62' };

/** Events per day stacked by domain; approximate-time and conflict markers. */
export function daily(days, { title = 'Events per UTC day', width = 760, height = 200 } = {}) {
    const domains = [...new Set(days.flatMap((d) => Object.keys(d.counts)))].sort();
    const max = Math.max(1, ...days.map((d) => Object.values(d.counts).reduce((a, b) => a + b, 0)));
    const bw = (width - 40) / Math.max(1, days.length);
    const svg = s('svg', { class: 'chart', viewBox: `0 0 ${width} ${height + 26}`, role: 'img',
        'aria-label': `${title}: ${days.map((d) => `${d.day} ${Object.values(d.counts).reduce((a, b) => a + b, 0)}`).join(', ')}` },
    s('title', {}, title));
    days.forEach((d, i) => {
        let y = height - 20;
        for (const dom of domains) {
            const n = d.counts[dom] || 0;
            if (!n) continue;
            const hgt = ((height - 40) * n) / max;
            y -= hgt;
            svg.append(s('rect', { x: 30 + i * bw + 1, y, width: Math.max(1, bw - 2), height: hgt, fill: DOMAIN[dom] || '#888' },
                s('title', {}, `${d.day} ${dom}: ${n}`)));
        }
        if (d.conflict) svg.append(s('circle', { cx: 30 + i * bw + bw / 2, cy: y - 7, r: 3.5, fill: 'var(--c-bad)' }, s('title', {}, 'Conflicting timestamps')));
        if (d.approximate) svg.append(s('rect', { x: 30 + i * bw + 1, y: y - 3, width: Math.max(1, bw - 2), height: 2, fill: 'var(--c-candidate)' }));
        if (days.length <= 31 || i % Math.ceil(days.length / 15) === 0) svg.append(s('text', { x: 30 + i * bw, y: height - 6 }, d.day.slice(5)));
    });
    let lx = 30;
    for (const dom of domains) {
        svg.append(s('rect', { x: lx, y: height + 8, width: 10, height: 10, fill: DOMAIN[dom] || '#888' }), s('text', { x: lx + 14, y: height + 17 }, dom));
        lx += 90;
    }
    svg.append(s('circle', { cx: lx + 5, cy: height + 13, r: 4, fill: 'var(--c-bad)' }), s('text', { x: lx + 14, y: height + 17 }, 'conflict'));
    svg.append(s('rect', { x: lx + 80, y: height + 12, width: 12, height: 2, fill: 'var(--c-candidate)' }), s('text', { x: lx + 96, y: height + 17 }, 'approximate time'));
    return svg;
}
