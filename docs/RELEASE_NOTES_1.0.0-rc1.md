# TRINETRA 1.0.0-rc1 — release notes (release candidate)

**Date:** 2026-12-24. **Status:** release candidate for evaluation; **not published, not production-ready**.

**Identifiers:**
* Git tag `v1.0.0-rc1` (local; it is pushed only with authorization).
* Python package `1.0.0rc1`.
* Images `trinetra/api:1.0.0-rc1` and `trinetra/gateway:1.0.0-rc1`, built locally and not pushed to any
  registry.

## What it is

TRINETRA is a multi-agent digital forensic investigation platform built on DFAP. Ten catalogue agents run under
an orchestration engine:
* fusion;
* entity resolution;
* link analysis;
* behaviour;
* anomalies;
* timeline;
* LDRA with gap identification;
* evidence verification;
* reporting.

An investigation assistant and a 13-page Command Centre complete it. Every finding cites evidence, and
consequential steps need a designated human. See [ARCHITECTURE.md](ARCHITECTURE.md) and
[AGENT_ARCHITECTURE.md](AGENT_ARCHITECTURE.md).

## Validation summary

| Area | Result |
|---|---|
| Automated tests | See [FINAL_TEST_REPORT.md](FINAL_TEST_REPORT.md) |
| End-to-end investigation (21 steps, fictional fraud case) | 21/21 steps and 71/71 checks passed in-process and in the container deployment |
| Deployment | Clean-environment install reproduced; smoke test passed on the final images |
| Security | Self-assessment; no critical findings known ([SECURITY_REPORT.md](SECURITY_REPORT.md)) |
| Performance | [FINAL_BENCHMARK_REPORT.md](FINAL_BENCHMARK_REPORT.md) |

## Upgrade and installation

This is a new installation; there are no prior TRINETRA releases. Follow
[deployment/INSTALLATION_GUIDE.md](deployment/INSTALLATION_GUIDE.md). DFAP users keep their package, CLIs and
data formats.

## Known issues

See [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md). The most important:
* synthetic-only validation;
* the legacy LDRM demo key in git history (owner decision pending);
* single-node SQLite;
* TLS, alerting and hosted CI unverified;
* no language model validated in containers.
