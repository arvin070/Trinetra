# Known limitations (release candidate 1.0.0-rc1)

These are the limits known on 2026-12-24, from implementation, testing and the M18 validation. TRINETRA is a
**release candidate**. It is not declared production-ready and holds no security certification or legal
assessment.

## Scope and data

| # | Limitation | Consequence | Mitigation or next step |
|---|---|---|---|
| L1 | Validated only on **synthetic or fictional data**. No real case data was used (rule 12). | Accuracy on real operator, bank and platform exports is unknown. Real exports vary in schema and quality. | Pilot on authorized historical data with a legal basis; measure with labelled outcomes. |
| L2 | Source mappings cover the schemas in `evidence/mappings.py` (CDR, IPDR, financial, social, email, device). | Other layouts need declared domains or field overrides, or are quarantined (`SCHEMA_NOT_DETECTED`). | Add mappings per provider format. |
| L3 | Statistical detectors have minimum-data requirements. For example, a transaction burst needs ≥ 20 financial events on ≥ 5 days; LOF needs 15 subjects with ≥ 30 events. | Small cases produce `INSUFFICIENT_DATA` rather than findings. This was observed in M18: the first version of the fraud dataset fell below the minimums and produced 0 anomalies until its mule activity was realistic. | Intended behaviour (no fabricated findings). Investigators should read the detector table, not only the anomaly count. |
| L4 | Entity resolution favours precision. In M16, automatic recall was 0.41–0.48 with 0 false merges; recall including the review queue was 0.95–0.97. | Many true matches wait for human review. | Review queue; thresholds are configurable but were measured only at the defaults. |
| L5 | `RARE_HOUR` detector precision is 0.02 (M16). | Disabled by default. | Keep disabled unless re-validated. |

## AI and the assistant

| # | Limitation | Note |
|---|---|---|
| L6 | No language model was available on the validation host. The assistant was validated in deterministic mode. Model-assisted generation was tested with scripted providers only. | The `ollama` profile is untested in containers. |
| L7 | Prompt-injection detection is heuristic. | Containment does not depend on it: retrieval is case-scoped, outputs are grounded and checked, and consequential actions need human confirmation. In M18, an injection question returned only this case's evidence. |
| L8 | "Verified citation" means that the record exists, is unchanged and is in scope. It does not mean the statement is true. | Shown on every page. |

## Forensics

| # | Limitation |
|---|---|
| L9 | Re-execution for reproducibility is implemented for **timeline runs only** (M18: `REPRODUCED`, identical output hash). For fusion, ER, graph, behaviour, anomaly and gap runs, the reproducibility check verifies the stored output hash, algorithm version, parameters and input digest (`INTEGRITY_ONLY`), but does not re-run them. |
| L10 | Hashing and custody records support integrity; they do not by themselves establish legal admissibility or the truth of evidence. |
| L11 | A restore returns the audit journal to the backup point; actions after it must be reconstructed from external records. |

## Security (see [SECURITY_REPORT.md](SECURITY_REPORT.md))

| # | Limitation |
|---|---|
| L12 | The legacy LDRM demo audit key from upstream commit `8f79fa7` remains in public git history (M15 R1). It is untracked, but rotation and history rewriting are the owner's decision and have not been done. |
| L13 | Normalized records, analysis tables and the audit journal are not encrypted at the application level; originals and backups are. Use volume encryption. |
| L14 | TOTP is phishable, and investigators are not MFA-required by default. Session tokens live in `sessionStorage`. |
| L15 | Rate limits are in memory per process; there is no WAF. |

## Platform and deployment

| # | Limitation |
|---|---|
| L16 | **Single SQLite writer:** no high availability or horizontal scaling. Scale vertically, or run separate deployments. |
| L17 | Analysis is in memory per case (peak 505 MB RSS at 4,133 records), so case size is bounded by RAM. Very large cases are untested. |
| L18 | Full entity and graph payloads grow linearly (4.9 MB and 741 KB at 4,133 records); there is no pagination for `fields=full`. |
| L19 | **The container image has no WebSocket library.** The Command Centre falls back to server-sent events ("Live" works), but the browser logs a failed WebSocket attempt per page load. |
| L20 | Unverified: CI and release workflows on hosted runners, TLS with real certificates, alerting rules, restricted-network installation, a host-loss recovery drill, and long-running operation. |
| L21 | The legacy DFAP demo UI (`/legacy`) and the legacy research APIs remain for compatibility. They are disabled in the production image and API respectively, and are labelled as a research demo. They still contain demo-only weaknesses: the legacy UI builds markup with `innerHTML` (74 sites), and `dfap/api_workspace.py` advances LDRM with a fixed synthetic warrant reference. The Command Centre has no `innerHTML` use. |
| L22 | Two agent layers coexist: the Module 01 grounded-agent base (used by fusion and ER) and the Module 04 orchestration contract. This is consistent but not unified ([AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md)). |
| L24 | 19 legacy DFAP tests that need a live local LLM (Ollama) are skipped on hosted CI runners (`requires_ollama`), so CI does not cover LLM narrative, translation and the legacy agentic copilot; they run on hosts with Ollama. |
| L23 | The legacy DFAP code base (195 modules outside `dfap/trinetra`) keeps its own patterns: broad `except Exception` blocks and a pickle-based model loader for trusted local artifacts only. Coverage of all of `dfap` is 80.9%, against 93.3% for `dfap/trinetra`. |

## Legal and organisational

* TRINETRA never sends legal requests and contains no legal wording of its own: templates must be supplied and
  legally reviewed by the organisation.
* Role design, retention periods and approval policies are defaults. Each organisation must set them under its
  own legal framework.
