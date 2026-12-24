# Module 13 test report: Investigation Command Centre

All data is synthetic (`dfap.trinetra.timeline.synthetic`: 5 sources, 289 records, fabricated identities;
mock identities with tokens generated at start-up).

## Results

| Suite | Result |
|---|---|
| `tests/test_trinetra_command_centre.py` (new, Python) | 8 passed: cases, admission, dashboard / agent board / audit on real data, end-to-end investigation over the HTTP API with the case-scoped WebSocket, GUI-to-API route contract, frontend safety scan, input validation, server-sent-events stream under a real uvicorn server |
| `tests/command-centre.test.mjs` (new, Node component tests) | 9 passed: status tones and formatting, pagination and virtual-window maths, API client (bearer header, no token in URLs, request dedupe and cache, invalidation, errors, 401 handling), real-time stream (auth first, resume after reconnect, stop on denial, fallback to server-sent events, SSE parsing), deterministic graph layout / filtering / hit testing and a 1,500-node layout, URL neutralisation |
| `tests/gateway.test.js` (new, Node integration tests against a fake TRINETRA API) | 4 passed: CSP and security headers, legacy UI under `/legacy/`, path traversal refused (4 encodings), proxy forwards the bearer token and drops cookies and forwarded-for, response-header allow-list, 502 when the API is down, WebSocket only for the stream path and only same-origin, bytes piped both ways |
| `tests/demo-boundary.test.js` (existing) | 3 passed, unchanged |
| `tests/test_trinetra_reporting.py` | 15 passed (one test added for the M12 citation fix below) |
| M04 orchestration suite | 29 passed (unchanged) |
| **Full regression** `pytest tests` | **1209 passed**, 0 failed (714.2 s); 1200 tests before M13 plus 8 command-centre tests and 1 reporting test |
| pyflakes on `dfap/trinetra/command/`, `dfap/trinetra/reporting/`, the launcher and the new tests | clean |

## End-to-end GUI demonstration (M13.20)

Driven in the built-in browser against the real API in synthetic demonstration mode; screenshots in
[../frontend/screenshots/](../frontend/screenshots/).

| Step | Who | Result | Screenshot |
|---|---|---|---|
| Sign-in, expired session handled | - | "Your session ended. Sign in again." after an API restart | `00-sign-in-session-expired.jpg` |
| Dashboard before evidence | investigator | 2 active cases, 0 evidence, 5 admissions pending - all from the API | `01-dashboard-before-evidence.jpg` |
| Admission | legal officer | 5 files admitted with the SHA-256 shown in the decision dialog (keyboard-only for 4 of them); live updates correctly "not permitted" for this role | `01b-…`, `02-admission-approval.jpg` |
| Ingestion | investigator | 5 jobs completed with progress cards (225, 10, … records accepted, 0 rejected) | `03-ingestion-progress.jpg`, `04-evidence-items.jpg` |
| Workflow | investigator | STANDARD_INVESTIGATION: 9 steps completed in seconds, step table updated live, then waiting at the report checkpoint | `05-agent-board.jpg`, `06-agent-steps.jpg` |
| Knowledge graph | investigator | 29 entities, 101 relationships; the candidate "possible same entity" link drawn dotted; node and edge details with cited records | `07-…`, `08-…`, `09-graph-edge-evidence.jpg` |
| Timeline | investigator | 289 events, per-day chart showing the 21-23 October call-record gap; filter to 12 approximate events; event detail with uncertainty interval and source row hash | `10-timeline.jpg`, `11-timeline-event-detail.jpg` |
| Behaviour, anomalies, entities | investigator | hour histogram and findings with alternative explanations; 0 anomalies with each detector's status; person profile with 39 supporting records | `12-…`, `13-…`, `14-entity-profile.jpg` |
| Report review | investigator → legal officer → supervisor | investigator review (v2), submission, approval bound to v2 (workflow then COMPLETED), finalization with evidence re-verification | `16-report-approval-legal.jpg`, `17-report-finalized.jpg` |
| Audit and security | supervisor | custody chain valid (64 entries), audit journal valid; the legal officer's refused finalization attempt shown as a security alert | `18-security.jpg`, `19-audit-log.jpg` |
| Legal requests | investigator | gap analysis, recommendations from the call-record gap, draft request with scope and verified history | `23-…`, `24-ldra-draft-request.jpg` |
| Light theme, cases, mobile | supervisor | light theme; case detail with members and permissions; 375 px layout with no horizontal scroll and a drawer menu | `20-…`, `25-cases-light.jpg`, `21-…`, `22-mobile-navigation.jpg` |

## Defects found by the GUI run and fixed

| Defect | Fix |
|---|---|
| uvicorn here has no WebSocket library, so the M04 stream never connected ("Offline - retrying") | Server-sent-events stream with the same authorization; automatic client fallback; tested |
| Scripts cached for 5 minutes, so a deployment did not take effect | Pages, scripts and styles now revalidate (`no-cache`) |
| Ingestion progress disappeared when the list redrew | Progress cards live in their own region |
| Tab indicator did not follow programmatic tab changes (evidence for approvers, LDRA after analysis) | `tabs()` takes the selected tab and exposes `select()` |
| Long option text pushed dialog buttons out of view | Form controls are limited to the dialog width |
| A numeric 0 passed as the only child was dropped ("Contradicting evidence" blank) | DOM helper treats 0 and '' as children |
| Person entities showed no name; profile crashed on person-shaped data | Uses `canonical_name`, name variants map and mention lists |
| **M12 bug**: digits inside entity ids (e.g. `ENT-BB4521915C…`) were read as phone numbers, so a valid statement was excluded as "identifier not in cited records" | Identifier pattern ignores digits inside alphanumeric tokens; regression test added; the rebuilt report version had 0 exclusions |
| Legal officers were offered Finalize, which the API (correctly) refuses because finalization re-verifies evidence | Finalize shown only to roles with evidence permission; a note explains who finalizes |
| On a phone the top bar overflowed and the drawer covered its own toggle | Wrapping top bar, `minmax(0, 1fr)` shell, drawer under the bar, Escape closes it |

## Coverage of M13.18

| Requirement | Where |
|---|---|
| Component tests | `tests/command-centre.test.mjs` |
| API integration tests | `tests/gateway.test.js`; `test_every_api_path_the_gui_calls_exists` (every API call in the page code exists in the app) |
| End-to-end investigation | `test_end_to_end_investigation_through_the_api_with_case_scoped_stream` (automated, API level); the GUI run above (manual, browser) |
| Responsive layouts | 375 px and desktop checked in the browser (page width = viewport width, drawer navigation) |
| Authorization | cases (create / manage / membership / archival), admission (role, separation of duties, byte binding), audit visibility, report finalization refusal, redaction by role, cross-case denial, route-level 401/403 |
| Real-time | WebSocket subscription and denial (TestClient), SSE stream under uvicorn, client reconnection, resume and fallback (Node) |
| Backend regression | full suite above |

## Limitations

* No browser automation framework is installed (no Playwright or Puppeteer, and downloads were not approved),
  so the GUI flow is not an automated test; it was run manually and recorded.
* `npm install` was not run; `server.js` (Express / Socket.IO) is untested here. `command-centre.js` uses the
  same gateway with Node's standard library and was used for the demonstration.
* The WebSocket path works under uvicorn only after installing a WebSocket library.
* Accessibility was checked by construction and manual keyboard use; no automated contrast or axe audit ran.
