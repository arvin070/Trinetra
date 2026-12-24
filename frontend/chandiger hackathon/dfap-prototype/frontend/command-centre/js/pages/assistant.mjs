// M14.10 AI Investigation Assistant - case-scoped conversations with evidence-grounded answers.
// Answers stream as server-sent events (progress, tool status, then the answer). Every claim shows its class
// (fact, hypothesis, conflict, gap, status) and citation buttons that open an authorized source preview.
// Proposed actions are never run until the user confirms them here.
import { h, clear } from '../core/dom.mjs';
import { act, badge, card, kv, states, toast } from '../core/ui.mjs';
import { humanize, utc } from '../core/format.mjs';
import { friendly } from '../core/api.mjs';
import { parseSse } from '../core/realtime.mjs';

const CLASS_LABEL = { FACT: 'Fact', HYPOTHESIS: 'Hypothesis', CONFLICT: 'Conflict', GAP: 'Evidence gap', STATUS: 'Status' };
const CLASS_PLURAL = { FACT: 'Facts', HYPOTHESIS: 'Hypotheses', CONFLICT: 'Conflicts', GAP: 'Evidence gaps', STATUS: 'Status' };
const CLASS_TONE = { FACT: 'VERIFIED', HYPOTHESIS: 'INFERRED', CONFLICT: 'CONTRADICTED', GAP: 'UNCERTAIN', STATUS: 'INFO' };
const SUGGESTIONS = ['Summarize the case', 'Which findings contradict each other?', 'What evidence gaps exist?',
    'Are there any anomalies?', 'What is the status of legal requests?', 'Is the case ready for a report?'];
const STEP = { RECEIVED: 'Question received', INDEXING: 'Refreshing the case index', INTENTS: 'Understanding the question',
    TOOL_STARTED: 'Running tool', TOOL_COMPLETED: 'Tool finished', GROUNDING: 'Checking citations',
    GENERATING: 'Wording the answer', ANSWER: 'Answer ready' };

/** Reads a text/event-stream Response and calls onFrame(event, data) for each frame. */
export async function readStream(res, onFrame) {
    const reader = res.body.getReader(); const dec = new TextDecoder(); let buf = '';
    for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const { frames, rest } = parseSse(buf); buf = rest;
        for (const f of frames) { let d = null; try { d = JSON.parse(f.data); } catch { d = f.data; } onFrame(f.event, d); }
    }
}

