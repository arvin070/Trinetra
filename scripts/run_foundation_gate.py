"""Run the complete suite in a new disposable copy, preserving frozen originals."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from scripts.foundation_audit import environment, source_inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--ollama-url', default='http://127.0.0.1:11434')
    parser.add_argument('--ollama-model', default='qwen3-fast:8b')
    args = parser.parse_args()
    root = Path.cwd().resolve()
    destination = args.destination.resolve()
    if destination.exists():
        raise FileExistsError('Choose a new destination; existing runs are retained')
    destination.mkdir(parents=True)
    snapshot = destination / 'repository'
    shutil.copytree(root, snapshot, ignore=shutil.ignore_patterns(
        '.git', 'venv', '.venv', 'scratch', '__pycache__', '.pytest_cache', 'node_modules'))
    temporary = destination / 'tmp'
    temporary.mkdir()
    env = dict(os.environ, PYTHONHASHSEED='0', OMP_NUM_THREADS='2', MKL_NUM_THREADS='2',
               NUMBA_NUM_THREADS='2', TMPDIR=str(temporary), OLLAMA_BASE_URL=args.ollama_url,
               OLLAMA_MODEL=args.ollama_model)
    env['PATH'] = str(Path(sys.executable).parent) + os.pathsep + env.get('PATH', '')
    report = {'environment': environment(), 'inventory': source_inventory(snapshot),
              'ollama_url': args.ollama_url, 'ollama_model': args.ollama_model,
              'thread_limit': 2, 'results': {}}
    commands = {
        'python': [sys.executable, '-m', 'pytest', '-q', '--durations=30',
                   f'--junitxml={destination / "tests.xml"}', f'--basetemp={temporary / "pytest"}'],
        'node': ['npm', 'test'],
    }
    for name, command in commands.items():
        cwd = snapshot if name == 'python' else snapshot / 'frontend/chandiger hackathon/dfap-prototype'
        start = time.perf_counter()
        with (destination / f'{name}.log').open('w') as stream:
            result = subprocess.run(command, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)
        report['results'][name] = {'command': command, 'exit_code': result.returncode,
                                  'wall_seconds': time.perf_counter() - start}
        (destination / 'run.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report['results'], indent=2))
    raise SystemExit(any(result['exit_code'] for result in report['results'].values()))


if __name__ == '__main__':
    main()
