'use strict';
/**
 * TRINETRA Command Centre gateway (program Module 13).
 *
 * One origin for the browser: it serves the Command Centre (/) and the legacy DFAP UI (/legacy/), and
 * forwards /api/trinetra/* to the TRINETRA API (FastAPI) - HTTP requests and the case event WebSocket
 * (/api/trinetra/v1/cases/{case}/stream, the Module 04 stream, which authenticates and scopes every
 * subscription to one case). The gateway holds no credentials and makes no authorization decision: the
 * browser's bearer token is forwarded and the TRINETRA API decides.
 *
 * Built on Node's standard library only. Express (server.js) mounts the same handlers.
 */
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const { URL } = require('node:url');

const MIME = {
    '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json',
    '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.ico': 'image/x-icon',
    '.woff2': 'font/woff2', '.txt': 'text/plain; charset=utf-8',
};
// Request headers forwarded upstream; cookies and hop-by-hop headers are never forwarded.
const FORWARD = ['authorization', 'content-type', 'content-length', 'accept', 'accept-encoding', 'x-request-id'];
// Response headers passed back to the browser.
const PASS_BACK = ['content-type', 'content-length', 'content-disposition', 'cache-control', 'www-authenticate',
    'retry-after', 'content-encoding', 'vary', 'x-trinetra-product', 'x-trinetra-report-state', 'x-trinetra-redaction',
    'x-trinetra-document-sha256', 'x-trinetra-file-sha256', 'x-content-type-options',
    // M18: legal-request exports carry their approval state and integrity digests
    'x-document-state', 'x-request-version', 'x-document-sha256', 'x-content-sha256'];
const STREAM = /^\/api\/trinetra\/v1\/cases\/[A-Za-z0-9][A-Za-z0-9_-]{0,127}\/stream$/;

function securityHeaders(res, { html = false } = {}) {
    res.setHeader('X-Content-Type-Options', 'nosniff');
    if (res.socket && res.socket.encrypted) res.setHeader('Strict-Transport-Security', 'max-age=31536000; includeSubDomains');
    res.setHeader('Referrer-Policy', 'no-referrer');
    res.setHeader('X-Frame-Options', 'DENY');
    res.setHeader('Cross-Origin-Opener-Policy', 'same-origin');
    res.setHeader('Permissions-Policy', 'camera=(), microphone=(), geolocation=()');
    if (html) {
        res.setHeader('Content-Security-Policy', [
            "default-src 'self'", "script-src 'self'", "style-src 'self'", "img-src 'self' data: blob:",
            "connect-src 'self'", "font-src 'self'", "object-src 'none'", "base-uri 'none'",
            "frame-ancestors 'none'", "form-action 'self'",
        ].join('; '));
    }
}

