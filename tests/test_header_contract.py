# Author: Sam Roger X
# Component: DFAP WP1 - Data & Entity Research

import glob
import re

AUTHOR_RE = re.compile(r"^# Author:\s*\S")
COMPONENT_RE = re.compile(r"^# Component:\s*\S")
HEADER_RE = re.compile(r"^# (Author|Component):")


def test_header_contract():
    """Verifies that every Python file carrying a header block has a complete one.

    Files without any header block are not checked. A headed file (one with an
    '# Author:' or '# Component:' line in its first 10 lines) must have both
    lines, each with a non-empty value.
    """
    python_files = glob.glob("**/*.py", recursive=True)
    headed_files = 0
    failing_files = []

    for fpath in python_files:
        if "venv" in fpath or ".gemini" in fpath:
            continue

        with open(fpath, "r", encoding="utf-8") as fh:
            lines = [line.strip() for line in fh.readlines()[:10]]

        if not any(HEADER_RE.match(line) for line in lines):
            continue
        headed_files += 1

        has_author = any(AUTHOR_RE.match(line) for line in lines)
        has_component = any(COMPONENT_RE.match(line) for line in lines)
        if not (has_author and has_component):
            failing_files.append(fpath)

    assert headed_files > 0, "No headed Python files found; is the test running from the repo root?"
    assert not failing_files, f"Header contract failed for files: {failing_files}"
