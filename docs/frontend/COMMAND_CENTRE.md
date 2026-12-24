# TRINETRA Investigation Command Centre - architecture (program Module 13)

The Command Centre is the graphical interface to the TRINETRA services built in Modules 01-12. Every page
reads and changes real backend data through the TRINETRA API; nothing on screen is sample data. The synthetic
demonstration mode is labelled on every page.

User guide: [USER_GUIDE.md](USER_GUIDE.md). Design system: [DESIGN_SYSTEM.md](DESIGN_SYSTEM.md). Test report:
[../testing/M13_TEST_REPORT.md](../testing/M13_TEST_REPORT.md). Screenshots: [screenshots/](screenshots/).

## 1. Audit (M13.01)

| Existing component | Finding | Decision |
|---|---|---|
| `frontend/.../dfap-prototype/frontend/index.html`, `app.js` (2,273 lines), `style.css` | Vanilla-JS DFAP workspace calling the legacy `/api/v1/*` routes of `dfap/api.py`; pinned by `tests/test_frontend_integration.py` (title, case ids, `data-target`, app.js text) | **Kept unchanged** and still served by `dfap/api.py`; the Node server now serves it under `/legacy/` |
| `server.js` (Express 5) | Served the legacy UI with `cors()` open to every origin | Now mounts the Command Centre gateway: Command Centre at `/`, legacy at `/legacy/`, same-origin only |
| `middleware/socketHandler.js` (Socket.IO 4) | Legacy synthetic telemetry only (`DFAP_DEMO_MODE`); CORS `*` | Kept for the legacy UI; CORS removed (same origin) |
| TRINETRA FastAPI app (`dfap/trinetra/api.py`) | All analysis, review and export APIs from M02-M12, plus the M04 case WebSocket stream | **Reused** for every page; 16 Command Centre routes and one event-stream route added |
| M04 WebSocket stream `/cases/{case}/stream` | Authenticated, case-scoped, re-checks membership - but **uvicorn in this environment has no WebSocket library** (`websockets`/`wsproto` not installed), so it cannot be served over real HTTP here | Kept as the preferred transport; added a dependency-free **server-sent-events** stream with the same rules and client fallback (section 5) |
| npm dependencies | `package.json` declares express, socket.io, cors, axios but `node_modules` is not installed and the packages are not in the offline cache | Not installed (that needs a download approval). The gateway uses only Node's standard library, so the Command Centre runs without them (`node command-centre.js`); `server.js` runs once they are installed |
| Framework | No build tooling exists | **No framework migration**: native ES modules, no bundler, no new dependency |

Verification before starting: M12 full regression 1199 passed (one failure caused by a concurrent edit,
passing on re-run).

## 2. Components

```
Browser (ES modules, /js/main.mjs)  ──same origin──►  Gateway (gateway.js, Node stdlib)
   pages lazy-loaded per route                           /            Command Centre static files (CSP)
   api.mjs: bearer header, GET cache                     /legacy/     legacy DFAP UI
   realtime.mjs: WS, fallback SSE                        /api/trinetra/*  ──HTTP──►  TRINETRA API (FastAPI)
                                                         /api/trinetra/v1/cases/{c}/stream ──WS pipe──►
```

* **Gateway** (`gateway.js`): static files with path-traversal protection; strict security headers (CSP
  `default-src 'self'`, no inline script, `frame-ancestors 'none'`, nosniff, no referrer); reverse proxy that
  forwards only `Authorization`, `Content-Type`, `Content-Length`, `Accept`, `X-Request-ID` (never cookies),
  passes back only an allow-list of response headers, sets `Cache-Control: no-store` on API responses, and
  reports an unreachable API as 502 without detail. WebSocket upgrades are accepted only for the case stream
  path and only from the same origin, then piped byte for byte. The gateway holds no credential and makes no
  authorization decision.
* **TRINETRA API additions** (`dfap/trinetra/command/`, migration `014_command_centre.sql`):
  `CaseRegistry` (cases, section 3), `AdmissionService` (uploads, section 4), `CommandCentreService` (read
  models), `api.py` (routes), mounted with `create_app(command=...)`; `build_services(command_centre=True)`
  wires them; `scripts/run_trinetra_command_centre.py --demo` runs the synthetic demonstration.

