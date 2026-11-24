"""Query planner: chooses the cheapest valid route for each probe."""

from __future__ import annotations

import time

from sqlglot.errors import ParseError

from agentq.api.models import Hint, ProbeRequest, ProbeResponse
from agentq.cache.base import CacheBackend, CacheMeta
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.config import Settings
from agentq.engine.adapter import QueryResult, QueryTimeoutError
from agentq.engine.exact import ExactEngine
from agentq.feedback.responder import build_error_response, build_ok_response
from agentq.planner.cost import CostEstimator
from agentq.planner.parser import parse_and_normalize


class QueryPlanner:
    """Routes probes across schema facts, cache, approximate engine, exact engine, and sandbox."""

    def __init__(
        self,
        settings: Settings,
        cache: CacheBackend,
        schema_facts: SchemaFactsStore,
        cost_estimator: CostEstimator,
        exact_engine: ExactEngine,
    ) -> None:
        self.settings = settings
        self.cache = cache
        self.schema_facts = schema_facts
        self.cost_estimator = cost_estimator
        self.exact_engine = exact_engine

    @staticmethod
    def _full_cache_key(query_hash: str, precision: str, sample_rate: float, max_rows: int) -> str:
        return f"full:{query_hash}:{precision}:{sample_rate:.4f}:{max_rows}"

    def _is_schema_question(self, req: ProbeRequest) -> bool:
        if not req.sql.strip() and req.intent.strip():
            return True
        return False

    def _answer_schema_question(self, req: ProbeRequest, t0: float) -> ProbeResponse:
        matches = self.schema_facts.search(req.intent)
        if not matches:
            matches = list(self.schema_facts.get_all().values())
        rows = [
            [
                m.name,
                m.row_count,
                ", ".join(m.column_names()[:8]),
                ", ".join(f"{fk.column}->{fk.ref_table}" for fk in m.foreign_keys),
            ]
            for m in matches
        ]
        qr = QueryResult(
            columns=["table_name", "row_count", "sample_columns", "foreign_keys"],
            rows=rows,
            row_count=len(rows),
            truncated=False,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
        return build_ok_response(
            query_result=qr,
            label="schema",
            route="schema",
            db_queries=0,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            planner_note="Answered from in-memory schema facts (0 DB queries)",
        )

    def handle_probe(self, req: ProbeRequest) -> ProbeResponse:
        """Plan and execute a ProbeRequest."""
        t0 = time.perf_counter()

        if self._is_schema_question(req):
            return self._answer_schema_question(req, t0)

        try:
            parsed = parse_and_normalize(req.sql)
        except ParseError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[Hint(kind="syntax_error", message=str(exc))],
                elapsed_ms=elapsed_ms,
                db_queries=0,
            )

        # 1. Full-query cache lookup (exact results can satisfy explore or exact)
        exact_key = self._full_cache_key(
            parsed.query_hash, "exact", 1.0, req.options.max_rows
        )
        cached_exact = self.cache.get(exact_key)
        if cached_exact is not None:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_ok_response(
                query_result=cached_exact.value,
                label="cached-exact",
                route="cache",
                db_queries=0,
                elapsed_ms=elapsed_ms,
                planner_note=f"Full-query cache hit ({parsed.query_hash})",
            )

        if req.mode == "explore":
            approx_key = self._full_cache_key(
                parsed.query_hash,
                "approximate",
                req.options.sample_rate,
                req.options.max_rows,
            )
            cached_approx = self.cache.get(approx_key)
            if cached_approx is not None:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                qr, approx_block = cached_approx.value
                return build_ok_response(
                    query_result=qr,
                    label="cached-approximate",
                    route="cache",
                    db_queries=0,
                    elapsed_ms=elapsed_ms,
                    approximation=approx_block,
                    planner_note=f"Full-query approximate cache hit ({parsed.query_hash})",
                )

        # 2. Execute via exact engine (Phase 3; later phases add sample/fragment/sandbox)
        try:
            qr = self.exact_engine.run(
                parsed.normalized_sql,
                max_rows=req.options.max_rows,
                timeout_s=req.options.timeout_s,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.cache.put(
                exact_key,
                qr,
                CacheMeta(
                    tables=parsed.tables,
                    precision="exact",
                    sample_rate=1.0,
                    ttl_s=self.settings.cache_ttl_s,
                ),
            )
            return build_ok_response(
                query_result=qr,
                label="exact",
                route="exact",
                db_queries=1,
                elapsed_ms=elapsed_ms,
                planner_note=f"Exact execution (cached under {parsed.query_hash})",
            )
        except QueryTimeoutError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[
                    Hint(
                        kind="timeout",
                        message=str(exc),
                        suggestion="Add a WHERE filter, LIMIT, or use mode='explore'.",
                    )
                ],
                elapsed_ms=elapsed_ms,
                db_queries=1,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[Hint(kind="db_error", message=str(exc))],
                elapsed_ms=elapsed_ms,
                db_queries=1,
            )
