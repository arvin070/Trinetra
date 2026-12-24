"""Read-only foundation audit and isolated synthetic pipeline benchmark.

Run from the repository root with its Python environment:
  python -m scripts.foundation_audit --report scratch/foundation/audit.json
  python -m scripts.foundation_audit --scenario scratch/foundation/scenario
Neither operation overwrites output/ or freezes newly generated artifacts.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import resource
import sys
import time

import pandas as pd
import pyarrow.parquet as pq

from dfap.provenance import compute_canonical_row_hash
from dfap.schemas import CANONICAL_COLUMNS, PROVENANCE_LEDGER_COLUMNS, RESOLVED_ENTITIES_COLUMNS
from dfap.wp4.contracts import load_frozen_manifest
from dfap.wp4.evidence import EvidenceEngine


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def environment():
    return {'python': sys.version, 'platform': platform.platform(),
            'packages': dict(sorted((d.metadata['Name'], d.version)
                                   for d in importlib.metadata.distributions()))}


def inspect_contracts(output: Path, raw: Path, *, verify_manifest=True):
    engine = EvidenceEngine(str(output), verify_frozen_manifest=verify_manifest)
    expected = load_frozen_manifest(str(output)) if verify_manifest else {}
    artifacts = {}
    for name, observed in engine.upstream_manifest.items():
        parquet = pq.ParquetFile(output / name)
        artifacts[name] = {
            'sha256': observed, 'expected_sha256': expected.get(name),
            'matches_frozen_manifest': observed == expected[name] if name in expected else None,
            'rows': parquet.metadata.num_rows,
            'schema': [{'name': f.name, 'type': str(f.type), 'nullable': f.nullable}
                       for f in parquet.schema_arrow],
        }
    column_checks = {
        'canonical_events.parquet': list(engine.df_events.columns) == CANONICAL_COLUMNS,
        'provenance_ledger.parquet': list(engine.df_prov.columns) == PROVENANCE_LEDGER_COLUMNS,
        'resolved_entities.parquet': list(engine.df_entities.columns) == RESOLVED_ENTITIES_COLUMNS,
    }
    rows, frames = [], {}
    for item in engine.df_prov.to_dict('records'):
        name, index = str(item['source_file']), int(item['source_row_index'])
        path = (raw / name).resolve()
        # Ledger paths are untrusted; only read direct source files in the chosen root.
        if path.parent != raw.resolve() or not path.is_file():
            rows.append({'source_file': name, 'row': index, 'status': 'SOURCE_UNAVAILABLE'})
            continue
        if name not in frames:
            if path.suffix == '.json':
                data = json.loads(path.read_text())
                frames[name] = pd.DataFrame(data if isinstance(data, list) else [data])
            else:
                frames[name] = pd.read_csv(path)
        frame = frames[name]
        verified = (0 <= index < len(frame) and compute_canonical_row_hash(
            name, index, frame.iloc[index].to_dict()) == item['sha256_hash'])
        rows.append({'source_file': name, 'row': index, 'evidence_ref': item['sha256_hash'],
                     'status': 'VERIFIED' if verified else 'MISMATCH'})
    findings = []
    for fid in sorted(engine.findings_by_id):
        try:
            chain = engine.get_evidence_chain(fid).to_dict()
            findings.append({'finding_id': fid, 'status': chain['evidence_status'],
                'event_ids': [e['event_id'] for e in chain['evidence_events']],
                'evidence_refs': [e['sha256_hash'] for e in chain['evidence_events']],
                'issues': chain['issues']})
        except Exception as exc:
            findings.append({'finding_id': fid, 'status': 'BROKEN',
                             'error_type': type(exc).__name__, 'error': str(exc)})
    event_ids = set(engine.df_events.event_id)
    feature_checks = {}
    for name in ('graph_features.parquet', 'telecom_features.parquet',
                 'financial_features.parquet', 'social_features.parquet'):
        frame = pd.read_parquet(output / name)
        broken = []
        for index, item in enumerate(frame.to_dict('records')):
            refs = item['evidence_refs']
            if isinstance(refs, str):
                refs = json.loads(refs)
            if set(refs) - event_ids:
                broken.append(index)
        feature_checks[name] = {'rows': len(frame), 'unresolved_reference_rows': broken}
    checks = {
        'exact_wp1_columns': all(column_checks.values()),
        'unique_event_ids': bool(engine.df_events.event_id.is_unique),
        'unique_provenance_hashes': bool(engine.df_prov.sha256_hash.is_unique),
        'event_provenance_exact_set': set(engine.df_events.sha256_hash) == set(engine.df_prov.sha256_hash),
        'all_raw_source_rows_verified': bool(rows) and all(r['status'] == 'VERIFIED' for r in rows),
        'all_findings_fully_evidenced': bool(findings) and all(f['status'] == 'FULLY_EVIDENCED' for f in findings),
        'all_feature_refs_resolve': all(not v['unresolved_reference_rows'] for v in feature_checks.values()),
    }
    return {'artifacts': artifacts, 'checks': checks, 'raw_source_rows': rows,
            'source_files': {name: digest(raw / name) for name in frames},
            'findings': findings, 'features': feature_checks,
            'validation_passed': all(checks.values())}


def source_inventory(root):
    result = []
    for directory in ('dfap', 'tests', 'scripts', 'docs', 'frontend'):
        for path in sorted((root / directory).rglob('*')):
            if (not path.is_file() or any(p in {'__pycache__', 'node_modules'} for p in path.parts)
                    or path.is_relative_to(root / 'docs/foundation')):
                continue
            item = {'path': str(path.relative_to(root)), 'bytes': path.stat().st_size,
                    'sha256': digest(path)}
            if path.suffix == '.py':
                tree = ast.parse(path.read_text())
                item['definitions'] = [{'name': node.name, 'line': node.lineno,
                                         'kind': type(node).__name__}
                                        for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
            result.append(item)
    return result


def run_scenario(destination):
    from generate_sample_data import generate_sample_datasets
    from dfap.pipeline import DFAPPipeline
    from dfap.graph import DFAPGraphService
    from dfap.features import DomainAnalyticsService
    from dfap.m3.pipeline import M3Pipeline
    from dfap.wp4.service import WP4Service
    if destination.exists():
        raise FileExistsError('Use a new scenario directory; never overwrite evidence')
    destination.mkdir(parents=True)
    raw, output = destination / 'raw', destination / 'output'
    timings = {}
    generate_sample_datasets(output_dir=str(raw))
    start = time.perf_counter()
    summary = DFAPPipeline().run(str(raw), str(output))
    timings['M01_M03_seconds'] = time.perf_counter() - start
    start = time.perf_counter()
    graph = DFAPGraphService()
    graph.load_graph_from_parquet(str(output / 'canonical_events.parquet'), str(output / 'resolved_entities.parquet'))
    analytics = DomainAnalyticsService(graph)
    for name, frame in (
        ('graph_features.parquet', analytics.extract_graph_features()),
        ('telecom_features.parquet', analytics.m5_telecom_analytics()),
        ('financial_features.parquet', analytics.m6_financial_analytics()),
        ('social_features.parquet', analytics.m7_social_analytics()),
    ):
        frame.sort_values(['entity_id', 'feature_name']).reset_index(drop=True).to_parquet(output / name, index=False)
    timings['M04_M07_seconds'] = time.perf_counter() - start
    start = time.perf_counter()
    M3Pipeline(random_state=42).run(str(output), str(output / 'm3'))
    timings['M08_M11_seconds'] = time.perf_counter() - start
    start = time.perf_counter()
    traceability = inspect_contracts(output, raw, verify_manifest=False)
    wp4 = WP4Service(data_dir=str(output), verify_frozen_manifest=False)
    timeline_checks = []
    for entity in pd.read_parquet(output / 'resolved_entities.parquet').canonical_entity_id.unique():
        timeline = wp4.get_entity_timeline(entity)
        keys = [(event['timestamp'], event['event_id']) for event in timeline]
        timeline_checks.append(keys == sorted(keys))
    timings['M12_M13_seconds'] = time.perf_counter() - start
    return {'scenario': 'GENERATED_SYNTHETIC_FOUR_DOMAIN_PIPELINE',
            'accepted_rows': summary['accepted_rows'], 'rejected_rows': summary['rejected_rows'],
            'domains': sorted(pd.read_parquet(output / 'canonical_events.parquet').source_domain.unique().tolist()),
            'timings': timings, 'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            'timeline_ordering_passed': all(timeline_checks), 'traceability': traceability,
            'scope': 'Actual M01-M13 pipeline; no LLM or fabricated demo finding included.'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--report', type=Path, default=Path('scratch/foundation/audit.json'))
    parser.add_argument('--scenario', type=Path)
    args = parser.parse_args()
    report = {'environment': environment()}
    if args.scenario:
        report['scenario'] = run_scenario(args.scenario)
    else:
        report['contracts'] = inspect_contracts(Path('output'), Path('data/raw'))
        report['inventory'] = source_inventory(Path.cwd())
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True))
    print('Audit report:', args.report)


if __name__ == '__main__':
    main()