## 3. Case management (M13.04)

`CaseRegistry` implements the LDRM `CaseAdapter`, so every TRINETRA access check consults it. It stores
TRINETRA-managed cases (`trinetra_cases`, append-only `trinetra_case_assignments`, `trinetra_case_notes` and
hash-chained `trinetra_case_history`) and delegates other case ids to the host's adapter, so host cases keep
working (the mock host adapter gained a read-only `list_case_ids`).

* Supervisors and administrators create cases; the lead, assigned supervisors and administrators assign and
  remove members and archive or reopen the case.
* Assignment decides **who** may work on a case; the role's permissions still decide **what** they may do.
* Archival freezes the case: TRINETRA services require an active case for every action. Reopening is allowed.

## 4. Evidence admission (M13.05)

M02 ingests only under an admission grant from a designated approver bound to the exact bytes. The upload
flow creates that decision: investigator uploads (hashed and held) → a designated approver who is not the
uploader admits or rejects → the investigator starts ingestion, and M02 re-checks the grant against the bytes.
Grants expire after 24 hours and are single use; held bytes are released after ingestion or rejection; requests
cannot be rewritten (triggers). Ingestion options such as the source time zone travel with the request.

## 5. Real-time (M13.15)

`CaseStream` opens the M04 WebSocket and authenticates in the first message. If two attempts fail before a
subscription (as with an ASGI server without WebSocket support), it switches to
`GET /cases/{case}/events/live` (server-sent events, `Authorization` header, read with `fetch` streaming).
Both transports authorize the subscription for one case, re-check membership every 5 seconds, and end on
revocation. The client keeps the last sequence number and resumes from it after any reconnect (exponential
backoff to 30 s); access denial stops retrying. Pages subscribe to events and refresh themselves; the top bar
shows Live, Connecting, Reconnecting, Offline or "Live updates not permitted" (roles without evidence access).

## 6. Pages and the APIs they use

| Page | Backend routes (under `/api/trinetra/v1`) |
|---|---|
| Sign-in, shell | `GET /me`, `GET /cases` |
| Dashboard (M13.03) | `GET /command-centre/overview` (cases, evidence and integrity counts, workflows, review queues, LDRA, agents, recent activity) |
| Cases (M13.04) | `GET/POST /cases`, `GET /cases/{c}`, `POST /cases/{c}/members`, `DELETE /cases/{c}/members/{u}`, `POST /cases/{c}/notes`, `POST /cases/{c}/status` |
| Evidence (M13.05) | `POST/GET /cases/{c}/admissions`, `POST .../admissions/{id}/decision`, `POST .../admissions/{id}/ingest`, `GET /cases/{c}/jobs/{job}`, `GET /cases/{c}/evidence`, `GET /cases/{c}/records`, `GET /cases/{c}/quarantine`, `POST/GET /cases/{c}/verification/integrity`, `GET .../verification/custody`, `.../custody/verify`, `.../lineage/evidence/{e}` |
| Entity explorer (M13.06) | `GET /cases/{c}/entities`, `/entities/{e}`, `/entities/{e}/evidence`, `/entities/{e}/history`, `GET /entity-resolution/candidates`, `/conflicts`, `/review-tasks`, `POST /entities/merge`, `/entities/split`, `/entity-resolution/review` |
| Knowledge graph (M13.07) | `GET /cases/{c}/graph/visualization`, `/graph/nodes/{n}`, `/graph/edges/{e}` |
| Behaviour (M13.08) | `GET /cases/{c}/behaviour`, `/behaviour/subjects`, `/behaviour/subjects/{e}`, `/behaviour/findings` |
| Anomalies (M13.09) | `GET /cases/{c}/anomalies/summary`, `/anomalies`, `/anomalies/{a}`, `GET/POST /anomalies/{a}/reviews` |
| Timeline (M13.10) | `GET /cases/{c}/timeline/summary`, `/timeline` (filters: event type, domain, certainty, entity, dates; paged), `/timeline/conflicts`, `/timeline/gaps`, `/timeline/relations` |
| AI agents (M13.11) | `GET /cases/{c}/agent-board`, `GET /workflow-definitions`, `POST /workflows`, `POST /workflows/{w}/cancel`, `/retry`, `GET /approvals`, `POST /approvals/{a}/approve`, `/reject` |
| Legal requests (M13.12) | `POST/GET /cases/{c}/ldra/gap-analysis`, `GET /ldra/gaps`, `/ldra/recommendations`, `POST/GET /ldra/requests`, `GET /ldra/requests/{r}`, `/history`, `POST /submit`, `/review`, `GET /export` |
| Reports (M13.13) | `POST/GET /cases/{c}/reports`, `GET /reports/{r}`, `/versions`, `/history`, `POST /investigator-review`, `/submit`, `/review`, `/finalize`, `GET /export` |
| Assistant (M14.10) | `GET /cases/{c}/assistant`, `GET/POST /cases/{c}/assistant/conversations`, `GET .../conversations/{id}`, `POST .../conversations/{id}/messages/stream` (server-sent events), `GET /cases/{c}/assistant/citations/{chunk}`, `/assistant/records/{r}`, `POST /cases/{c}/assistant/actions/{a}` - see [../architecture/AI_INVESTIGATION_ASSISTANT.md](../architecture/AI_INVESTIGATION_ASSISTANT.md) |
| Audit and security (M13.14) | `GET /cases/{c}/security` (integrity, custody verification, workflow history, access), `GET /audit?case_id=` |

