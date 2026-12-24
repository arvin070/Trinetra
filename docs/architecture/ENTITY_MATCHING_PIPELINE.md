# Entity matching pipeline (Module 05)

Code: `dfap/trinetra/resolution/{identifiers,similarity,blocking,core}.py`. Every step is
deterministic: the same records, decisions and parameters always produce byte-identical output
(tested with reversed input order).

```mermaid
flowchart TD
  A[records] --> N[normalization<br/>original + normalized + status + rules]
  N --> O[identifier units<br/>exact equality]
  N --> M[party mentions<br/>names + attributed identifiers]
  M --> U[identifier usage]
  M --> B[blocking]
  B --> D{deterministic rules}
  D -->|reviewed| V[VERIFIED_ASSOCIATION / REJECTED_MATCH]
  D -->|shared id, names disagree| CE[CONFLICTING_EVIDENCE]
  D -->|names disagree, nothing shared| RJ[REJECTED_MATCH compact]
  D --> FS[Fellegi-Sunter features]
  FS --> PO{decision policy}
  PO --> HC[HIGH_CONFIDENCE_CANDIDATE]
  PO --> AM[AMBIGUOUS_MATCH]
  PO --> IE[INSUFFICIENT_EVIDENCE]
  PO --> RJ2[REJECTED_MATCH]
  HC --> CL[clustering with transitive consistency]
  V --> CL
  CL --> P[profiles + conflicts + review queue]
```

## 1. Identifier normalization (`identifiers.py`)

| Kind | Rule | Examples |
|---|---|---|
| Phone | M02: separators removed, `00`→`+`, E.164 when a country code is present; with a declared `default_country_code` national numbers are completed and marked `ASSUMED`; NFKC (full-width digits) | `0044-20-7946-0958` → `+442079460958`; `5550101234` → kept, `ASSUMED` |
| E-mail | M02: angle-bracket display names removed, lower-cased; plus-tag stripping and provider dot-folding only when opted in (lossy, marked `ASSUMED`) | `Asha Rao <Asha.Rao@Example.TEST>` → `asha.rao@example.test` |
| IP | M02: `ipaddress` validation, canonical compressed IPv6, IPv4-mapped unwrapped, non-global noted | `2001:0db8::0001` → `2001:db8::1` |
| Device | MAC canonical `AA:BB:…`; IMEI 14–16 digits, Luhn checked (failure `AMBIGUOUS`, value kept) | |
| SIM | IMSI 14–15 digits (MCC reported); ICCID `89…` 18–22 digits with Luhn | |
| Account | whitespace and hyphens only (dots and underscores kept for UPI handles) | `ACC 7788-01` → `ACC778801` |
| Social | `@` removed, lower-cased, qualified by platform in the unit key | |
| Session / case identifier | NFKC, character allow-list, case kept by default | |
| Names | NFKC, zero-width removed, whitespace collapsed (display); folded key: case-fold, accents removed, punctuation removed | `Zoë Ångström` → key `zoe angstrom` |
| Timestamps | M02 `normalize_timestamp` unchanged (status `OK` / `ASSUMED` / `AMBIGUOUS` / `INVALID` / `MISSING`) | |

Every result carries `original`, `normalized`, `status`, `rules` (the rules applied, for
provenance), `note`, and `ownership = NOT_ESTABLISHED`.

## 2. Similarity features (`similarity.py`)

| Algorithm | Use |
|---|---|
| Jaro-Winkler (`dfap.linkage`, memoized) | primary name similarity; prefix-sensitive spelling variation |
| Levenshtein (normalized) | edit distance for typos |
| Token-sort | reordered names ("Rao Asha") |
| Token-set (Jaccard) | partial / extra tokens |
| Character bigram Dice | short names, OCR-like noise |
| Soundex | phonetic variants, also a blocking key |
| Transliteration key | romanization variants (`ph→f`, `sh→s`, `aa→a`, `ee→i`, doubled letters) |

All are reported per pair (`features[name].scores`). The decision uses one categorical name level:
* `EXACT`: equal after folding.
* `HIGH`: same tokens in any order, transliteration-equal, or Jaro-Winkler ≥ 0.93.
* `PARTIAL`: an initial compatible with a full given name, or Jaro-Winkler ≥ 0.85.
* `DISAGREE`: everything else.

