// Pure formatting helpers (no DOM): unit-tested under Node.
const TONES = {
    ok: ['COMPLETED', 'VERIFIED', 'PROCESSED', 'APPROVED', 'FINALIZED', 'AVAILABLE', 'HEALTHY', 'ACTIVE', 'OBSERVED',
        'REFERENCES_VERIFIED', 'INGESTED', 'ACCEPTED', 'RESOLVED', 'FACT', 'CONSISTENT'],
    warn: ['PENDING', 'RUNNING', 'QUEUED', 'RETRYING', 'WAITING_FOR_APPROVAL', 'WAITING_FOR_DEPENDENCY', 'DRAFT',
        'UNDER_REVIEW', 'REVISION_REQUESTED', 'CANDIDATE', 'UNCERTAIN', 'APPROXIMATE', 'NOT_YET_VERIFIED', 'OPEN',
        'MEDIUM', 'NEEDS_MORE_REVIEW', 'PARTIALLY_PROCESSED', 'COMPLETED_WITH_REJECTIONS', 'DEGRADED', 'HYPOTHESIS',
        'ISSUED_MANUALLY', 'RESPONSE_RECEIVED'],
    bad: ['FAILED', 'BLOCKED', 'CANCELLED', 'REJECTED', 'CONTRADICTED', 'INTEGRITY_QUARANTINED', 'DISPOSED', 'HIGH',
        'UNHEALTHY', 'INVALID', 'CONFLICT', 'ARCHIVED', 'REJECTED_FALSE_POSITIVE', 'MISMATCH'],
    info: ['INFERRED', 'SKIPPED', 'LOW', 'CLOSED', 'PENDING_IMPLEMENTATION', 'METHOD', 'CONTEXT', 'SUMMARY'],
};
const TONE_OF = new Map(Object.entries(TONES).flatMap(([t, list]) => list.map((s) => [s, t])));

export function tone(status) { return TONE_OF.get(String(status || '').toUpperCase()) || 'plain'; }

export function humanize(code) {
    const s = String(code ?? '').replace(/_/g, ' ').toLowerCase();
    return s.charAt(0).toUpperCase() + s.slice(1);
}

export function num(n, digits = 0) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
    return Number(n).toLocaleString('en-GB', { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

export function bytes(n) {
    if (n === null || n === undefined) return '—';
    const units = ['B', 'KB', 'MB', 'GB'];
    let v = Number(n), i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
    return `${v.toFixed(i ? 1 : 0)} ${units[i]}`;
}

/** ISO timestamp -> "2026-10-12 08:00:00 UTC" (TRINETRA times are UTC; never silently converted). */
export function utc(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC').replace(/Z$/, ' UTC');
}

export function duration(seconds) {
    if (seconds === null || seconds === undefined) return '—';
    const s = Number(seconds);
    if (s < 1) return `${Math.round(s * 1000)} ms`;
    if (s < 60) return `${s.toFixed(1)} s`;
    const m = Math.floor(s / 60);
    return m < 60 ? `${m} min ${Math.round(s % 60)} s` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function shortHash(h, n = 12) { return h ? `${String(h).slice(0, n)}…` : '—'; }

export function page(items, pageIndex, size) {
    const total = items.length;
    const pages = Math.max(1, Math.ceil(total / size));
    const p = Math.min(Math.max(0, pageIndex), pages - 1);
    return { items: items.slice(p * size, p * size + size), page: p, pages, total };
}

/** Which rows a virtual list must render for a scroll position (with overscan). */
export function windowRange(scrollTop, viewport, rowHeight, count, overscan = 6) {
    const first = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan);
    const last = Math.min(count, Math.ceil((scrollTop + viewport) / rowHeight) + overscan);
    return { first, last, offset: first * rowHeight, height: count * rowHeight };
}

export function percent(part, whole) {
    if (!whole) return 0;
    return Math.round((100 * part) / whole);
}