export async function render(ctx) {
    const { api, caseId, me } = ctx;
    const B = `/cases/${encodeURIComponent(caseId)}/assistant`;
    let current = null; let busy = false;
    const convList = h('div', { class: 'stack' });
    const log = h('div', { class: 'chat-log', role: 'log', 'aria-live': 'polite', 'aria-label': 'Conversation' });
    const statusLine = h('div', { class: 'chat-status faint', role: 'status', 'aria-live': 'polite' });
    const preview = h('aside', { class: 'card stack chat-preview', 'aria-label': 'Source preview' },
        h('h2', 'Source preview'), h('p', { class: 'faint' }, 'Select a citation to see the cited record and its integrity check.'));
    const input = h('textarea', { id: 'assistant-q', rows: 3, maxlength: 2000, required: true,
        placeholder: 'Ask about evidence, relationships, transactions, timeline, anomalies, gaps, legal requests or reports',
        'aria-describedby': 'assistant-help' });
    const mode = h('select', { 'aria-label': 'Answer mode' }, h('option', { value: 'auto' }, 'Auto (model if configured)'),
        h('option', { value: 'deterministic' }, 'Deterministic only'));
    const send = h('button', { class: 'primary', type: 'submit' }, 'Ask');
    const form = h('form', { class: 'chat-form stack', 'aria-label': 'Ask the assistant' },
        h('label', { for: 'assistant-q' }, 'Question'), input,
        h('p', { id: 'assistant-help', class: 'faint' }, 'Enter sends, Shift+Enter adds a line. Questions and answers stay in this case.'),
        h('div', { class: 'row' }, mode, h('span', { class: 'spacer' }), send));
    const chips = h('div', { class: 'row chips', role: 'group', 'aria-label': 'Suggested questions' },
        SUGGESTIONS.map((q) => h('button', { type: 'button', class: 'chip', onclick: () => { input.value = q; input.focus(); } }, q)));

    ctx.root.append(h('div', { class: 'page-head' }, h('div', h('h1', 'Investigation assistant'),
        h('p', 'Answers come only from this case\'s evidence and analysis results, with references. Decision support only: it does not determine guilt or authorize legal requests.')),
    h('span', { class: 'spacer' }), h('span', { id: 'assistant-provider', class: 'badge plain' }, '…')),
    h('div', { class: 'chat-grid' },
        card('Conversations', h('button', { onclick: newConversation }, 'New conversation'), convList),
        h('section', { class: 'card stack chat-main', 'aria-label': 'Chat' }, log, statusLine, chips, form),
        preview));

    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } });
    form.addEventListener('submit', (e) => { e.preventDefault(); ask(); });

    api.get(B).then((st) => {
        const p = st.providers || {};
        const el = document.getElementById('assistant-provider');
        if (el) el.textContent = p.default ? `Model: ${p.default}` : 'Deterministic (no model configured)';
        if (!st.permissions.includes('VERIFY_EVIDENCE')) {
            preview.append(h('p', { class: 'notice warn' }, 'You do not hold evidence-read permission: identifiers in answers are masked and source previews are unavailable.'));
        }
    }).catch(() => {});

    async function loadConversations(select) {
        try {
            const rows = await api.get(`${B}/conversations`, { fresh: true });
            clear(convList);
            if (!rows.length) convList.append(states.empty('No conversations yet.'));
            for (const c of rows) {
                convList.append(h('button', { class: `conv ${current && current.conversation_id === c.conversation_id ? 'active' : ''}`,
                    'aria-current': current && current.conversation_id === c.conversation_id ? 'true' : 'false',
                    onclick: () => open(c.conversation_id) },
                h('strong', c.title), h('br'), h('span', { class: 'faint' }, `${c.messages} message(s) · ${utc(c.last_activity_at)}`),
                c.status !== 'OPEN' ? badge(c.status) : null));
            }
            if (select) await open(select);
            else if (!current && rows.length) await open(rows[0].conversation_id);
        } catch (err) { clear(convList).append(states.error(err, () => loadConversations())); }
    }

    async function newConversation() {
        const c = await act(() => api.post(`${B}/conversations`, { title: `Questions ${new Date().toISOString().slice(0, 16).replace('T', ' ')}` }), 'Conversation started');
        if (c) { current = c; clear(log); await loadConversations(c.conversation_id); input.focus(); }
    }

    async function open(id) {
        try {
            const c = await api.get(`${B}/conversations/${encodeURIComponent(id)}`, { fresh: true });
            current = c; clear(log);
            for (const m of c.messages_list) {
                if (m.purged) { log.append(h('p', { class: 'faint' }, 'Message content removed by the retention policy.')); continue; }
                log.append(m.role === 'USER' ? userBubble(m.content.question) : answerView(m.content));
            }
            if (!c.messages_list.length) log.append(h('p', { class: 'faint chat-empty' }, 'Ask a question about this case.'));
            if (!c.integrity.valid) log.append(h('p', { class: 'notice bad', role: 'alert' }, 'The conversation history failed its integrity check.'));
            log.scrollTop = log.scrollHeight;
            convList.querySelectorAll('.conv').forEach((b) => b.classList.remove('active'));
        } catch (err) { toast(friendly(err), 'bad'); }
    }

    async function ask() {
        const q = input.value.trim();
        if (!q || busy) return;
        if (!current) { await newConversation(); if (!current) return; }
        busy = true; send.disabled = true; send.setAttribute('aria-busy', 'true');
        log.querySelectorAll('.chat-empty').forEach((n) => n.remove());
        log.append(userBubble(q)); input.value = '';
        const pending = h('div', { class: 'bubble assistant pending', 'aria-busy': 'true' }, states.loading('Working on the answer'));
        log.append(pending); log.scrollTop = log.scrollHeight;
        const steps = [];
        try {
            const res = await api.post(`${B}/conversations/${encodeURIComponent(current.conversation_id)}/messages/stream`,
                { question: q, mode: mode.value });
            let answered = false;
            await readStream(res, (event, data) => {
                if (event === 'answer') { answered = true; pending.replaceWith(answerView(data)); statusLine.textContent = 'Answer ready.'; return; }
                if (event === 'error') { pending.replaceWith(h('p', { class: 'notice bad', role: 'alert' }, data.message || 'The assistant could not answer.')); answered = true; return; }
                const label = `${STEP[event] || humanize(event)}${data && data.tool ? `: ${humanize(data.tool)}` : ''}${data && data.status ? ` (${humanize(data.status)})` : ''}`;
                steps.push(label); statusLine.textContent = label;
            });
            if (!answered) pending.replaceWith(h('p', { class: 'notice bad' }, 'The answer stream ended early.'));
        } catch (err) {
            pending.replaceWith(h('p', { class: 'notice bad', role: 'alert' }, friendly(err)));
        } finally {
            busy = false; send.disabled = false; send.removeAttribute('aria-busy');
            log.scrollTop = log.scrollHeight; loadConversations();
        }
    }

    function userBubble(text) { return h('div', { class: 'bubble user' }, h('span', { class: 'sr-only' }, 'You asked: '), text); }

    function answerView(a) {
        const byClass = {};
        for (const c of a.claims || []) (byClass[c.classification] = byClass[c.classification] || []).push(c);
        const wrap = h('article', { class: 'bubble assistant stack', 'aria-label': 'Assistant answer' },
            h('p', { class: 'answer-summary' }, a.summary),
            a.insufficient_evidence ? h('p', { class: 'notice warn' }, a.insufficient_reason) : null,
            a.security && (a.security.blocked || []).length ? h('p', { class: 'notice bad' }, 'Request blocked by the assistant security policy.') : null,
            a.security && a.security.declined ? h('p', { class: 'notice warn' }, 'Outside what the assistant may decide.') : null,
            a.security && a.security.flags && a.security.flags.length ? h('p', { class: 'notice warn' }, 'The question contained instruction-like text; it was treated as a question only.') : null);
        for (const cls of ['FACT', 'CONFLICT', 'HYPOTHESIS', 'GAP', 'STATUS']) {
            const list = byClass[cls]; if (!list) continue;
            wrap.append(h('section', { class: 'stack claims' }, h('h3', `${CLASS_PLURAL[cls]} (${list.length})`),
                h('ul', list.map((c) => h('li', { class: 'claim' }, badge(CLASS_TONE[cls], CLASS_LABEL[cls]), ' ', c.text,
                    c.warning ? h('span', { class: 'notice warn' }, ` ${c.warning}`) : null,
                    h('span', { class: 'cites' }, (c.citation_ids || []).slice(0, 6).map((cid) => h('button', { type: 'button', class: 'cite',
                        'aria-label': `Open citation ${cid}`, onclick: () => showCitation(a, c, cid) }, cid)),
                    (c.citation_ids || []).length > 6 ? h('span', { class: 'faint' }, ` +${c.citation_ids.length - 6}`) : null))))));
        }
        if ((a.contradictions || []).length) {
            wrap.append(h('section', { class: 'stack' }, h('h3', 'Contradictory findings'),
                h('ul', a.contradictions.map((x) => h('li', x.text)))));
        }
        if ((a.proposed_actions || []).length) {
            wrap.append(h('section', { class: 'stack' }, h('h3', 'Proposed actions (need your confirmation)'),
                a.proposed_actions.map((p) => actionView(p))));
        }
        const details = h('details', h('summary', `How this answer was produced (${(a.tool_trace || []).length} tool call(s))`),
            kv([['Intents', (a.intents || []).map(humanize).join(', ')], ['Mode', humanize((a.generation || {}).mode)],
                (a.generation || {}).provider ? ['Provider', a.generation.provider] : null,
                (a.generation || {}).fallback_used ? ['Fallback', humanize(a.generation.reason || 'used')] : null,
                ['Excluded claims', String((a.excluded_claims || []).length)],
                a.index ? ['Index', `version ${a.index.version}, ${a.index.chunks} chunk(s)`] : null]),
            h('ul', (a.tool_trace || []).map((t) => h('li', `${humanize(t.tool)} - ${humanize(t.status)}${t.agent_id ? ` (${t.agent_id})` : ''}${t.detail ? `: ${t.detail}` : ''}`))),
            (a.notes || []).length ? h('ul', a.notes.map((n) => h('li', { class: 'faint' }, n))) : null);
        wrap.append(details, h('p', { class: 'faint disclaimer' }, a.disclaimer));
        return wrap;
    }

    function actionView(p) {
        const box = h('div', { class: 'card stack' }, h('p', h('strong', p.description), ' ', badge(p.status)), h('p', { class: 'faint' }, p.note || ''));
        if (p.status === 'PROPOSED' && !ctx.archived) {
            const decide = async (decision) => {
                const r = await act(() => api.post(`${B}/actions/${encodeURIComponent(p.action_id)}`, { decision }),
                    decision === 'CONFIRM' ? 'Action confirmed' : 'Action rejected');
                if (r) { clear(box).append(h('p', h('strong', p.description), ' ', badge(r.status)),
                    r.result && r.result.data ? kv(Object.entries(r.result.data).map(([k, v]) => [humanize(k), typeof v === 'object' ? JSON.stringify(v) : String(v)])) : null); }
            };
            box.append(h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => decide('CONFIRM') }, 'Confirm'),
                h('button', { onclick: () => decide('REJECT') }, 'Reject')));
        }
        return box;
    }

    async function showCitation(a, claimRow, cid) {
        const c = (a.citations || {})[cid] || {};
        clear(preview).append(h('h2', `Citation ${cid}`), states.loading('Loading source'));
        try {
            const out = claimRow.chunk_id && claimRow.source && claimRow.source.kind === 'RECORD'
                ? await api.get(`${B}/citations/${encodeURIComponent(claimRow.chunk_id)}`)
                : c.record_id ? await api.get(`${B}/records/${encodeURIComponent(c.record_id)}`)
                    : claimRow.chunk_id ? await api.get(`${B}/citations/${encodeURIComponent(claimRow.chunk_id)}`) : null;
            clear(preview).append(h('h2', `Citation ${cid}`),
                kv([['Evidence', c.evidence_id], ['Source', c.source_name], ['Record', c.record_id], ['Row', c.record_index],
                    ['Integrity', c.integrity ? humanize(c.integrity) : null], ['Status', c.status ? humanize(c.status) : null],
                    ['Occurred', c.occurred_at ? utc(c.occurred_at) : null]]));
            if (out && out.preview) preview.append(h('h3', 'Record'), h('p', { class: 'statement' }, out.preview.text));
            else if (out) preview.append(h('p', { class: 'statement' }, out.text));
            if (out && out.injection_flags && out.injection_flags.length) preview.append(h('p', { class: 'notice warn' }, 'This source contains instruction-like text. It is shown as evidence and was not followed.'));
            preview.append(h('p', { class: 'faint' }, (out && out.note) || 'A verified citation shows the record exists unchanged; it does not prove the statement true.'));
        } catch (err) { clear(preview).append(h('h2', `Citation ${cid}`), states.error(err)); }
    }

    await loadConversations();
    return () => {};
}
