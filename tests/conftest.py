"""Shared pytest configuration.

``requires_ollama``: a test exercises a live local LLM through Ollama (narrative generation, translation, the
legacy agentic copilot). It runs wherever an Ollama server answers (``OLLAMA_BASE_URL``, default
http://localhost:11434) and is reported as SKIPPED - never as passed - where none does, for example on hosted CI
runners. Nothing else is skipped automatically.
"""
from __future__ import annotations

import json
import os
import urllib.request

import pytest

_OLLAMA = None


def _ollama_reachable() -> bool:
    global _OLLAMA
    if _OLLAMA is None:
        base = (os.environ.get("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
        try:
            with urllib.request.urlopen(base + "/api/tags", timeout=2) as r:
                _OLLAMA = r.status == 200 and isinstance(json.loads(r.read()).get("models"), list)
        except Exception:   # noqa: BLE001 - any failure means "not reachable"
            _OLLAMA = False
    return _OLLAMA


def pytest_configure(config):
    config.addinivalue_line("markers", "requires_ollama: needs a reachable local Ollama server with a model")


def pytest_collection_modifyitems(config, items):
    needing = [i for i in items if i.get_closest_marker("requires_ollama")]
    if needing and not _ollama_reachable():
        skip = pytest.mark.skip(reason="requires a local Ollama server (OLLAMA_BASE_URL); none is reachable")
        for item in needing:
            item.add_marker(skip)
