# TRINETRA design system (program Module 13)

Files: `frontend/chandiger hackathon/dfap-prototype/frontend/command-centre/css/tokens.css` (tokens) and
`css/app.css` (components). No CSS framework, no web fonts downloaded at run time (system font stacks).

## Principles

* **Evidence first.** Every figure on screen comes from the TRINETRA API. Synthetic demonstrations are labelled
  by a banner on every page.
* **Uncertainty is visible.** Observed, inferred, candidate and disputed content never look alike: line style,
  colour *and* a text label always change together.
* **Colour is never the only cue.** Status badges carry text; charts print their values and have a text
  alternative; graph lines differ by dash pattern as well as colour.
* **Calm, dense, readable.** A dark theme for long sessions and an accessible light theme; tabular figures;
  UTC everywhere.

## Tokens

| Group | Tokens |
|---|---|
| Type | `--font-sans` (Inter / Segoe UI / system), `--font-mono`; sizes `--fs-xs` 12 px to `--fs-2xl` 32 px; line height 1.5 |
| Spacing | `--sp-1` 4 px … `--sp-7` 48 px (4 px grid) |
| Shape | `--radius-sm` 4, `--radius` 8, `--radius-lg` 12; `--shadow` |
| Surfaces | `--c-bg`, `--c-surface`, `--c-surface-2`, `--c-surface-3`, `--c-border` |
| Text | `--c-text`, `--c-text-2`, `--c-text-3` |
| Brand | `--c-accent` (TRINETRA teal), `--c-accent-strong`, `--c-on-accent` |
| Status | `--c-ok`, `--c-warn`, `--c-bad`, `--c-info` and their `-bg` tints |
| Analysis basis | `--c-observed`, `--c-inferred`, `--c-candidate` (and `--c-bad` for disputed) |
| Other | `--c-focus` (focus ring), `--c-demo` (synthetic demonstration banner) |

Dark is the default; `[data-theme="light"]` redefines the colour tokens. The choice follows
`prefers-color-scheme` until the user toggles it (kept for the browser tab). Text and background pairs were
chosen for WCAG AA contrast (4.5:1 for body text) in both themes; `prefers-reduced-motion` disables animation.

## Status vocabulary

`format.tone()` maps every TRINETRA status to one of five tones, so the same state looks the same everywhere:

| Tone | Examples |
|---|---|
| ok (green) | COMPLETED, VERIFIED, PROCESSED, APPROVED, FINALIZED, AVAILABLE, OBSERVED, FACT |
| warn (amber) | PENDING, RUNNING, WAITING_FOR_APPROVAL, DRAFT, UNDER_REVIEW, CANDIDATE, UNCERTAIN, APPROXIMATE, HYPOTHESIS |
| bad (red) | FAILED, BLOCKED, REJECTED, CONTRADICTED, INTEGRITY_QUARANTINED, CONFLICT, ARCHIVED |
| info (blue) | INFERRED, SKIPPED, METHOD, CONTEXT, SUMMARY |
| plain | anything else |

## Components (`js/core/ui.mjs`)

| Component | Behaviour |
|---|---|
| `badge(status, label?)` | Pill with tone colour, dot and text |
| `stat(label, value, sub)` | Dashboard figure card |
| `card(title, …)`, `kv(pairs)` | Section and definition list |
| `table({columns, rows, pageSize, onSelect})` | Paged table; rows selectable with mouse, Enter or Space; empty state |
| `virtualList({items, rowHeight, render})` | Renders only visible rows (timeline: thousands of events); arrow keys and Enter |
| `section(container, load, render)` | Loading skeleton, empty state, error state with Retry |
| `formDialog({title, fields})` | Native `<dialog>` form with validation; Escape cancels |
| `tabs(items, onChange, selected)` | ARIA tablist; arrow keys move between tabs |
| `progress(fraction)` | ARIA progressbar |
| `toast(message, kind)` | Polite live region |
| `act(fn, success)` | Runs an action and reports the API's decision (authorization stays on the server) |

Charts (`js/core/charts.mjs`): bars, 24-hour histogram, stacked daily timeline with conflict and approximate
markers - SVG with `role="img"` and an `aria-label` listing the values. Graph (`js/core/graph.mjs`): canvas
renderer with the edge styles below.

| Relationship basis | Line |
|---|---|
| Observed / verified | solid, neutral |
| Inferred | dashed, blue |
| Candidate / uncertain | dotted, amber |
| Disputed / contradicted | dashed, red; disputed entities outlined red |

## Layout

Top bar (brand, case picker, live-connection status, theme, user, sign out), demonstration banner when
applicable, left navigation grouped Overview / Investigation / Analysis / Operations, main content. Grids use
`auto-fit` minimums (190 / 260 / 340 px); master-detail pages use `.split` (two columns above 1100 px). Below
900 px the navigation becomes a drawer (Escape closes it), the top bar wraps and the page never scrolls
sideways (checked at 375 px).

## Writing

Plain, specific labels; statuses humanised ("Waiting for approval"); every analytical page states what its
output does *not* mean (an anomaly is not wrongdoing; a citation is not proof; behaviour is not character).
