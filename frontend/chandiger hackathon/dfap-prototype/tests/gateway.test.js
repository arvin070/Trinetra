// Integration tests for the Command Centre gateway against a fake TRINETRA API (standard library only).
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const { createGateway } = require('../gateway');

const FRONTEND = path.join(__dirname, '..', 'frontend', 'command-centre');
const LEGACY = path.join(__dirname, '..', 'frontend');

const SOCKETS = new Set();
function listen(server) {
    server.on('connection', (sock) => { SOCKETS.add(sock); sock.on('close', () => SOCKETS.delete(sock)); });
    return new Promise((r) => server.listen(0, '127.0.0.1', () => r(server.address().port)));
}
function shutdown(...servers) {
    for (const s of SOCKETS) s.destroy();
    for (const srv of servers) { srv.closeAllConnections && srv.closeAllConnections(); srv.close(); }
}
function get(port, p, headers = {}, method = 'GET', body) {
    return new Promise((resolve, reject) => {
        const req = http.request({ host: '127.0.0.1', port, path: p, method, headers, agent: false }, (res) => {
            const chunks = []; res.on('data', (c) => chunks.push(c));
            res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString() }));
        });
        req.on('error', reject); if (body) req.write(body); req.end();
    });
}

async function setup() {
    const seen = [];
    const upstream = http.createServer((req, res) => {
        const chunks = []; req.on('data', (c) => chunks.push(c));
        req.on('end', () => {
            seen.push({ url: req.url, method: req.method, headers: req.headers, body: Buffer.concat(chunks).toString() });
            res.writeHead(200, { 'Content-Type': 'application/json', 'Set-Cookie': 'tracking=1', 'X-Internal': 'secret',
                'X-Trinetra-Redaction': 'FULL', 'X-Document-State': 'APPROVED', 'X-Document-SHA256': 'abc123' });
            res.end(JSON.stringify({ ok: true }));
        });
    });
    upstream.on('upgrade', (req, socket) => {
        seen.push({ upgrade: req.url, headers: req.headers });
        socket.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n');
        socket.on('data', (d) => socket.write(d));   // echo frames back
    });
    const upPort = await listen(upstream);
    const gw = createGateway({ frontendDir: FRONTEND, legacyDir: LEGACY, upstream: `http://127.0.0.1:${upPort}` });
    const server = http.createServer((req, res) => gw.handle(req, res));
    server.on('upgrade', (req, socket, head) => gw.upgrade(req, socket, head));
    const port = await listen(server);
    return { port, seen, close: () => shutdown(server, upstream) };
}

test('serves the Command Centre with a strict CSP and the legacy UI under /legacy', async () => {
    const g = await setup();
    try {
        const index = await get(g.port, '/');
        assert.equal(index.status, 200);
        assert.match(index.body, /TRINETRA Investigation Command Centre/);
        const csp = index.headers['content-security-policy'];
        assert.match(csp, /default-src 'self'/); assert.match(csp, /script-src 'self'/); assert.match(csp, /frame-ancestors 'none'/);
        assert.equal(index.headers['x-content-type-options'], 'nosniff'); assert.equal(index.headers['x-frame-options'], 'DENY');
        const mod = await get(g.port, '/js/main.mjs');
        assert.equal(mod.status, 200); assert.match(mod.headers['content-type'], /javascript/);
        const legacy = await get(g.port, '/legacy/');
        assert.equal(legacy.status, 200); assert.match(legacy.body, /TRINETRA/);
        for (const bad of ['/../server.js', '/%2e%2e/server.js', '/js/..%2f..%2fgateway.js', '/legacy/..%2f..%2fgateway.js']) {
            const r = await get(g.port, bad);
            assert.ok([403, 404].includes(r.status), `${bad} -> ${r.status}`);
            assert.doesNotMatch(r.body, /createGateway/);
        }
        assert.equal((await get(g.port, '/missing.html')).status, 404);
    } finally { g.close(); }
});

