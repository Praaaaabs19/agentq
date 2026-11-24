"""Query planner: chooses the cheapest valid route for each probe."""

from __future__ import annotations

import time
from typing import Literal

from sqlglot.errors import ParseError

from agentq.api.models import Hint, ProbeRequest, ProbeResponse
from agentq.cache.base import CacheBackend, CacheMeta
from agentq.cache.fragment_store import FragmentStore
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.config import Settings
from agentq.engine.adapter import DBAdapter, QueryResult, QueryTimeoutError
from agentq.engine.approximate import ApproximateEngine, ApproxOutcome
from agentq.engine.exact import ExactEngine
from agentq.feedback.hints import (
    cost_advisory_hints,
    suggest_for_db_error,
    suggest_for_syntax_error,
    try_auto_fix_identifier,
)
from agentq.feedback.responder import build_error_response, build_ok_response
from agentq.planner.cost import CostEstimator
from agentq.planner.decompose import decompose_query
from agentq.planner.parser import parse_and_normalize
from agentq.sandbox.manager import SandboxManager, SandboxValidationError


class QueryPlanner:
    """Routes probes across schema facts, cache, fragments, approximate, exact, and sandbox."""

    def __init__(
        self,
        settings: Settings,
        adapter: DBAdapter,
        cache: CacheBackend,
        fragment_store: FragmentStore,
        schema_facts: SchemaFactsStore,
        cost_estimator: CostEstimator,
        exact_engine: ExactEngine,
        approx_engine: ApproximateEngine,
        sandbox_manager: SandboxManager,
    ) -> None:
        self.settings = settings
        self.adapter = adapter
        self.cache = cache
        self.fragment_store = fragment_store
        self.schema_facts = schema_facts
        self.cost_estimator = cost_estimator
        self.exact_engine = exact_engine
        self.approx_engine = approx_engine
        self.sandbox_manager = sandbox_manager

    @staticmethod
    def _full_cache_key(query_hash: str, precision: str, sample_rate: float, max_rows: int) -> str:
        return f"full:{query_hash}:{precision}:{sample_rate:.4f}:{max_rows}"

    def _is_schema_question(self, req: ProbeRequest) -> bool:
        return not req.sql.strip() and bool(req.intent.strip())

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

    def _low_conf_hints(self, outcome: ApproxOutcome) -> list[Hint]:
        if not outcome.approximation.low_confidence_groups:
            return []
        return [
            Hint(
                kind="low_confidence",
                message=(
                    "Some groups have < 30 sampled rows: "
                    + ", ".join(outcome.approximation.low_confidence_groups[:5])
                ),
                suggestion="Re-run with mode='exact' if these groups are critical.",
            )
        ]

    def _handle_what_if(self, req: ProbeRequest, t0: float) -> ProbeResponse:
        statements = req.what_if.statements if req.what_if else []
        try:
            qr, db_queries = self.sandbox_manager.run_what_if(
                sql=req.sql,
                statements=statements,
                max_rows=req.options.max_rows,
                timeout_s=req.options.timeout_s,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_ok_response(
                query_result=qr,
                label="sandbox",
                route="sandbox",
                db_queries=db_queries,
                elapsed_ms=elapsed_ms,
                planner_note=(
                    f"Executed in isolated sandbox ({len(statements)} what-if statement(s), "
                    "rolled back)"
                ),
            )
        except SandboxValidationError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[
                    Hint(
                        kind="sandbox_validation",
                        message=str(exc),
                        suggestion=(
                            "Only INSERT/UPDATE/DELETE statements and a SELECT query are allowed."
                        ),
                    )
                ],
                elapsed_ms=elapsed_ms,
                db_queries=0,
                route="sandbox",
            )
        except QueryTimeoutError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[Hint(kind="timeout", message=str(exc))],
                elapsed_ms=elapsed_ms,
                db_queries=1,
                route="sandbox",
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=[Hint(kind="db_error", message=str(exc))],
                elapsed_ms=elapsed_ms,
                db_queries=1,
                route="sandbox",
            )

    def handle_probe(self, req: ProbeRequest) -> ProbeResponse:
        """Plan and execute a ProbeRequest."""
        t0 = time.perf_counter()

        if self._is_schema_question(req):
            return self._answer_schema_question(req, t0)

        if req.mode == "what-if":
            return self._handle_what_if(req, t0)

        try:
            parsed = parse_and_normalize(req.sql)
        except ParseError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return build_error_response(
                hints=suggest_for_syntax_error(exc),
                elapsed_ms=elapsed_ms,
                db_queries=0,
            )

        frags = decompose_query(parsed.normalized_sql)

        # 1. Full-query cache lookup (exact results can satisfy explore or exact)
        exact_key = self._full_cache_key(
            parsed.query_hash, "exact", 1.0, req.options.max_rows
        )
        if self.settings.enable_cache:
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

        if req.mode == "explore" and self.settings.enable_approx:
            approx_key = self._full_cache_key(
                parsed.query_hash,
                "approximate",
                req.options.sample_rate,
                req.options.max_rows,
            )
            if self.settings.enable_cache:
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

            fallback_reason = self.approx_engine.should_fallback_exact(
                parsed, self.settings.small_table_threshold
            )
            if fallback_reason is None:
                # 2. Join-subtree fragment match (approximate)
                if self.settings.enable_fragments and frags.has_joins and frags.join_hash:
                    jf = self.fragment_store.get_join_fragment(
                        frags.join_hash, "approximate", 0.05
                    )
                    if jf is not None:
                        out = self.fragment_store.execute_on_join_fragment(
                            jf=jf,
                            normalized_sql=parsed.normalized_sql,
                            approx_engine=self.approx_engine,
                            max_rows=req.options.max_rows,
                        )
                        assert isinstance(out, ApproxOutcome)
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        return build_ok_response(
                            query_result=out.query_result,
                            label="cached-approximate",
                            route="partial-cache",
                            db_queries=0,
                            elapsed_ms=elapsed_ms,
                            approximation=out.approximation,
                            hints=self._low_conf_hints(out),
                            planner_note=(
                                f"Reused cached join fragment {frags.join_hash} "
                                f"({jf.row_count:,} sampled rows)"
                            ),
                        )

                # 3. Filter subsumption match
                sub = (
                    self.fragment_store.try_filter_subsumption(
                        tables=parsed.tables,
                        normalized_sql=parsed.normalized_sql,
                        filters=frags.filters,
                        precision_required="approximate",
                        max_rows=req.options.max_rows,
                    )
                    if self.settings.enable_fragments
                    else None
                )
                if sub is not None:
                    qr_sub, ff = sub
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    lbl: Literal["cached-exact", "cached-approximate"] = (
                        "cached-exact" if ff.precision == "exact" else "cached-approximate"
                    )
                    return build_ok_response(
                        query_result=qr_sub,
                        label=lbl,
                        route="partial-cache",
                        db_queries=0,
                        elapsed_ms=elapsed_ms,
                        planner_note="Reused cached result via filter subsumption",
                    )

                # 4. Run approximate (materialise join fragment if multi-table join)
                try:
                    if self.settings.enable_fragments and frags.has_joins and frags.join_hash:
                        jf_new = self.fragment_store.materialize_join(
                            adapter=self.adapter,
                            schema_facts=self.schema_facts,
                            frags=frags,
                            precision="approximate",
                            sample_rate=0.05,
                        )
                        if jf_new is not None:
                            out = self.fragment_store.execute_on_join_fragment(
                                jf=jf_new,
                                normalized_sql=parsed.normalized_sql,
                                approx_engine=self.approx_engine,
                                max_rows=req.options.max_rows,
                            )
                            assert isinstance(out, ApproxOutcome)
                            elapsed_ms = (time.perf_counter() - t0) * 1000.0
                            self.cache.put(
                                approx_key,
                                (out.query_result, out.approximation),
                                CacheMeta(
                                    tables=parsed.tables,
                                    precision="approximate",
                                    sample_rate=out.approximation.sample_rate,
                                    ttl_s=self.settings.cache_ttl_s,
                                ),
                            )
                            return build_ok_response(
                                query_result=out.query_result,
                                label="approximate",
                                route="sample",
                                db_queries=1,
                                elapsed_ms=elapsed_ms,
                                approximation=out.approximation,
                                hints=self._low_conf_hints(out),
                                planner_note=(
                                    f"Sampled at 5% & cached join fragment {frags.join_hash}"
                                ),
                            )

                    outcome = self.approx_engine.run(
                        parsed,
                        sample_rate=req.options.sample_rate,
                        max_rows=req.options.max_rows,
                        timeout_s=req.options.timeout_s,
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.cache.put(
                        approx_key,
                        (outcome.query_result, outcome.approximation),
                        CacheMeta(
                            tables=parsed.tables,
                            precision="approximate",
                            sample_rate=outcome.approximation.sample_rate,
                            ttl_s=self.settings.cache_ttl_s,
                        ),
                    )
                    return build_ok_response(
                        query_result=outcome.query_result,
                        label="approximate",
                        route="sample",
                        db_queries=1,
                        elapsed_ms=elapsed_ms,
                        approximation=outcome.approximation,
                        hints=self._low_conf_hints(outcome),
                        planner_note=(
                            f"Sampled at {outcome.approximation.sample_rate:.0%} "
                            f"(cached under {parsed.query_hash})"
                        ),
                    )
                except QueryTimeoutError as exc:
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    return build_error_response(
                        hints=[
                            Hint(
                                kind="timeout",
                                message=str(exc),
                                suggestion="Add a WHERE filter or LIMIT.",
                            )
                        ],
                        elapsed_ms=elapsed_ms,
                        db_queries=1,
                    )
                except Exception as exc:
                    if req.options.auto_fix:
                        fixed = try_auto_fix_identifier(str(exc), req.sql, self.schema_facts)
                        if fixed is not None:
                            fixed_sql, fix_note = fixed
                            retry_req = req.model_copy(
                                update={
                                    "sql": fixed_sql,
                                    "options": req.options.model_copy(update={"auto_fix": False}),
                                }
                            )
                            retry_resp = self.handle_probe(retry_req)
                            retry_resp.hints.insert(
                                0, Hint(kind="auto_fixed", message=fix_note, suggestion=fixed_sql)
                            )
                            return retry_resp
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    hints_err = (
                        suggest_for_db_error(str(exc), req.sql, self.schema_facts)
                        if self.settings.enable_hints
                        else [Hint(kind="db_error", message=str(exc))]
                    )
                    return build_error_response(
                        hints=hints_err,
                        elapsed_ms=elapsed_ms,
                        db_queries=1,
                    )
            exact_note = f"Escalated to exact: {fallback_reason}"
        else:
            # Exact mode: still check exact filter subsumption!
            sub_ex = (
                self.fragment_store.try_filter_subsumption(
                    tables=parsed.tables,
                    normalized_sql=parsed.normalized_sql,
                    filters=frags.filters,
                    precision_required="exact",
                    max_rows=req.options.max_rows,
                )
                if self.settings.enable_fragments
                else None
            )
            if sub_ex is not None:
                qr_sub, _ = sub_ex
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return build_ok_response(
                    query_result=qr_sub,
                    label="cached-exact",
                    route="partial-cache",
                    db_queries=0,
                    elapsed_ms=elapsed_ms,
                    planner_note="Reused cached exact result via filter subsumption",
                )
            exact_note = f"Exact execution (cached under {parsed.query_hash})"

        # 5. Exact execution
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
            if not parsed.aggregates:
                self.fragment_store.register_filter_fragment(
                    tables=parsed.tables,
                    result=qr,
                    filters=frags.filters,
                    precision="exact",
                    sample_rate=1.0,
                )
            est = self.cost_estimator.estimate(parsed.normalized_sql)
            hints = cost_advisory_hints(est, req.mode) if self.settings.enable_hints else []
            return build_ok_response(
                query_result=qr,
                label="exact",
                route="exact",
                db_queries=1,
                elapsed_ms=elapsed_ms,
                hints=hints,
                planner_note=exact_note,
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
            if req.options.auto_fix:
                fixed = try_auto_fix_identifier(str(exc), req.sql, self.schema_facts)
                if fixed is not None:
                    fixed_sql, fix_note = fixed
                    retry_req = req.model_copy(
                        update={
                            "sql": fixed_sql,
                            "options": req.options.model_copy(update={"auto_fix": False}),
                        }
                    )
                    retry_resp = self.handle_probe(retry_req)
                    retry_resp.hints.insert(
                        0, Hint(kind="auto_fixed", message=fix_note, suggestion=fixed_sql)
                    )
                    return retry_resp
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            hints_err = (
                suggest_for_db_error(str(exc), req.sql, self.schema_facts)
                if self.settings.enable_hints
                else [Hint(kind="db_error", message=str(exc))]
            )
            return build_error_response(
                hints=hints_err,
                elapsed_ms=elapsed_ms,
                db_queries=1,
            )