function createGateway({ frontendDir, legacyDir, upstream, timeoutMs = 120000 } = {}) {
    const target = new URL(upstream || process.env.TRINETRA_API_URL || 'http://127.0.0.1:8100');
    const roots = { app: path.resolve(frontendDir), legacy: legacyDir ? path.resolve(legacyDir) : null };

    function sendJson(res, status, body) {
        securityHeaders(res);
        res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify(body));
    }

    function serveStatic(req, res, root, rel) {
        let decoded;
        try { decoded = decodeURIComponent(rel); } catch { return sendJson(res, 400, { error: 'BAD_PATH' }); }
        if (decoded.includes('\0')) return sendJson(res, 400, { error: 'BAD_PATH' });
        const file = path.resolve(root, '.' + path.posix.normalize('/' + decoded));
        if (file !== root && !file.startsWith(root + path.sep)) return sendJson(res, 403, { error: 'FORBIDDEN' });
        let target = file;
        try {
            if (fs.statSync(target).isDirectory()) target = path.join(target, 'index.html');
        } catch { return sendJson(res, 404, { error: 'NOT_FOUND' }); }
        fs.readFile(target, (err, data) => {
            if (err) return sendJson(res, 404, { error: 'NOT_FOUND' });
            const ext = path.extname(target).toLowerCase();
            securityHeaders(res, { html: ext === '.html' && root === roots.app });
            // pages, scripts and styles revalidate on every load so a deployment takes effect at once
            const code = ['.html', '.js', '.mjs', '.css'].includes(ext);
            res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream',
                'Cache-Control': code ? 'no-cache' : 'public, max-age=3600' });
            res.end(req.method === 'HEAD' ? undefined : data);
        });
    }

    function proxy(req, res) {
        const headers = { host: target.host };
        for (const h of FORWARD) if (req.headers[h] !== undefined) headers[h] = req.headers[h];
        // M15: the API sees the real client (for sign-in throttling) and the original scheme. Values supplied by
        // the browser are replaced, never appended, so a client cannot spoof them through the gateway.
        const observed = (req.socket && req.socket.remoteAddress) || 'unknown';
        const viaProxy = process.env.TRINETRA_GATEWAY_TRUST_PROXY === 'true';   // M17: a TLS proxy you control in front
        const fwd = viaProxy && req.headers['x-forwarded-for'] ? String(req.headers['x-forwarded-for']).split(',')[0].trim() : '';
        headers['x-forwarded-for'] = (fwd || observed).slice(0, 64);
        headers['x-forwarded-proto'] = viaProxy && req.headers['x-forwarded-proto'] === 'https' ? 'https'
            : (req.socket && req.socket.encrypted ? 'https' : 'http');
        const transport = target.protocol === 'https:' ? https : http;
        const upstreamReq = transport.request({
            hostname: target.hostname, port: target.port || (target.protocol === 'https:' ? 443 : 80), method: req.method,
            path: req.url, headers, timeout: timeoutMs,
        }, (up) => {
            securityHeaders(res);
            const out = {};
            for (const h of PASS_BACK) if (up.headers[h] !== undefined) out[h] = up.headers[h];
            if (!out['cache-control']) out['cache-control'] = 'no-store';
            res.writeHead(up.statusCode || 502, out);
            up.pipe(res);
        });
        upstreamReq.on('timeout', () => upstreamReq.destroy(new Error('timeout')));
        upstreamReq.on('error', () => {
            if (!res.headersSent) sendJson(res, 502, { error: 'TRINETRA_API_UNAVAILABLE',
                message: 'The TRINETRA API is not reachable.' });
            else res.destroy();
        });
        req.pipe(upstreamReq);
    }

    function handle(req, res, next) {
        const url = new URL(req.url, 'http://gateway.local');
        if (url.pathname.startsWith('/api/trinetra/')) return proxy(req, res);
        if (req.method !== 'GET' && req.method !== 'HEAD') {
            return next ? next() : sendJson(res, 405, { error: 'METHOD_NOT_ALLOWED' });
        }
        if (url.pathname === '/legacy' || url.pathname.startsWith('/legacy/')) {
            if (!roots.legacy) return sendJson(res, 404, { error: 'NOT_FOUND' });
            return serveStatic(req, res, roots.legacy, url.pathname.slice('/legacy'.length) || '/');
        }
        if (url.pathname === '/healthz') return sendJson(res, 200, { status: 'ok', upstream: target.origin });
        return serveStatic(req, res, roots.app, url.pathname);
    }

    /** WebSocket upgrade: only the case event stream, only from this origin; bytes are piped as-is. */
    function upgrade(req, socket, head) {
        const url = new URL(req.url, 'http://gateway.local');
        const origin = req.headers.origin;
        const host = req.headers.host;
        if (!STREAM.test(url.pathname) || (origin && host && new URL(origin).host !== host)) {
            socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n');
            return;
        }
        const up = net.connect(Number(target.port || 80), target.hostname, () => {
            const lines = [`GET ${url.pathname} HTTP/1.1`, `Host: ${target.host}`, 'Upgrade: websocket',
                'Connection: Upgrade'];
            for (const h of ['sec-websocket-key', 'sec-websocket-version', 'sec-websocket-protocol',
                'sec-websocket-extensions']) {
                if (req.headers[h]) lines.push(`${h}: ${req.headers[h]}`);
            }
            up.write(lines.join('\r\n') + '\r\n\r\n');
            if (head && head.length) up.write(head);
            up.pipe(socket);
            socket.pipe(up);
        });
        const close = () => { socket.destroy(); up.destroy(); };
        up.on('error', () => {
            if (socket.writable) socket.end('HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n');
            close();
        });
        socket.on('error', close);
        up.setTimeout(0);
    }

    return { handle, upgrade, target };
}

module.exports = { createGateway, securityHeaders, STREAM };
