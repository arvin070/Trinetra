"""Foundation freeze regression contracts; all mutable fixtures are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from dfap.api import app
from dfap import api_workspace as api
from dfap.graph import DFAPGraphService, PersistentGraphBackend
from dfap.features import DomainAnalyticsService
from dfap.pipeline import DFAPPipeline
from dfap.m3.pipeline import M3Pipeline
from dfap.schemas import resolved_identifiers
from dfap.wp4.timeline import TimelineService
from dfap.investigation.event_sourcing import EventStore, DecisionEvent, EventType, DecisionState
from dfap.investigation.workspace import InvestigationWorkspaceBackend
from dfap.investigation.four_domain_fixture import register_four_domain_fixture, FOUR_DOMAIN_CASE_ID
from dfap.investigation.agentic_orchestrator import AgenticInvestigationOrchestrator
from dfap.investigation.ollama_client import OllamaClient, OllamaUnavailableError
from scripts.foundation_audit import inspect_contracts


def test_existing_frozen_schema_and_every_source_row():
    report = inspect_contracts(Path('output'), Path('data/raw'))
    assert report['validation_passed'], report['checks']
    assert all(item['matches_frozen_manifest'] for item in report['artifacts'].values())


@pytest.mark.parametrize('module', ['wp1', 'm3'])
def test_frozen_writers_fail_before_mutation(tmp_path, module):
    frozen = tmp_path / 'output'
    frozen.mkdir()
    manifest = frozen / 'frozen_baseline_manifest.json'
    manifest.write_text('{}')
    with pytest.raises(FileExistsError, match='Frozen evidence'):
        if module == 'wp1':
            DFAPPipeline().run(str(tmp_path / 'missing'), str(frozen))
        else:
            M3Pipeline().run(str(tmp_path / 'missing'), str(frozen / 'm3'))
    assert manifest.read_text() == '{}'
    assert list(frozen.iterdir()) == [manifest]


def test_default_http_surface_fails_closed(monkeypatch):
    monkeypatch.delenv('DFAP_DEMO_MODE', raising=False)
    client = TestClient(app)
    for path in ('/api/v1/cases', '/api/v1/provenance/chain', '/api/v1/ldrm/requests'):
        assert client.get(path).status_code == 503
    assert client.post('/api/v1/ingest', json={}).status_code == 503
    assert client.get('/api/v1/health').status_code == 200


def test_demo_http_marks_results_and_does_not_enable_credentials(monkeypatch):
    monkeypatch.setenv('DFAP_DEMO_MODE', 'true')
    response = TestClient(app).get('/api/v1/does-not-exist', headers={'Origin': 'https://untrusted.test'})
    assert response.headers['X-DFAP-Evidence-Mode'] == 'SYNTHETIC_DEMO'
    assert 'access-control-allow-credentials' not in response.headers


@pytest.mark.parametrize('route', ['benchmark', 'prediction', 'translation'])
def test_failed_tools_never_return_invented_values(monkeypatch, route):
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic unavailable tool')
    if route in {'benchmark', 'prediction'}:
        monkeypatch.setattr(api, 'get_graph_ml', lambda: SimpleNamespace(
            get_latest_benchmark=broken, predict_relationship=broken))
    else:
        monkeypatch.setattr(api, 'get_language_service', lambda: SimpleNamespace(translate_and_validate=broken))
    with pytest.raises(HTTPException) as exc:
        if route == 'benchmark': api.get_graph_ml_benchmarks()
        elif route == 'prediction': api.predict_link(api.LinkPredictionRequest(source_id='SYN_A', target_id='SYN_B'))
        else: api.translate_investigation_text(api.TranslationRequestDTO(text='Synthetic text', target_lang='hi'))
    assert exc.value.status_code == 503


def test_benchmark_api_reports_actual_engine_metrics(monkeypatch):
    metrics = {'GraphSAGE': {'auroc': .61, 'f1': .42, 'latency_ms': 2.7}}
    monkeypatch.setattr(api, 'get_graph_ml', lambda: SimpleNamespace(get_latest_benchmark=lambda: {'models': metrics}))
    response = api.get_graph_ml_benchmarks()
    assert response['benchmarks'][0]['roc_auc'] == .61
    assert response['benchmarks'][0]['f1_score'] == .42
    assert response['benchmarks'][0]['latency_ms'] == 2.7


@pytest.fixture
def synthetic_backend(tmp_path):
    backend = InvestigationWorkspaceBackend(output_dir=str(tmp_path / 'output'),
        canonical_dir=str(tmp_path / 'canonical'), cases_dir=str(tmp_path / 'cases'))
    register_four_domain_fixture(backend)
    return backend


def test_risk_and_provenance_are_bound_to_actual_case(monkeypatch, synthetic_backend):
    monkeypatch.setattr(api, 'get_backend', lambda: synthetic_backend)
    result = api.get_case_risk(FOUR_DOMAIN_CASE_ID)
    lead = synthetic_backend.risk_engine.rank_findings(case_id=FOUR_DOMAIN_CASE_ID)[0]
    assert result['risk_index'] == lead.risk_score
    assert result['evidence_refs'] == lead.linked_evidence_ids
    chain = api.get_provenance_chain(FOUR_DOMAIN_CASE_ID)['chain']
    assert chain
    for item in chain:
        record = synthetic_backend.evidence_engine.get_evidence(item['id'])
        assert item['signature'] == record.evidence_hash
        assert item['source_file'] == record.source_file
        assert item['source_verification'].startswith('NOT_INDEPENDENTLY')
    with pytest.raises(HTTPException): api.get_case_risk('CASE-NOT-FOUND')
    with pytest.raises(HTTPException): api.get_provenance_chain('CASE-NOT-FOUND')


def test_request_listing_is_read_only_and_empty_is_honest(monkeypatch):
    repository = SimpleNamespace(list_requests=lambda: [])
    monkeypatch.setattr(api, 'get_ldrm', lambda: SimpleNamespace(repository=repository))
    assert api.list_ldrm_requests() == {'requests': [], 'count': 0}


def test_decision_log_filters_case(monkeypatch, tmp_path):
    store = EventStore(str(tmp_path / 'decisions.jsonl'))
    for case in ('CASE-SYN-A', 'CASE-SYN-B'):
        store.append_event(DecisionEvent(EventType.QUERY_ISSUED, 'synthetic-officer', case,
            'SYN_ENTITY', DecisionState.NONE, DecisionState.NONE, 'synthetic review'))
    monkeypatch.setattr(api, 'get_event_store', lambda: store)
    rows = api.get_decision_log('CASE-SYN-A')['events']
    assert len(rows) == 1 and rows[0]['case_id'] == 'CASE-SYN-A'


class SyntheticModel:
    def health_check(self): return {'status': 'OK', 'selected_model': 'synthetic-test-double'}
    def generate(self, **kwargs): return {'response': 'UNSUPPORTED_MODEL_ALLEGATION', 'model': 'synthetic-test-double'}


def test_model_prose_cannot_become_a_verified_claim(synthetic_backend):
    agent = AgenticInvestigationOrchestrator(synthetic_backend, ollama_client=SyntheticModel())
    result = agent.investigate('What is the status of this case?', case_id=FOUR_DOMAIN_CASE_ID)
    assert result.status == 'CONFLICTED'
    assert 'UNSUPPORTED_MODEL_ALLEGATION' not in result.answer
    assert result.evidence_refs and result.requires_human_review


@pytest.mark.parametrize('question,case_id', [('Find Sharma', None), ('What evidence?', 'CASE-UNKNOWN')])
def test_ambiguous_and_unknown_scope_do_not_execute_tools(synthetic_backend, question, case_id):
    agent = AgenticInvestigationOrchestrator(synthetic_backend, ollama_client=SyntheticModel())
    result = agent.investigate(question, case_id=case_id)
    assert result.status == 'UNAVAILABLE'
    assert not result.tool_trace and not result.evidence_refs
    assert not result.audit_verifiable


def test_ollama_timeout_is_explicit_unavailability(monkeypatch):
    def timeout(*args, **kwargs): raise TimeoutError('synthetic timeout')
    monkeypatch.setattr('dfap.investigation.ollama_client.urllib_request.urlopen', timeout)
    with pytest.raises(OllamaUnavailableError):
        OllamaClient(model='synthetic-test-model').generate('synthetic prompt')


def test_confirmed_aliases_preserve_schema_uncertainty_and_domain_events():
    entity = {'canonical_entity_id': 'ENT_SYNTHETIC', 'raw_identifier': 'SYN_PHONE',
              'identifier_type': 'PHONE', 'match_status': 'CONFIRMED',
              'evidence': json.dumps({'raw_identifiers': ['SYN_PHONE', 'SYN_HANDLE']})}
    assert resolved_identifiers(entity) == ['SYN_HANDLE', 'SYN_PHONE']
    assert resolved_identifiers({**entity, 'match_status': 'POSSIBLE'}) == ['SYN_PHONE']
    events = pd.DataFrame([{'event_id': 'EVT_SYNTHETIC', 'timestamp': '2026-01-01T00:00:00Z',
        'actor_id': 'SYN_HANDLE', 'target_id': None, 'event_type': 'SOCIAL', 'source_domain': 'SOCIAL',
        'sha256_hash': 'synthetic-not-a-source-hash', 'attributes': '{}'}])
    entities = pd.DataFrame([entity])
    graph = DFAPGraphService()
    graph.load_graph_from_dataframes(events, entities)
    assert graph.g.ecount() == 1
    features = DomainAnalyticsService(graph).m7_social_analytics()
    assert not features.empty
    assert features.iloc[0].evidence_refs == ['EVT_SYNTHETIC']
    assert len(TimelineService(events, entities).get_entity_timeline('ENT_SYNTHETIC')) == 1


def test_persistent_graph_wal_retains_full_durability(tmp_path):
    backend = PersistentGraphBackend(str(tmp_path / 'synthetic.sqlite'))
    try:
        assert backend.conn.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        assert backend.conn.execute('PRAGMA synchronous').fetchone()[0] == 2
    finally: backend.conn.close()


def test_fresh_four_domain_pipeline_traces_to_original_rows(tmp_path):
    from scripts.foundation_audit import run_scenario
    report = run_scenario(tmp_path / 'synthetic')
    assert report['domains'] == ['BANK', 'CDR', 'IPDR', 'SOCIAL']
    assert report['accepted_rows'] == 9
    assert report['rejected_rows'] == 4
    assert report['timeline_ordering_passed']
    assert report['traceability']['validation_passed'], report['traceability']['checks']
    for item in report['traceability']['features'].values():
        assert item['rows'] > 0
    for finding in report['traceability']['findings']:
        assert finding['event_ids'] and finding['evidence_refs']
