// Component tests for the Command Centre core modules (no DOM needed for these).
import test from 'node:test';
import assert from 'node:assert/strict';
import { tone, humanize, num, bytes, utc, duration, page, windowRange, shortHash } from '../frontend/command-centre/js/core/format.mjs';
import { createApi, ApiError, friendly, BASE } from '../frontend/command-centre/js/core/api.mjs';
import { CaseStream, backoff, parseSse } from '../frontend/command-centre/js/core/realtime.mjs';
import { layout, hitTest, filterGraph, EDGE_STYLE } from '../frontend/command-centre/js/core/graph.mjs';
import { safeUrl } from '../frontend/command-centre/js/core/dom.mjs';

test('status tones and formatting', () => {
    assert.equal(tone('COMPLETED'), 'ok'); assert.equal(tone('waiting_for_approval'), 'warn');
    assert.equal(tone('INTEGRITY_QUARANTINED'), 'bad'); assert.equal(tone('INFERRED'), 'info'); assert.equal(tone('???'), 'plain');
    assert.equal(humanize('FORENSIC_REPORTING'), 'Forensic reporting');
    assert.equal(num(1234567), '1,234,567'); assert.equal(num(null), '—');
    assert.equal(bytes(17816), '17.4 KB');
    assert.equal(utc('2026-10-12T08:00:00.123Z'), '2026-10-12 08:00:00 UTC');
    assert.equal(duration(0.25), '250 ms'); assert.equal(duration(75), '1 min 15 s');
    assert.equal(shortHash('abcdef0123456789abcdef', 6), 'abcdef…');
});

test('pagination and virtual window maths', () => {
    const items = Array.from({ length: 53 }, (_, i) => i);
    assert.deepEqual(page(items, 0, 25).items.length, 25);
    const last = page(items, 9, 25);
    assert.equal(last.page, 2); assert.deepEqual(last.items, [50, 51, 52]); assert.equal(last.pages, 3);
    const w = windowRange(4000, 480, 40, 10000, 6);
    assert.equal(w.first, 94); assert.equal(w.last, 118); assert.equal(w.height, 400000);
    assert.ok(w.last - w.first < 30, 'only a screenful of 10,000 rows is rendered');
});

function fakeFetch(handler) {
    const calls = [];
    const f = async (url, init) => {
        calls.push({ url, init });
        const { status = 200, body = {}, type = 'application/json' } = await handler(url, init);
        return { ok: status < 400, status, headers: { get: (k) => (k.toLowerCase() === 'content-type' ? type : null) },
            json: async () => body, text: async () => JSON.stringify(body) };
    };
    f.calls = calls;
    return f;
}

test('API client: bearer header, no token in URL, dedupe and cache, writes invalidate', async () => {
    const f = fakeFetch(async () => ({ body: { ok: true } }));
    const api = createApi({ fetchImpl: f, token: () => 'secret-token' });
    const [a, b] = await Promise.all([api.get('/me'), api.get('/me')]);
    assert.deepEqual(a, b); assert.equal(f.calls.length, 1, 'concurrent identical GETs share one request');
    await api.get('/me'); assert.equal(f.calls.length, 1, 'cached');
    assert.equal(f.calls[0].url, `${BASE}/me`);
    assert.ok(!f.calls[0].url.includes('secret'));
    assert.equal(f.calls[0].init.headers.Authorization, 'Bearer secret-token');
    assert.equal(f.calls[0].init.credentials, 'omit');
    await api.post('/cases', { title: 'x' });
    assert.equal(f.calls[1].init.headers['Content-Type'], 'application/json');
    await api.get('/me'); assert.equal(f.calls.length, 3, 'a write clears the cache');
    await api.get('/cases/X/timeline', { query: { domain: 'CDR', start: '', limit: 10 } });
    assert.equal(f.calls[3].url, `${BASE}/cases/X/timeline?domain=CDR&limit=10`);
});

