'use strict';
// Dependency-free launcher for the TRINETRA Command Centre (Node standard library only).
// Same gateway as server.js, without the legacy Socket.IO telemetry.
const http = require('node:http');
const path = require('node:path');
const { createGateway } = require('./gateway');

const gateway = createGateway({
    frontendDir: path.join(__dirname, 'frontend', 'command-centre'),
    legacyDir: path.join(__dirname, 'frontend'),
    upstream: process.env.TRINETRA_API_URL,
});
const server = http.createServer((req, res) => gateway.handle(req, res));
server.on('upgrade', (req, socket, head) => gateway.upgrade(req, socket, head));
const PORT = Number(process.env.PORT || 3000);
server.listen(PORT, '127.0.0.1', () => {
    console.log(`[!] TRINETRA Command Centre on http://localhost:${PORT} (API: ${gateway.target.origin})`);
});
