# TRINETRA Investigation Command Centre - user guide

## Starting it

1. Start the TRINETRA API. Production hosts start it through `build_services(..., command_centre=True)` with
   their own identity and case systems. For a **synthetic demonstration** only:
   ```bash
   TRINETRA_DEMO_MODE=true TRINETRA_DATA_DIR=/path/to/demo-data venv/bin/python scripts/run_trinetra_command_centre.py --demo --seed-synthetic
   ```
   Demo access tokens are generated at start-up and written to `<data dir>/demo-tokens.txt` (readable only by
   you). A purple banner on every page says the data is synthetic.
2. Start the Command Centre gateway (no npm packages needed):
   ```bash
   cd "frontend/chandiger hackathon/dfap-prototype" && TRINETRA_API_URL=http://127.0.0.1:8100 node command-centre.js
   ```
   or, after `npm install`, `npm start` (Express, also serves the legacy Socket.IO telemetry).
3. Open http://localhost:3000 and sign in with your access token. The token is kept only for this browser
   tab; closing the tab or **Sign out** removes it. The legacy DFAP workspace is at `/legacy/`.

## Everyday layout

* **Top bar**: the active case (all pages work on it), live-update status, light/dark theme, your role,
  sign out.
* **Navigation**: Dashboard and Cases; Evidence, Entity explorer, Knowledge graph; Behaviour, Anomalies,
  Timeline; AI agents, Legal requests, Reports, Audit & security.
* Every list pages through its rows; click a row (or press Enter) to see its details. Buttons you are not
  allowed to use are hidden; if the server refuses an action you will see why.

## A complete investigation

| Step | Who | Where | What happens |
|---|---|---|---|
| 1 | Supervisor | Cases → **New case** | Creates the case and its first objective; assigns members with **Assign member** |
| 2 | Investigator | Evidence → **Upload evidence** | Choose the file, its basis (synthetic, anonymised, authorised), an authority reference and, if needed, the source time zone. The file is hashed and waits for admission |
| 3 | Legal officer or supervisor (not the uploader) | Evidence → Admission requests → **Admit** | Records the admission decision bound to the file's SHA-256 |
| 4 | Investigator | Evidence → Admission requests → **Start ingestion** | Ingestion progress appears at the top; rows that could not be read are under **Validation errors** |
| 5 | Investigator | AI agents → **Start workflow** | Runs integrity verification, fusion, entity resolution, link, behaviour and anomaly analysis, timeline, findings verification and the draft report; the step table updates live |
| 6 | Investigator | Entity explorer, Knowledge graph, Behaviour, Anomalies, Timeline | Review the results; every item links to the records it cites. Record entity merge decisions and anomaly reviews |
| 7 | Investigator | Legal requests → **Analyse evidence gaps** → Recommendations → **Draft request** → **Submit for review** | Drafts are reviewed by a legal officer; TRINETRA never sends them |
| 8 | Investigator | Reports → **Investigator review…** → **Submit for approval** | Adds your observations as a new version |
| 9 | Legal officer or supervisor (not an author) | Reports → **Approve** | Approval is bound to that exact version; the workflow then completes |
| 10 | Supervisor | Reports → **Finalize** | Re-verifies every cited evidence item, then freezes the report |
| 11 | Anyone on the case | Reports → **Download PDF / DOCX / JSON** | Choose a redaction level your role allows |

## Asking the assistant (Module 14)

Open **Assistant** (Investigation group), start a conversation and ask in plain language: "Summarize the
case", "What is the relationship between A and B?", "Show transactions involving A", "Show the timeline for
A", "Are there any anomalies?", "What evidence gaps exist?", "What is the status of legal requests?", "Is
the case ready for a report?", "Which findings contradict each other?". A follow-up such as "What is their
timeline?" reuses the people from your previous question in the same conversation.

* Each statement is labelled **Fact**, **Hypothesis**, **Conflict**, **Evidence gap** or **Status**; click a
  citation (C-00001…) to see the cited record and its integrity check on the right.
* "I found no evidence in this case that answers the question" means exactly that - the assistant does not
  guess. Questions about guilt, or asking it to approve or send a legal request, are declined.
* Drafting a legal request, generating a report or running a gap analysis appears as a **proposed action**:
  nothing happens until you press **Confirm**, and drafts still need the usual approvals.
* Conversations stay in the case and are visible only to you; their content is removed after the retention
  period (30 days by default) unless the case is under legal hold.

## Reading the screens

* **Fact / Hypothesis / Conflict** (reports): a fact is stated by its cited records; a hypothesis comes from an
  algorithm and needs confirmation; a conflict means sources disagree. A verified citation shows a record exists
  unchanged - not that the statement is true.
* **Graph lines**: solid = observed in records, dashed blue = inferred, dotted amber = candidate (needs review),
  dashed red = disputed.
* **Timeline**: times are UTC; *Approximate* events show their uncertainty interval and why (undeclared time
  zone, ambiguous local time); conflicting reports are listed under **Conflicts**.
* **Anomalies**: a severity ratio is the score relative to the detector threshold, not a probability and not a
  risk label for a person.
* **Live** in the top bar means updates arrive automatically; *Offline - retrying* reconnects by itself and
  catches up without losing events.

## Keyboard

Tab / Shift-Tab move between controls; Enter or Space opens a selected row; arrow keys move between tabs and
through the timeline list; in the graph, arrow keys select the next or previous entity, + / − zoom, 0 fits,
Escape clears the selection; Escape closes dialogs and the small-screen menu.

## Privacy

Use only synthetic, anonymised or lawfully authorised data. Do not share your token. Exports default to the
least redaction your role allows; choose PARTIAL or FULL before sharing a report outside the investigating team.