test('API client: errors, 401 callback and friendly messages', async () => {
    let unauthorized = 0;
    const f = fakeFetch(async (url) => (url.endsWith('/forbidden') ? { status: 403, body: { error: 'ACCESS_DENIED' } } :
        { status: 401, body: { error: 'AUTHENTICATION_REQUIRED' } }));
    const api = createApi({ fetchImpl: f, token: () => 't', onUnauthorized: () => { unauthorized += 1; } });
    await assert.rejects(api.get('/forbidden'), (e) => e instanceof ApiError && e.status === 403 && e.code === 'ACCESS_DENIED');
    await assert.rejects(api.get('/me'), (e) => e.status === 401);
    assert.equal(unauthorized, 1);
    assert.match(friendly(new ApiError(403, {})), /not authorized/);
    assert.match(friendly(new Error('network')), /could not be reached/);
});

class FakeSocket {
    static instances = [];
    constructor(url) { this.url = url; this.sent = []; FakeSocket.instances.push(this); }
    send(m) { this.sent.push(JSON.parse(m)); }
    close() {}
    open() { this.onopen(); }
    msg(obj) { this.onmessage({ data: JSON.stringify(obj) }); }
    drop(code = 1006) { this.onclose({ code }); }
}

test('real-time stream: auth first, resume from last sequence after reconnect, stop on access denial', () => {
    FakeSocket.instances = [];
    const events = []; const states = []; const timers = [];
    const s = new CaseStream({ caseId: 'CASE-1', token: () => 'tok', onEvent: (e) => events.push(e.seq), onState: (x) => states.push(x),
        WebSocketImpl: FakeSocket, location: { protocol: 'http:', host: 'localhost:3000' },
        schedule: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, cancel: () => {} });
    s.open();
    const ws = FakeSocket.instances[0];
    assert.equal(ws.url, 'ws://localhost:3000/api/trinetra/v1/cases/CASE-1/stream');
    ws.open();
    assert.deepEqual(ws.sent[0], { type: 'auth', token: 'tok', after: 0 });
    ws.msg({ type: 'subscribed', case_id: 'CASE-1' });
    ws.msg({ type: 'event', event: { seq: 4 } }); ws.msg({ type: 'event', event: { seq: 5 } }); ws.msg({ type: 'event', event: { seq: 5 } });
    assert.deepEqual(events, [4, 5], 'duplicates are ignored');
    ws.drop();
    assert.equal(states.at(-1), 'offline'); assert.equal(timers[0].ms, 1000);
    timers[0].fn();
    const ws2 = FakeSocket.instances[1]; ws2.open();
    assert.deepEqual(ws2.sent[0], { type: 'auth', token: 'tok', after: 5 }, 'resumes after the last event');
    ws2.drop(4403);
    assert.equal(states.at(-1), 'denied'); assert.equal(timers.length, 1, 'no retry after access denial');
    assert.equal(backoff(0), 1000); assert.equal(backoff(3), 8000); assert.equal(backoff(20), 30000);
});

test('graph layout is deterministic, filters keep context, hit testing finds nodes', () => {
    const nodes = Array.from({ length: 40 }, (_, i) => ({ id: `N${i}`, label: `node ${i}`, type: i % 2 ? 'PHONE' : 'PERSON' }));
    const edges = nodes.slice(1).map((n, i) => ({ source: nodes[i].id, target: n.id, status: i % 5 ? 'OBSERVED' : 'INFERRED' }));
    const a = layout(nodes, edges, { iterations: 50 }); const b = layout(nodes, edges, { iterations: 50 });
    assert.deepEqual([...a.entries()].map(([k, p]) => [k, p.x.toFixed(6)]), [...b.entries()].map(([k, p]) => [k, p.x.toFixed(6)]));
    const p = a.get('N7');
    assert.equal(hitTest(a, p.x + 2, p.y, 5), 'N7');
    const onlyObserved = filterGraph(nodes, edges, { statuses: new Set(['OBSERVED']) });
    assert.ok(onlyObserved.edges.every((e) => e.status === 'OBSERVED'));
    const found = filterGraph(nodes, edges, { query: 'node 7' });
    assert.ok(found.nodes.some((n) => n.id === 'N7') && found.nodes.some((n) => n.id === 'N6'), 'neighbours kept');
    assert.ok(EDGE_STYLE.INFERRED.dash.length && !EDGE_STYLE.OBSERVED.dash.length, 'inferred is drawn differently');
    const big = Array.from({ length: 1500 }, (_, i) => ({ id: `B${i}`, label: `${i}`, type: 'PHONE' }));
    const t = Date.now(); layout(big, big.slice(1).map((n, i) => ({ source: big[i].id, target: n.id, status: 'OBSERVED' })), { iterations: 40 });
    assert.ok(Date.now() - t < 5000, 'large graphs lay out in seconds');
});

