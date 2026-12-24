"""Knowledge graph routes (program Module 06), mounted by ``dfap.trinetra.api.create_app``.

Every route authenticates, authorizes the case, is rate limited and is written to the graph query audit.
"""
from __future__ import annotations

import hashlib

from fastapi import Header, Query
from starlette.concurrency import run_in_threadpool

API = "/api/trinetra/v1"


def _statuses(value: str | None):
    return tuple(s.strip().upper() for s in value.split(",") if s.strip()) if value else None


def mount_graph(app, graph, *, token, json_body, limiter):
    def cred(authorization):
        value = token(authorization)
        limiter.check(hashlib.sha256(value.encode()).hexdigest())
        return value

    base = f"{API}/cases/{{case_id}}/graph"

    @app.post(f"{base}/build", status_code=201, tags=["knowledge-graph"])
    async def build(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.build, credential=cred(authorization), case_id=case_id)

    @app.get(base, tags=["knowledge-graph"])
    async def summary(case_id: str, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.summary, credential=cred(authorization), case_id=case_id, version=version)

    @app.get(f"{base}/versions", tags=["knowledge-graph"])
    async def versions(case_id: str, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.versions, credential=cred(authorization), case_id=case_id)

    @app.get(f"{base}/diff", tags=["knowledge-graph"])
    async def diff(case_id: str, from_version: int = Query(alias="from"), to_version: int = Query(alias="to"),
                   authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.diff, credential=cred(authorization), case_id=case_id,
                                       from_version=from_version, to_version=to_version)

    @app.get(f"{base}/nodes", tags=["knowledge-graph"])
    async def nodes(case_id: str, node_type: str | None = None, q: str | None = None, offset: int = 0,
                    limit: int = 100, version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.search_nodes, credential=cred(authorization), case_id=case_id,
                                       node_type=node_type, q=q, offset=offset, limit=limit, version=version)

    @app.get(f"{base}/nodes/{{node_id}}", tags=["knowledge-graph"])
    async def node(case_id: str, node_id: str, version: int | None = None,
                   authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.node, credential=cred(authorization), case_id=case_id, node_id=node_id,
                                       version=version)

    @app.get(f"{base}/edges", tags=["knowledge-graph"])
    async def edges(case_id: str, edge_type: str | None = None, status: str | None = None,
                    node_id: str | None = None, offset: int = 0, limit: int = 100, version: int | None = None,
                    authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.search_edges, credential=cred(authorization), case_id=case_id,
                                       edge_type=edge_type, status=status, node_id=node_id, offset=offset,
                                       limit=limit, version=version)

    @app.get(f"{base}/edges/{{edge_id}}", tags=["knowledge-graph"])
    async def edge(case_id: str, edge_id: str, version: int | None = None,
                   authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.edge, credential=cred(authorization), case_id=case_id, edge_id=edge_id,
                                       version=version)

    @app.get(f"{base}/neighborhood", tags=["knowledge-graph"])
    async def neighborhood(case_id: str, node_id: str, depth: int = 1, statuses: str | None = None,
                           max_nodes: int = 500, start: str | None = None, end: str | None = None,
                           version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.neighborhood, credential=cred(authorization), case_id=case_id,
                                       node_id=node_id, depth=depth, statuses=_statuses(statuses),
                                       max_nodes=max_nodes, start=start, end=end, version=version)

    @app.get(f"{base}/path", tags=["knowledge-graph"])
    async def path(case_id: str, source: str, target: str, max_depth: int = 4, statuses: str | None = None,
                   version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.path, credential=cred(authorization), case_id=case_id, source=source,
                                       target=target, max_depth=max_depth, statuses=_statuses(statuses),
                                       version=version)

    @app.get(f"{base}/analytics", tags=["knowledge-graph"])
    async def analytics(case_id: str, metric: str = "centrality", statuses: str | None = None,
                        start: str | None = None, end: str | None = None, top: int = Query(default=25, ge=1, le=1000),
                        version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.analytics, credential=cred(authorization), case_id=case_id,
                                       metric=metric, statuses=_statuses(statuses), start=start, end=end, top=top,
                                       version=version)

    @app.get(f"{base}/timeline", tags=["knowledge-graph"])
    async def timeline(case_id: str, bucket: str = "week", statuses: str | None = None, start: str | None = None,
                       end: str | None = None, version: int | None = None,
                       authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.timeline, credential=cred(authorization), case_id=case_id, bucket=bucket,
                                       statuses=_statuses(statuses), start=start, end=end, version=version)

    @app.get(f"{base}/sequences", tags=["knowledge-graph"])
    async def sequences(case_id: str, window_hours: float = 24, statuses: str | None = None,
                        version: int | None = None, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.sequences, credential=cred(authorization), case_id=case_id,
                                       window_hours=window_hours, statuses=_statuses(statuses), version=version)

    @app.get(f"{base}/visualization", tags=["knowledge-graph"])
    async def visualization(case_id: str, node_id: str | None = None, depth: int = 1, statuses: str | None = None,
                            max_nodes: int = 300, version: int | None = None, include_record_ids: bool = True,
                            authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.visualization, credential=cred(authorization), case_id=case_id,
                                       node_id=node_id, depth=depth, statuses=_statuses(statuses),
                                       max_nodes=max_nodes, version=version, include_record_ids=include_record_ids)

    @app.get(f"{base}/query-audit", tags=["knowledge-graph"])
    async def query_audit(case_id: str, limit: int = 100, authorization: str | None = Header(default=None)):
        return await run_in_threadpool(graph.query_audit, credential=cred(authorization), case_id=case_id,
                                       limit=limit)