`tests/test_trinetra_command_centre.py::test_every_api_path_the_gui_calls_exists` parses every API call in the
page code and checks it against the routes of the running app.

## 7. Performance (M13.16)

Pages are separate ES modules loaded on first visit (`import()`); GET responses are cached for 15 s, identical
concurrent requests share one call, writes and live events clear the cache; tables are paged; the timeline list
is virtualized (only visible rows exist in the DOM); the graph is drawn on canvas with viewport culling, labels
only when zoomed in or small, and a grid-bucketed deterministic layout (1,500 nodes in seconds); dashboard
refreshes after live events are debounced. Every async section shows loading, empty and error states.

## 8. Accessibility and security (M13.17)

* Keyboard: skip link, focus ring, every control reachable; tables, tabs, virtual list and graph (arrow
  keys, +/−, 0, Escape) operate by keyboard; dialogs are native `<dialog>`.
* Screen readers: landmarks, `aria-current` navigation, live regions for status and toasts, charts and the
  graph have text alternatives (the graph also has a relationship table).
* Authorization: the UI hides actions a role cannot take, but every action is decided by the API; the UI shows
  the API's refusal. Legal officers see reports PARTIAL-redacted because the API redacts by role.
* XSS: data is only written as text (no `innerHTML`, `eval` or inline handlers - enforced by a test); CSP
  without `'unsafe-inline'`; URLs from data are neutralised (`safeUrl`).
* Credentials: the access token is kept in `sessionStorage` for the tab (never `localStorage`, never in a
  URL), sent only as a bearer header with `credentials: 'omit'`; sign-out and a 401 clear it. Downloads are
  fetched with the header and saved from a short-lived blob URL.
* Sensitive records: the gateway forwards no cookies, caches no API response, and the demo tokens are
  generated at start-up, never hard-coded.

## 9. Known limitations

* The WebSocket transport needs a WebSocket library for uvicorn (`uvicorn[standard]` or `websockets`), not
  installed here; the server-sent-events fallback carries live updates until it is.
* `server.js` (Express and Socket.IO) needs `npm install`; it was not run (download not approved in this
  session). The standalone launcher `command-centre.js` serves the same gateway.
* Live updates need evidence-read permission (the stream's rule); legal officers refresh pages instead.
* The case registry stores TRINETRA-managed cases; host cases are listed only when the host adapter can list
  them (`list_case_ids`).
* No automated browser test runner is installed (no Playwright/Puppeteer): the end-to-end GUI run was driven
  manually in the built-in browser and recorded with screenshots; API-level end-to-end and component tests
  are automated.