test('URLs from data cannot carry script', () => {
    assert.equal(safeUrl('javascript:alert(1)'), '#'); assert.equal(safeUrl(' JaVaScRiPt:x'), '#');
    assert.equal(safeUrl('data:text/html,x'), '#'); assert.equal(safeUrl('//evil.example/x'), '#');
    assert.equal(safeUrl('#/reports'), '#/reports'); assert.equal(safeUrl('/img/trinetra.svg'), '/img/trinetra.svg');
    assert.equal(safeUrl('https://example.test/a'), 'https://example.test/a');
});

test('server-sent events parser handles partial chunks, comments and multi-line data', () => {
    const a = parseSse('event: subscribed\ndata: {"case_id":"C"}\n\n: keep-alive\n\nid: 7\nevent: event\ndata: {"seq":');
    assert.deepEqual(a.frames, [{ event: 'subscribed', data: '{"case_id":"C"}' }]);
    const b = parseSse(a.rest + '7}\n\n');
    assert.deepEqual(b.frames, [{ event: 'event', data: '{"seq":7}', id: '7' }]);
    assert.equal(b.rest, '');
});

test('real-time stream falls back to server-sent events when the WebSocket cannot be established', async () => {
    FakeSocket.instances = [];
    const events = []; const states = []; const timers = []; const fetches = [];
    const chunks = ['event: subscribed\ndata: {}\n\n', 'event: event\ndata: {"seq": 9}\n\n', 'event: error\ndata: {"error":"ACCESS_DENIED"}\n\n'];
    const fetchImpl = async (url, init) => {
        fetches.push({ url, init });
        let i = 0;
        return { ok: true, status: 200, body: { getReader: () => ({ read: async () => (i < chunks.length ?
            { value: new TextEncoder().encode(chunks[i++]), done: false } : { done: true }) }) } };
    };
    const s = new CaseStream({ caseId: 'CASE-1', token: () => 'tok', onEvent: (e) => events.push(e.seq), onState: (x) => states.push(x),
        WebSocketImpl: FakeSocket, fetchImpl, location: { protocol: 'http:', host: 'h' },
        schedule: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, cancel: () => {} });
    s.open();
    FakeSocket.instances[0].drop();            // never subscribed: first failure, retried
    timers[0].fn();
    FakeSocket.instances[1].drop();            // second failure: switch to server-sent events
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(fetches.length, 1);
    assert.equal(fetches[0].url, '/api/trinetra/v1/cases/CASE-1/events/live?after=0');
    assert.equal(fetches[0].init.headers.Authorization, 'Bearer tok');
    assert.ok(!fetches[0].url.includes('tok'), 'the token is not in the URL');
    assert.deepEqual(events, [9]);
    assert.ok(states.includes('live') && states.at(-1) === 'denied');
});

test('assistant answer stream: frames split across chunks are reassembled in order', async () => {
    const { readStream } = await import('../frontend/command-centre/js/pages/assistant.mjs');
    const enc = new TextEncoder();
    const chunks = ['event: RECEIVED\ndata: {"chars":5}\n\nevent: TOOL_STA', 'RTED\ndata: {"tool":"conflicts"}\n\n',
        'event: answer\ndata: {"answer_id":"ANS-1","claims":[]}\n\n'];
    let i = 0;
    const res = { body: { getReader: () => ({ read: async () => (i < chunks.length ? { value: enc.encode(chunks[i++]), done: false } : { done: true }) }) } };
    const seen = [];
    await readStream(res, (event, data) => seen.push([event, data]));
    assert.deepEqual(seen.map((s) => s[0]), ['RECEIVED', 'TOOL_STARTED', 'answer']);
    assert.equal(seen[1][1].tool, 'conflicts');
    assert.equal(seen[2][1].answer_id, 'ANS-1');
});