test('proxies the API: forwards the bearer token, drops cookies, filters response headers', async () => {
    const g = await setup();
    try {
        const r = await get(g.port, '/api/trinetra/v1/me?x=1', { Authorization: 'Bearer abc', Cookie: 'session=steal', 'X-Forwarded-For': '1.2.3.4' });
        assert.equal(r.status, 200); assert.deepEqual(JSON.parse(r.body), { ok: true });
        const up = g.seen[0];
        assert.equal(up.url, '/api/trinetra/v1/me?x=1'); assert.equal(up.headers.authorization, 'Bearer abc');
        assert.equal(up.headers.cookie, undefined);
        // M15: the client-supplied X-Forwarded-For is replaced by the address the gateway observed (no spoofing)
        assert.notEqual(up.headers['x-forwarded-for'], '1.2.3.4');
        assert.match(up.headers['x-forwarded-for'], /^(::ffff:)?127\.0\.0\.1$|^::1$/);
        assert.equal(up.headers['x-forwarded-proto'], 'http');
        assert.equal(r.headers['set-cookie'], undefined); assert.equal(r.headers['x-internal'], undefined);
        assert.equal(r.headers['x-trinetra-redaction'], 'FULL'); assert.equal(r.headers['cache-control'], 'no-store');
        // M18: the LDRA export's approval state and digests reach the browser
        assert.equal(r.headers['x-document-state'], 'APPROVED'); assert.equal(r.headers['x-document-sha256'], 'abc123');
        const p = await get(g.port, '/api/trinetra/v1/cases', { 'Content-Type': 'application/json' }, 'POST', '{"title":"x"}');
        assert.equal(p.status, 200); assert.equal(g.seen[1].body, '{"title":"x"}');
        assert.equal((await get(g.port, '/anything', {}, 'POST')).status, 405);
    } finally { g.close(); }
});

test('reports an unreachable API as 502 without leaking details', async () => {
    const gw = createGateway({ frontendDir: FRONTEND, upstream: 'http://127.0.0.1:1' });
    const server = http.createServer((req, res) => gw.handle(req, res));
    const port = await listen(server);
    try {
        const r = await get(port, '/api/trinetra/v1/me');
        assert.equal(r.status, 502); assert.equal(JSON.parse(r.body).error, 'TRINETRA_API_UNAVAILABLE');
    } finally { shutdown(server); }
});

function rawUpgrade(port, p, origin) {
    return new Promise((resolve) => {
        const s = net.connect(port, '127.0.0.1', () => {
            s.write(`GET ${p} HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n` +
                `Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n${origin ? `Origin: ${origin}\r\n` : ''}\r\n`);
        });
        let buf = '';
        s.on('data', (d) => {
            buf += d.toString();
            if (buf.includes('\r\n\r\n') && !s.sentPing) {
                if (buf.startsWith('HTTP/1.1 101')) { s.sentPing = true; s.write('ping'); }
                else { resolve({ head: buf, s }); }
            } else if (s.sentPing && buf.includes('ping')) resolve({ head: buf, s });
        });
        s.on('close', () => resolve({ head: buf, s }));
    });
}

test('WebSocket: only the case stream, only same-origin, bytes piped both ways', async () => {
    const g = await setup();
    try {
        const ok = await rawUpgrade(g.port, '/api/trinetra/v1/cases/CASE-1/stream', `http://127.0.0.1:${g.port}`);
        assert.match(ok.head, /^HTTP\/1.1 101/); assert.match(ok.head, /ping/); ok.s.destroy();
        assert.equal(g.seen.find((x) => x.upgrade).upgrade, '/api/trinetra/v1/cases/CASE-1/stream');
        const other = await rawUpgrade(g.port, '/api/trinetra/v1/admin', `http://127.0.0.1:${g.port}`);
        assert.match(other.head, /^HTTP\/1.1 403/);
        const cross = await rawUpgrade(g.port, '/api/trinetra/v1/cases/CASE-1/stream', 'https://evil.example');
        assert.match(cross.head, /^HTTP\/1.1 403/);
        const traversal = await rawUpgrade(g.port, '/api/trinetra/v1/cases/../stream', `http://127.0.0.1:${g.port}`);
        assert.match(traversal.head, /^HTTP\/1.1 403/);
    } finally { g.close(); }
});
