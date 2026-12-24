"""Module 18 end-to-end suite: the complete 21-step investigation on the fictional fraud case.

Runs ``dfap.trinetra.demo.final_validation`` in-process against the production entry point
(``dfap.trinetra.serve``: local identity, encrypted evidence, HMAC audit), through the HTTP API only.
Synthetic data only; the dataset is fictional (``dfap.trinetra.demo.fraud_case``).
"""
from __future__ import annotations

import base64
import os
import secrets

import pytest
from fastapi.testclient import TestClient

from dfap.trinetra.demo import fraud_case

PASSWORD = "Synthetic-Bootstrap-Passw0rd!"


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("final")
    sec = tmp / "secrets"
    sec.mkdir()
    files = {"audit_key": secrets.token_urlsafe(48),
             "evidence_keys": "k1:" + base64.b64encode(secrets.token_bytes(32)).decode(),
             "backup_keys": "b1:" + base64.b64encode(secrets.token_bytes(32)).decode(),
             "metrics_token": secrets.token_urlsafe(24), "admin_pw": PASSWORD}
    for name, value in files.items():
        (sec / name).write_text(value)
        os.chmod(sec / name, 0o600)
    (tmp / "data").mkdir()
    env = {"TRINETRA_DATA_DIR": str(tmp / "data"), "TRINETRA_DATABASE_PATH": str(tmp / "data" / "t.sqlite3"),
           "TRINETRA_AUDIT_KEY_FILE": str(sec / "audit_key"), "TRINETRA_EVIDENCE_KEY_FILE": str(sec / "evidence_keys"),
           "TRINETRA_BACKUP_KEY_FILE": str(sec / "backup_keys"),
           "TRINETRA_METRICS_TOKEN_FILE": str(sec / "metrics_token"),
           "TRINETRA_BOOTSTRAP_ADMIN_USERNAME": "admin", "TRINETRA_BOOTSTRAP_ADMIN_PASSWORD_FILE": str(sec / "admin_pw"),
           "TRINETRA_REQUIRE_ENCRYPTION_AT_REST": "true", "TRINETRA_ISOLATE_PARSING": "false",
           "TRINETRA_LOGIN_RATE_PER_MINUTE": "200", "TRINETRA_API_RATE_PER_MINUTE": "5000"}
    saved = {k: v for k, v in os.environ.items() if k.startswith("TRINETRA_")}
    for k in saved:
        del os.environ[k]
    os.environ.update(env)
    from dfap.trinetra.config import reset_settings
    reset_settings()
    from dfap.trinetra.demo.client import InProcessApi
    from dfap.trinetra.demo.final_validation import run
    from dfap.trinetra.serve import app, build
    services = build()
    try:
        client = TestClient(app(services))
        result = run(InProcessApi(client), PASSWORD, log=lambda m: None)
        metrics = client.get("/metrics", headers={"Authorization": f"Bearer {files['metrics_token']}"}).text
        yield result, metrics, services
    finally:
        services.engine.shutdown()
        services.orchestration.close()
        for k in env:
            os.environ.pop(k, None)
        os.environ.update(saved)
        reset_settings()


def test_all_21_steps_pass(outcome):
    result, _, _ = outcome
    assert [s["step"] for s in result["steps"]] == list(range(1, 22))
    assert result["failures"] == [], result["failures"]
    assert result["ok"] is True


@pytest.mark.parametrize("n", range(1, 22))
def test_step_checks(outcome, n):
    step = next(s for s in outcome[0]["steps"] if s["step"] == n)
    assert step["checks"] and all(step["checks"].values()), (step["title"], step["checks"])


def test_planted_patterns_are_found_and_namesakes_kept_apart(outcome):
    steps = {s["step"]: s for s in outcome[0]["steps"]}
    assert {"TRANSACTION_BURST", "PASS_THROUGH"} <= set(steps[9]["detail"]["detectors_fired"])
    assert steps[6]["detail"]["ravi_kumar_entities"] == 2            # two different fictional people
    assert not any(all("Ravi Kumar" in n for n in pair) and len(pair) == 2 and pair[0] != pair[1]
                   for pair in steps[6]["detail"]["proposals"])
    assert steps[16]["detail"]["scope"]["out_of_scope"] >= 1          # flagged, not dropped


def test_every_agent_ran_through_orchestration(outcome):
    _, metrics, services = outcome
    rows = services.repository.connection.execute(
        "SELECT DISTINCT agent_id FROM trinetra_tasks WHERE agent_id IS NOT NULL").fetchall()
    agents = {r[0] for r in rows}
    for needed in ("FUSION", "ENTITY", "LINK", "BEHAVIOUR", "ANOMALY", "TIMELINE", "VERIFICATION", "REPORT"):
        assert any(needed in a for a in agents), (needed, sorted(agents))
    assert 'trinetra_workflows{status="COMPLETED"}' in metrics


def test_dataset_is_fictional_and_deterministic():
    a, truth = fraud_case.generate()
    b, _ = fraud_case.generate()
    assert {k: v[0] for k, v in a.items()} == {k: v[0] for k, v in b.items()}
    blob = b"".join(v[0] for v in a.values())
    assert b"+1555" in blob and b"example.test" in blob and b"@gmail" not in blob
    assert truth["gap_days"] and truth["burst"] and truth["pass_through"]