`DISAGREE` explicitly covers the same surname with a different given-name initial, checked in any
token order ("relatives").

## 3. Candidate generation (`blocking.py`)

Strategies (configurable through `parameters.blocking`):

| Strategy | Key |
|---|---|
| `identifier` | the same attributed identifier (exact-key blocking) |
| `name_prefix` | surname prefix (4) and first initial (composite key) |
| `sorted_tokens` | sorted-token prefix (6) |
| `phonetic` | Soundex of the transliteration-keyed surname, plus first initial |
| `token` | rare-token index (tokens in ≤ 50 mentions) |

* **Bounded work:**
  * a block larger than `max_block_size` (200) is compared within a sorted-neighbourhood window (20) instead of all-pairs, and the exclusion is recorded with its size;
  * `max_pairs` (5M) caps the total, also recorded.
* **Time window:** optional `time_window_days`, off by default because identity does not expire. Recorded when it excludes pairs.
* **Incremental:** with `dirty`, only pairs touching changed mentions are emitted.
* **Explanations:** each pair carries up to six blocking keys.
* **Measured on labeled synthetic data:** candidate-generation recall 0.997 on 60-person runs, with about 93% of all pairs avoided. Results at scale are in the benchmark report.

## 4. Deterministic rules (applied before probabilistic scoring)

| Rule | Outcome |
|---|---|
| Investigator MERGE / ACCEPT, or fusion-review confirmation | `VERIFIED_ASSOCIATION` (rule `INVESTIGATOR_DECISION`, algorithm view kept as `algorithm_outcome`) |
| Investigator SPLIT / REJECT | `REJECTED_MATCH` (cannot-link; never re-merged by the algorithm) |
| Shared identifier and names disagree (Jaro-Winkler < 0.60) | `CONFLICTING_EVIDENCE`: a shared identifier, not one identity |
| Names disagree and nothing is shared | `REJECTED_MATCH`, kept compactly (`rejected_pairs`) |
| Only an IP address is shared (name not EXACT/HIGH) | `INSUFFICIENT_EVIDENCE`: an IP address alone never identifies a person |
| Only a partial name, nothing shared | `INSUFFICIENT_EVIDENCE` |
| Organizations | `EXACT` after legal-suffix normalization → `HIGH_CONFIDENCE_CANDIDATE`; `HIGH`/`PARTIAL` → `AMBIGUOUS_MATCH` |
| Identifier units | exact normalized equality only; national vs international variants → `POSSIBLE_SAME_IDENTIFIER` review, never auto-merged |

Identifier usage:
* The named users of each identifier are grouped by name compatibility. Several groups make a shared identifier.
* `CONCURRENT_SHARED_USE` when the groups' periods overlap, or are closer than `reassignment_min_gap_hours` (72).
* `SEQUENTIAL_POSSIBLE_REASSIGNMENT` otherwise. Across those periods the identifier is excluded from agreement (`excluded_identifiers`), and a `REASSIGNED_IDENTIFIER` conflict is raised.

## 5. Probabilistic linkage (Fellegi-Sunter, `dfap.linkage` formulation)

* **Weights:** agreement adds log2(m/u); disagreement adds log2((1−m)/(1−u)).
* **Posterior:** `model_posterior` = σ(log2-odds(prior) + Σ weights), with prior 0.02.

| Feature | Levels | m / u |
|---|---|---|
| name | EXACT / HIGH / PARTIAL / DISAGREE | (0.55, 0.002) / (0.25, 0.010) / (0.12, 0.040) / (0.08, 0.948) |
| strong identifier (phone, e-mail, account, handle, IMSI) | AGREE / DISAGREE / MISSING | (0.65, 0.0005) |
| device (IMEI, MAC, device id) | AGREE / DISAGREE / MISSING | (0.25, 0.004) |
| IP address | AGREE / DISAGREE / MISSING | (0.20, 0.030) |

