// TRINETRA API client. Same origin only (the gateway forwards /api/trinetra/*). The bearer token is sent
// in the Authorization header and never in a URL. GET responses are cached briefly and concurrent identical
// GETs share one request, so pages do not repeat calls; any write clears the cache.
export const BASE = '/api/trinetra/v1';

export class ApiError extends Error {
    constructor(status, body) {
        const msg = (body && (body.detail || body.message || body.error)) || `HTTP ${status}`;
        super(typeof msg === 'string' ? msg : JSON.stringify(msg));
        this.status = status;
        this.code = body && body.error;
        this.errorId = body && body.error_id;
    }
}

export function friendly(err) {
    if (!(err instanceof ApiError)) return 'The TRINETRA API could not be reached.';
    const map = { 401: 'Your session is not valid. Sign in again.', 403: 'You are not authorized for this action.',
        404: 'Not found (or not in this case).', 409: 'The record changed or the action is not allowed in its current state.',
        422: 'The request was not valid.', 429: 'Too many requests; wait a moment.', 502: 'The TRINETRA API is unavailable.',
        503: 'The service is temporarily unavailable.' };
    const base = map[err.status] || `Request failed (${err.status}).`;
    return err.status === 409 || err.status === 422 ? `${base} ${err.message}` : base;
}

export function createApi({ fetchImpl = (...a) => fetch(...a), token = () => null, ttlMs = 15000,
    onUnauthorized = () => {} } = {}) {
    const cache = new Map(); const inflight = new Map();
    let calls = 0;

    async function request(method, path, { body, raw, headers = {}, signal, query } = {}) {
        const qs = query ? '?' + new URLSearchParams(Object.entries(query).filter(([, v]) => v !== undefined &&
            v !== null && v !== '').map(([k, v]) => [k, String(v)])).toString() : '';
        const url = `${BASE}${path}${qs === '?' ? '' : qs}`;
        const h = { Accept: 'application/json', ...headers };
        const t = token();
        if (t) h.Authorization = `Bearer ${t}`;
        let payload;
        if (raw !== undefined) { payload = raw; h['Content-Type'] = h['Content-Type'] || 'application/octet-stream'; }
        else if (body !== undefined) { payload = JSON.stringify(body); h['Content-Type'] = 'application/json'; }
        calls += 1;
        const res = await fetchImpl(url, { method, headers: h, body: payload, signal, credentials: 'omit',
            cache: 'no-store' });
        const type = res.headers.get('content-type') || '';
        if (!res.ok) {
            let b = null;
            try { b = type.includes('json') ? await res.json() : { error: await res.text() }; } catch { b = null; }
            if (res.status === 401) onUnauthorized();
            throw new ApiError(res.status, b);
        }
        if (method !== 'GET') cache.clear();
        if (type.includes('json')) return res.json();
        return res;
    }

    function get(path, opts = {}) {
        const key = path + JSON.stringify(opts.query || {});
        const hit = cache.get(key);
        if (!opts.fresh && hit && Date.now() - hit.at < ttlMs) return Promise.resolve(hit.value);
        if (inflight.has(key)) return inflight.get(key);
        const p = request('GET', path, opts).then((value) => { cache.set(key, { at: Date.now(), value }); return value; })
            .finally(() => inflight.delete(key));
        inflight.set(key, p);
        return p;
    }

    return {
        get,
        post: (path, body, opts = {}) => request('POST', path, { ...opts, body }),
        upload: (path, file, query) => request('POST', path, { raw: file, query }),
        del: (path, opts = {}) => request('DELETE', path, opts),
        download: (path, query) => request('GET', path, { query, headers: { Accept: '*/*' } }),
        invalidate: () => cache.clear(),
        stats: () => ({ calls, cached: cache.size }),
    };
}
