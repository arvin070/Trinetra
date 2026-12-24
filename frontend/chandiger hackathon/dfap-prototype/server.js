const express = require('express');
const http = require('http');
const path = require('path');
const setupSockets = require('./middleware/socketHandler');
const { createGateway } = require('./gateway');

const app = express();
app.disable('x-powered-by');

// TRINETRA Investigation Command Centre (Module 13) at /, the legacy DFAP UI at /legacy/, and
// /api/trinetra/* forwarded to the TRINETRA API. The gateway is same-origin only (no CORS).
const gateway = createGateway({
    frontendDir: path.join(__dirname, 'frontend', 'command-centre'),
    legacyDir: path.join(__dirname, 'frontend'),
    upstream: process.env.TRINETRA_API_URL,
});
app.use((req, res, next) => gateway.handle(req, res, next));

const server = http.createServer(app);
server.on('upgrade', (req, socket, head) => {
    if (req.url.startsWith('/api/trinetra/')) gateway.upgrade(req, socket, head);
});

// Legacy Socket.IO telemetry (synthetic demo only, see backend/cloudDataService.js)
setupSockets(server);

const PORT = process.env.PORT || 3000;
server.listen(PORT, '127.0.0.1', () => {
    console.log(`[!] TRINETRA Command Centre on http://localhost:${PORT} (API: ${gateway.target.origin})`);
});
