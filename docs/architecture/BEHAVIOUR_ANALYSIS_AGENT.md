# Behaviour Analysis Agent (program Module 07)

Agent `A09-BEHAVIOUR-ANALYSIS`, version `trinetra.behaviour.v1`, policy `trinetra.behaviour.policy.v1`.
Capability `BEHAVIOUR_ANALYSIS`, `depends_on = [ENTITY_RESOLUTION, LINK_ANALYSIS]`.
Code: `dfap/trinetra/behaviour/{features,analysis,service,api,synthetic,evaluation}.py`.
Migration: `008_behaviour_analysis.sql`.

## 1. Audit (M07.01)

| Existing component | Finding | Decision |
|---|---|---|
| `dfap/m3/baseline.py` `EntityBaselineService` | Robust median/MAD z, leave-one-out history, COLD_START / LOW_HISTORY / STABLE_BASELINE | **Reused** (`score_observation`) for count-feature deviations |
| `dfap/investigation/behavioral_profile.py` | Causal financial, network and social profiles over legacy event dicts | Same feature ideas (counts, amount statistics, counterparts, cadence); not callable on TRINETRA records |
| `dfap/investigation/adaptive_baseline.py` | Adaptive tracker for legacy workspace findings | Not reused |
| M05 / M06 outputs | Entity mentions per record; graph edges | Subject attribution; relationship context per subject |

Verification before starting: full regression **1112 passed** (M01–M06).

**Defect found in M05.** Behaviour data has hundreds of near-identical call records per person.
Entity resolution scored their mentions pairwise and wrote about 1.2 GB per run. It now collapses
mentions with an identical signature by a deterministic rule: the same normalized name and the same
identifier set, containing a strong identifier or a device, and not under an investigator
constraint. It also checks transitive consistency over distinct names. The run fell to 29 MB, and
all M05 tests and benchmarks are unchanged.

## 2. Pipeline

```mermaid
flowchart LR
  R[(records M02)] --> X[extract: subject per record,<br/>coverage-aware interval cells]
  E[(ER run M05)] --> X
  G[(graph M06)] --> C[graph context]
  X --> B[baselines]
  B --> D[count deviations<br/>robust z + Poisson, Bonferroni]
  X --> CP[change points<br/>Mann-Whitney, Bonferroni]
  X --> P[periodicity / sequences / co-variation]
  D --> A[alternative explanations:<br/>new evidence source, case-wide volume, gaps, short baseline]
  CP --> A
  A --> F[findings: statement, values, method,<br/>uncertainty, alternatives, evidence refs]
```

## 3. Features (M07.02)

Each record is attributed to the resolved person or organization of its acting party. If the source
names nobody, it is attributed to the identifier entity of its acting identifier. Features are
computed per subject and per interval (`day`, `week` or `month`; default `week`).

| Domain | Features |
|---|---|
| Communication | `calls`, `distinct_call_counterparts`, `mean_call_duration_seconds` (only in intervals with calls), `emails_sent`, `distinct_email_recipients`, `social_interactions` |
| Financial | `transactions`, `distinct_beneficiaries`, `amount_total:<CUR>`, `amount_max:<CUR>` (per currency, never converted) |
| Network | `network_sessions`, `distinct_ip_addresses` |
| Temporal profile | UTC hour histogram, weekday histogram, active days, night share, first and last seen |
| Graph context (M06) | degree and observed counterparts in the latest graph version |

Every feature cell keeps its value, the number of observations, and up to 50 record ids.

**Missing and incomplete observations:**
* An interval is covered for a domain only if the case holds evidence of that domain in it. An uncovered interval is missing, not zero.
* Edge intervals that the evidence covers only partly are excluded from baselines and tests.
* Undated records are counted per subject but kept out of the time series.

## 4. Methods (M07.03–M07.06)

| Analysis | Method | Guards |
|---|---|---|
| Baseline | first 50 % of covered, complete intervals (at least 4); n, median, MAD, mean, sd, quartiles, min, max; versioned id | `INSUFFICIENT_DATA` with a reason if too short or inactive |
| Count deviation | `EntityBaselineService.score_observation` robust z ≥ 3.5, **and** Poisson tail p × intervals < 0.01, **and** an absolute change ≥ 3 | value features are not tested per interval (§6) |
| Activity change | Mann-Whitney U over every split with ≥ 3 intervals per side, on ≥ 8 covered intervals; Bonferroni over splits < 0.01; median ratio ≥ 1.5 or ≤ 0.67 | — |
| Periodicity | hour and weekday chi-square against uniform (p < 0.001, with at least 24 and 14 events); lag-7 autocorrelation ≥ 0.5 of daily counts over ≥ 28 covered days | — |
| Recurring sequence | ordered counterpart pairs within 24 h on ≥ 3 distinct days; one-sided binomial test against the chance share; Bonferroni over pairs < 0.01 | temporal order only |
| Cross-domain co-variation | Spearman ρ ≥ 0.6, p < 0.01, over ≥ 8 shared intervals | correlation, not causation |

