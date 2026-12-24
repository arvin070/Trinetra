// Case-scoped real-time events. Preferred transport: the existing TRINETRA WebSocket stream (Module 04),
// /api/trinetra/v1/cases/{case}/stream, authenticated by its first message. Fallback when the WebSocket cannot
// be established (for example an ASGI server without WebSocket support): the same events as server-sent events
// over HTTP, /api/trinetra/v1/cases/{case}/events/live, authenticated with the Authorization header.
// Either way the API authorizes the subscription for that one case and re-checks membership every few
// seconds. The client keeps the last sequence number and resumes from it after any reconnect, so no event is
// lost; access denial stops retrying.
export function backoff(attempt, { base = 1000, max = 30000, jitter = 0 } = {}) {
    const d = Math.min(max, base * 2 ** Math.max(0, attempt));
    return Math.round(d + jitter * d);
}

/** Parse a chunk of a text/event-stream; returns complete frames and the unparsed remainder. */
export function parseSse(buffer) {
    const frames = [];
    const parts = buffer.split(/\r?\n\r?\n/);
    const rest = parts.pop();
    for (const part of parts) {
        const frame = { event: 'message', data: '' };
        for (const line of part.split(/\r?\n/)) {
            if (!line || line.startsWith(':')) continue;
            const i = line.indexOf(':');
            const k = i < 0 ? line : line.slice(0, i);
            const v = i < 0 ? '' : line.slice(i + 1).replace(/^ /, '');
            if (k === 'data') frame.data += (frame.data ? '\n' : '') + v;
            else if (k === 'event') frame.event = v;
            else if (k === 'id') frame.id = v;
        }
        if (frame.data || frame.event !== 'message') frames.push(frame);
    }
    return { frames, rest };
}

export class CaseStream {
    constructor({ caseId, token, onEvent, onState = () => {}, WebSocketImpl = globalThis.WebSocket,
        fetchImpl = (...a) => globalThis.fetch(...a), location = globalThis.location, transport = 'auto',
        schedule = (fn, ms) => setTimeout(fn, ms), cancel = (id) => clearTimeout(id) }) {
        Object.assign(this, { caseId, token, onEvent, onState, WebSocketImpl, fetchImpl, location, transport, schedule, cancel });
        this.after = 0; this.attempt = 0; this.closed = false; this.timer = null; this.ws = null; this.abort = null;
        this.wsFailures = 0; this.mode = transport === 'sse' ? 'sse' : 'ws';
    }

    url() {
        const proto = this.location.protocol === 'https:' ? 'wss:' : 'ws:';
        return `${proto}//${this.location.host}/api/trinetra/v1/cases/${encodeURIComponent(this.caseId)}/stream`;
    }

    sseUrl() { return `/api/trinetra/v1/cases/${encodeURIComponent(this.caseId)}/events/live?after=${this.after}`; }

    open() {
        if (this.closed) return;
        this.onState(this.attempt ? 'reconnecting' : 'connecting');
        if (this.mode === 'sse') { this.openSse(); return; }
        let subscribed = false;
        const ws = new this.WebSocketImpl(this.url());
        this.ws = ws;
        ws.onopen = () => ws.send(JSON.stringify({ type: 'auth', token: this.token(), after: this.after }));
        ws.onmessage = (m) => {
            let msg; try { msg = JSON.parse(m.data); } catch { return; }
            if (msg.type === 'subscribed') { subscribed = true; this.attempt = 0; this.wsFailures = 0; this.onState('live'); }
            else if (msg.type === 'event') this.deliver(msg.event);
            else if (msg.type === 'error') this.denied = true;
        };
        ws.onclose = (e) => {
            if (this.closed) return;
            if (e.code === 4403 || this.denied) { this.onState('denied'); return; }
            if (!subscribed && this.transport === 'auto' && ++this.wsFailures >= 2) { this.mode = 'sse'; this.attempt = 0; this.open(); return; }
            this.retry();
        };
        ws.onerror = () => {};
    }

    async openSse() {
        const ctrl = new AbortController();
        this.abort = ctrl;
        try {
            const res = await this.fetchImpl(this.sseUrl(), { headers: { Authorization: `Bearer ${this.token()}`, Accept: 'text/event-stream' },
                signal: ctrl.signal, credentials: 'omit', cache: 'no-store' });
            if (res.status === 401 || res.status === 403) { this.onState('denied'); return; }
            if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);
            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            for (;;) {
                const { value, done } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });
                const { frames, rest } = parseSse(buffer);
                buffer = rest;
                for (const f of frames) {
                    if (f.event === 'subscribed') { this.attempt = 0; this.onState('live'); }
                    else if (f.event === 'error') { this.onState('denied'); this.closed = true; ctrl.abort(); return; }
                    else if (f.event === 'event') { try { this.deliver(JSON.parse(f.data)); } catch { /* ignore a bad frame */ } }
                }
            }
        } catch (err) {
            if (this.closed) return;
        }
        if (!this.closed) this.retry();
    }

    deliver(event) {
        if (event && event.seq > this.after) { this.after = event.seq; this.onEvent(event); }
    }

    retry() {
        this.onState('offline');
        const wait = backoff(this.attempt++);
        this.timer = this.schedule(() => this.open(), wait);
    }

    close() {
        this.closed = true;
        if (this.timer) this.cancel(this.timer);
        if (this.ws) try { this.ws.close(1000); } catch { /* ignore */ }
        if (this.abort) this.abort.abort();
        this.onState('closed');
    }
}