* **No double counting:** name evidence is one feature even though six similarity scores are reported. Identifiers of one class count once (a phone and an IMSI from the same SIM are one strong-identifier agreement).
* **Missing attributes:** `MISSING` (weight 0) when either side lacks that class of identifier, so a missing value is never a disagreement.
* **Conflicting attributes:** both sides have identifiers of a class and none agree; listed in `conflicting_attributes`.

## 6. Decision policy `trinetra.er.policy.v1`

| Entity type | HIGH_CONFIDENCE_CANDIDATE (auto-merge) | AMBIGUOUS_MATCH (review) |
|---|---|---|
| PERSON | `model_posterior` ≥ 0.95 **and** a shared strong identifier (or an EXACT name with a shared device), name not DISAGREE | posterior ≥ 0.50, or an EXACT/HIGH name |
| ORGANIZATION | EXACT normalized name | HIGH or PARTIAL name |
| identifiers | exact normalized value | variant digits (one value without country code) |

Why these thresholds:
* They are the documented values the earlier resolver was validated with.
* On labeled synthetic data they gave 0 false merges across every run, including namesakes, households, joint accounts, NAT addresses and reassigned numbers (benchmark report).
* Auto-merge is gated on evidence type, not on a number alone, so it does not depend on the posterior being calibrated.
* Per-type thresholds live in `parameters.policy`, and the policy version is recorded in every run.

Probabilities:
* `model_posterior` is a model output under documented parameters, labeled `MODEL_POSTERIOR_UNCALIBRATED`.
* With a calibrator (`EntityResolutionService(calibrator=PlattCalibrator)`, fitted on labeled data), `calibrated_probability` is filled in and `probability_basis = CALIBRATED`.
* `probability` is a deprecated alias of `model_posterior`.

## 7. Clustering and canonicalization

1. Investigator must-links are applied first. A merge that conflicts with a later split is not applied, and is reported as `CONSTRAINT_CONFLICT`.
2. HIGH_CONFIDENCE candidates are merged in descending posterior order. Two clusters merge only if no cross pair is `CONFLICTING_EVIDENCE` and no cross pair of names disagrees (Jaro-Winkler < 0.60, or two full given names at level DISAGREE). Otherwise the pair becomes `AMBIGUOUS_MATCH` with rule `TRANSITIVE_CONSISTENCY_CHECK`, and a `TRANSITIVE_MERGE_REFUSED` conflict is raised. A~B and B~C never imply A~C unchecked.
3. Cannot-links always hold, at component level.
4. Canonical name rule, in order:
   1. investigator correction;
   2. most frequent;
   3. full form over initials;
   4. higher source reliability (FINANCIAL 5, CASE_EVIDENCE 4, CDR and IPDR 3, EMAIL 2, SOCIAL 1);
   5. longest;
   6. lexicographic.

   All other values are kept as alternatives.
5. Stable ids:
   * a new cluster keeps a previous entity's id when it holds more than half of that entity's members;
   * otherwise it gets a deterministic new id, and lineage records `MERGED` or `SPLIT_OR_RENAMED` with the predecessors;
   * an undo restores the original ids.

## 8. Incremental resolution

* **Change detection:** a mention digest covers name, attributed identifiers, time and identifier-usage context. Changed digests are "dirty".
* **Re-scoring:** blocking emits only pairs touching dirty mentions. The previous run's decisions (full and compact) are reused for the rest, if `er_version`, parameters and calibration are unchanged; otherwise the run falls back to full.
* **Everything else is recomputed** from those decisions: clustering, profiles, conflicts and review items.
* **Equivalence:** incremental output equals a full re-run (tested at service level, and at core level on 9,750 records with 2% new: identical partition, decisions and rejections).
* **History:** previous versions are preserved, review tasks are reopened when their evidence changes, and ENTITY_* events notify dependent agents.

## 9. Performance controls

* **Bounded comparison work:** blocking with windowed oversized blocks and a pair cap.
* **Memoization:** names, name levels, Jaro-Winkler and identifier classes are memoized (LRU, bounded).
* **Cheap rejections:** a fast path rejects the dominant case (names disagree, nothing shared) without computing feature scores, and stores it as `[a, b, posterior]`.
* **Optional parallel scoring:** `parameters.workers` (fork; chunked; output identical to serial).
* **Cancellation:** the cancel callback is checked every 2,000 pairs, and progress is reported.
