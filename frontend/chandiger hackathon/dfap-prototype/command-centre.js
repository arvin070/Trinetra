'use strict';
// Dependency-free launcher for the TRINETRA Command Centre (Node standard library only).
// Same gateway as server.js, without the legacy Socket.IO telemetry.
const http = require('node:http');
const path = require('node:path');
const { createGateway } = require('./gateway');

const gateway = createGateway({
    frontendDir: path.join(__dirname, 'frontend', 'command-centre'),
    // M17: deployments without the legacy DFAP API set TRINETRA_LEGACY_UI=off so /legacy/ is not served
    legacyDir: process.env.TRINETRA_LEGACY_UI === 'off' ? null : path.join(__dirname, 'frontend'),
    upstream: process.env.TRINETRA_API_URL,
});
// M15: HTTPS when TRINETRA_TLS_CERT and TRINETRA_TLS_KEY name PEM files (recommended beyond localhost).
const fs = require('node:fs');
const tls = process.env.TRINETRA_TLS_CERT && process.env.TRINETRA_TLS_KEY
    ? { cert: fs.readFileSync(process.env.TRINETRA_TLS_CERT), key: fs.readFileSync(process.env.TRINETRA_TLS_KEY),
        minVersion: 'TLSv1.2' } : null;
const server = tls ? require('node:https').createServer(tls, (req, res) => gateway.handle(req, res))
    : http.createServer((req, res) => gateway.handle(req, res));
server.on('upgrade', (req, socket, head) => gateway.upgrade(req, socket, head));
const PORT = Number(process.env.PORT || 3000);
server.listen(PORT, process.env.TRINETRA_GATEWAY_HOST || '127.0.0.1', () => {
    console.log(`[!] TRINETRA Command Centre on ${tls ? 'https' : 'http'}://localhost:${PORT} (API: ${gateway.target.origin})`);
});
