"""Repository secrets scan (program Module 15, M15.12). Standard library only.

Scans every file tracked by git (or a given directory) for credential patterns: private keys, cloud and
service API keys, bearer tokens, password/secret assignments with literal values, connection strings with
embedded passwords, and high-entropy assignments to secret-named variables. Test fixtures use clearly
synthetic values; those are recognised by an allow-list of markers and reported separately.

Exit code 1 when an unallowed finding exists. Findings show file, line and rule - never the matched value.

    python scripts/security/scan_secrets.py            # tracked files
    python scripts/security/scan_secrets.py --json
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("SLACK_TOKEN", re.compile(r"\bxox[abpors]-[A-Za-z0-9-]{10,}")),
    ("OPENAI_STYLE_KEY", re.compile(r"\bsk-(proj-|ant-)?[A-Za-z0-9_-]{20,}")),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("BEARER_LITERAL", re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{24,}")),
    ("URL_WITH_PASSWORD", re.compile(r"[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]{4,}@[^\s/]+", re.I)),
    ("SECRET_ASSIGNMENT", re.compile(
        r"""(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|audit[_-]?key)"""
        r"""\s*[:=]\s*['"]([^'"\s]{8,})['"]""")),
]
SKIP_DIRS = {".git", "venv", "node_modules", "__pycache__", ".pytest_cache"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".parquet", ".sqlite", ".sqlite3", ".db", ".zip", ".pkl",
               ".joblib", ".npy", ".npz", ".woff", ".woff2", ".ico", ".xlsx", ".docx", ".pt", ".onnx", ".gz"}
SYNTHETIC = re.compile(r"(?i)synthetic|example|fixture|dummy|placeholder|test|fake|mock|demo|changeme|<|\$\{|\{\{|"
                       r"your[_-]|xxx|redacted|not-a-real|sample")


def entropy(s: str) -> float:
    c = Counter(s)
    return -sum(n / len(s) * math.log2(n / len(s)) for n in c.values()) if s else 0.0


def files(root: Path):
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
        for name in out.decode().split("\0"):
            if name:
                yield root / name
    except (OSError, subprocess.CalledProcessError):
        for p in root.rglob("*"):
            if p.is_file() and not (set(p.parts) & SKIP_DIRS):
                yield p


def scan(root: Path = ROOT):
    findings = []
    for path in files(root):
        if path.suffix.lower() in SKIP_SUFFIX or not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = str(path.relative_to(root))
        for no, line in enumerate(text.splitlines(), 1):
            for rule, rx in RULES:
                m = rx.search(line)
                if not m:
                    continue
                value = m.group(m.lastindex or 0)
                if rule == "SECRET_ASSIGNMENT" and entropy(value) < 3.0:
                    continue
                allowed = bool(SYNTHETIC.search(line)) or "/tests/" in f"/{rel}" or rel.startswith("tests/")
                findings.append({"file": rel, "line": no, "rule": rule, "allowed_synthetic": allowed})
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan tracked files for credentials")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    found = scan()
    bad = [f for f in found if not f["allowed_synthetic"]]
    if a.json:
        print(json.dumps({"findings": found, "unallowed": len(bad)}, indent=1))
    else:
        for f in found:
            print(f"{'ALLOWED ' if f['allowed_synthetic'] else 'FINDING '} {f['file']}:{f['line']} {f['rule']}")
        print(f"{len(found)} match(es), {len(bad)} unallowed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