Alternative explanations are always listed. The finding becomes **UNCERTAIN** when the first one applies:
1. ≥ 30 % of the subject's records in the period come from an evidence source that contributed nothing to the baseline.
2. Case-wide volume in the domain changed by a similar factor at the same point.

Adjacent evidence gaps and short baselines are also stated.

## 5. Findings (M07.07)

Kinds: `BASELINE_DEVIATION`, `ACTIVITY_CHANGE`, `PERIODIC_ACTIVITY`, `RECURRING_SEQUENCE`,
`CROSS_DOMAIN_COVARIATION`. Status is `INFERRED` or `UNCERTAIN`.

Each finding carries:
* a human-readable `statement` and the feature `values`;
* the `method`, and the `uncertainty` (p-values, robust z, number of tests);
* `alternative_explanations`;
* `evidence_refs` (case, evidence, record, row SHA-256);
* the interpretation statement.

Interpretation:

> Behavioural observations describe recorded activity in the evidence of this case: frequencies,
> timing and changes. They are not assessments of character, intent, dangerousness or guilt, and a
> change in recorded activity may come from how the evidence was collected.

**Prohibited inference (M07.11).** The agent has no psychological profiling, protected-trait
inference, dangerousness scoring or criminality prediction. `guard_text` rejects any finding
containing such wording, for example "criminal", "dangerous", "personality", "religion", "caste",
"ethnicity", "gender" or "risk of offending".

## 6. Design decisions

1. **No per-interval test for value features.** With a baseline of about 8 intervals, a distribution-free tail bound for one extreme value is about 2/(n+1) before multiple testing, so no single-interval amount or duration can be called significant. Testing them anyway produced 5 false positives per 12 stable subjects in development. Value features are tested only for sustained change.
2. **Mean duration, not total duration.** Total duration only echoes call counts, and random low-count weeks caused false "decreases".
3. **Source-aware coverage check.** A new evidence source starting mid-case (a second operator) is the commonest cause of apparent behavioural change in seized data. Naming the source explains the uncertainty concretely.
4. **Statistics per subject.** Significance is corrected within each subject and feature, not across all subjects. The false-positive rate is therefore measured per subject (§7) and stated.

## 7. Incremental analysis and integration (M07.08–M07.09)

* Runs are immutable versions:
  * an unchanged input digest (ER output, record digest, graph version, parameters, version) returns the existing run;
  * otherwise features are re-extracted, which is linear and cheap;
  * a subject's analysis is reused when its feature series, record set and coverage are unchanged (`subjects_reused`).
* The agent pins the ER run version from the workflow's upstream and refuses stale input.
* It publishes `BEHAVIOUR_ANALYSIS_COMPLETED`: from the orchestrator inside workflows, or from the service when run directly, with `{behaviour_version, subjects, findings}`.
* Findings become workflow findings: `UNCERTAIN` ones require review, and evidence references are carried over.
* The shared context records the run under `agent_outputs.BEHAVIOUR_ANALYSIS`.
* Workflow parameter `behaviour_interval` is `day`, `week` or `month`.

## 8. Evaluation (synthetic; [M07_TEST_REPORT.md](../testing/M07_TEST_REPORT.md))

Five seeds per scenario. Each run has 12 stable, 3 increased (×3), 2 decreased (×0.2), 1 sparse and
1 sequence subject over 16 weeks.

| Scenario | Change detection | Stable subjects with an INFERRED change finding | Sequence recovered |
|---|---:|---:|---:|
| clean | 1.00 | 0.033 | 5/5 |
| CDR missing in weeks 5–6 | 0.72 | 0.017 | 5/5 |
| second operator from week 9 | 0.96 | 0.017 (others correctly UNCERTAIN) | 5/5 |
| smaller change (×2) | 0.96 | 0.033 | 5/5 |

## 9. Known limitations

* Times are UTC. The subject's time zone is unknown, so hour-of-day patterns may be shifted.
* Missing collection lowers detection power (0.72 with a two-week gap), which is the cost of never reading a gap as a decrease.
* Value features show sustained changes only; a single extreme transaction is a matter for the Anomaly Detection Agent (M08).
* There is no seasonality model beyond weekday mix and lag-7 periodicity. Long-term seasonality needs longer evidence windows.
* Synthetic evaluation only; real-world detection and false-positive rates are not established.
