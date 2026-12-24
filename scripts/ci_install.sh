#!/usr/bin/env bash
# Create the pinned development environment on a clean machine (CI and release workflows).
#
# requirements-lock.txt pins torch==2.15.0+cpu, a CPU build published only on the PyTorch index. Adding that
# index for the whole lock makes uv take *every* package from the first index that has it (the PyTorch index
# mirrors older certifi, numpy, ...), and --index-strategy unsafe-best-match would reopen dependency
# confusion. So: everything else from PyPI, then torch alone from the PyTorch CPU index without dependencies
# (its dependencies are already pinned in the lock).
set -euo pipefail
VENV=${1:-venv}
TORCH_INDEX=https://download.pytorch.org/whl/cpu
cd "$(dirname "$0")/.."

uv python install 3.13
uv venv "$VENV" --python 3.13
torch=$(grep -E '^torch==' requirements-lock.txt)
grep -vE '^torch==' requirements-lock.txt > "$VENV/lock-without-torch.txt"
uv pip install --python "$VENV/bin/python" -r "$VENV/lock-without-torch.txt" -r requirements-dev.txt
uv pip install --python "$VENV/bin/python" --no-deps --index-url "$TORCH_INDEX" "$torch"
"$VENV/bin/python" -c "import torch, fastapi, cryptography; print('environment OK, torch', torch.__version__)"
