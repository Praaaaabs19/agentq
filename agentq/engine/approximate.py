"""Approximate query execution engine using pre-materialised sample tables and CLT CIs."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from agentq.api.models import ApproximationBlock
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.engine.adapter import DBAdapter, QueryResult
from agentq.planner.cost import CostEstimator
from agentq.planner.parser import ParsedQuery


@dataclass
class ApproxOutcome:
    """Result + approximation metadata from ApproximateEngine."""

    query_result: QueryResult
    approximation: ApproximationBlock


def compute_count_ci95(sampled_count: float, sample_rate: float) -> tuple[float, float, float]:
    """Return (scaled_estimate, ci_low, ci_high) for COUNT at sample_rate."""
    est = sampled_count / sample_rate
    var = sampled_count * (1.0 - sample_rate) / (sample_rate**2)
    margin = 1.96 * math.sqrt(max(0.0, var))
    return est, max(0.0, est - margin), est + margin


def compute_sum_ci95(
    sum_x: float, sum_x2: float, sample_rate: float
) -> tuple[float, float, float]:
    """Return (scaled_estimate, ci_low, ci_high) for SUM(x) using Horvitz-Thompson variance."""
    est = sum_x / sample_rate
    var = ((1.0 - sample_rate) / (sample_rate**2)) * max(0.0, sum_x2)
    margin = 1.96 * math.sqrt(max(0.0, var))
    return est, est - margin, est + margin


def compute_avg_ci95(
    sum_x: float, sum_x2: float, n: int
) -> tuple[float, float, float]:
    """Return (estimate, ci_low, ci_high) for AVG(x) using CLT."""
    if n <= 0:
        return 0.0, 0.0, 0.0
    mean = sum_x / n
    if n == 1:
        return mean, mean, mean
    s2 = max(0.0, (sum_x2 - (sum_x**2) / n) / (n - 1))
    margin = 1.96 * math.sqrt(s2 / n)
    return mean, mean - margin, mean + margin


class ApproximateEngine:
    """Rewrites exploratory queries onto 5% sample tables, scales aggregates, and computes CIs."""

    def __init__(
        self,
        adapter: DBAdapter,
        schema_facts: SchemaFactsStore,
        cost_estimator: CostEstimator,
    ) -> None:
        self.adapter = adapter
        self.schema_facts = schema_facts
        self.cost_estimator = cost_estimator

    def should_fallback_exact(
        self, parsed: ParsedQuery, small_table_threshold: int
    ) -> str | None:
        """Return a reason string if query is unsafe to approximate, else None."""
        if not parsed.tables:
            return "No base tables referenced"

        # 1. Tiny tables
        max_rows = 0
        has_sample = False
        for tbl in parsed.tables:
            fact = self.schema_facts.get_table(tbl)
            if fact is not None:
                max_rows = max(max_rows, fact.row_count)
                if fact.sample_table is not None:
                    has_sample = True
        if max_rows < small_table_threshold:
            return f"All referenced tables have < {small_table_threshold:,} rows"
        if not has_sample:
            return "No sample table available for referenced tables"

        # 2. Unsafe aggregates / rare-value queries
        unsafe_aggs = {"MIN", "MAX"}
        hit_unsafe = [a for a in parsed.aggregates if a in unsafe_aggs]
        if hit_unsafe:
            return f"Aggregate {', '.join(hit_unsafe)} is not safely approximable"
        if parsed.has_distinct:
            return "DISTINCT is not safely approximable via row sampling"
        if parsed.has_limit and not parsed.has_group_by and not parsed.aggregates:
            return "Non-aggregated LIMIT lookup routed exact for precision"

        return None

    def _rewrite_to_sample_tables(self, sql: str) -> tuple[str, list[str]]:
        """Replace fact tables with their agentq_*_s05 sample tables while preserving aliases."""
        tree = sqlglot.parse_one(sql, read="sqlite")
        sampled_tables: list[str] = []

        for tbl_node in tree.find_all(exp.Table):
            name = tbl_node.name.lower()
            fact = self.schema_facts.get_table(name)
            if fact is not None and fact.sample_table is not None:
                # Preserve original table name as alias if no explicit alias exists
                if not tbl_node.args.get("alias"):
                    tbl_node.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
                tbl_node.set("this", exp.to_identifier(fact.sample_table))
                if fact.sample_table not in sampled_tables:
                    sampled_tables.append(fact.sample_table)

        return tree.sql(dialect="sqlite"), sampled_tables

    def _inject_ci_helpers(
        self, sql: str
    ) -> tuple[str, list[dict[str, Any]], int]:
        """Inject __aq_n and per-aggregate __aq_sum_i / __aq_sumsq_i columns into top SELECT."""
        tree = sqlglot.parse_one(sql, read="sqlite")
        if not isinstance(tree, exp.Select):
            return sql, [], 0

        # Only inject helpers when there is at least one COUNT/SUM/AVG at top level
        agg_specs: list[dict[str, Any]] = []
        orig_exprs = list(tree.expressions)
        extra_exprs: list[exp.Expr] = []

        has_agg = False
        for idx, proj in enumerate(orig_exprs):
            inner = proj.this if isinstance(proj, exp.Alias) else proj
            col_name = proj.alias_or_name or f"col_{idx}"
            if isinstance(inner, exp.Count):
                has_agg = True
                agg_specs.append({"idx": idx, "col": col_name, "kind": "COUNT"})
            elif isinstance(inner, exp.Sum):
                has_agg = True
                arg_sql = inner.this.sql(dialect="sqlite")
                s_alias = f"__aq_sum_{idx}"
                s2_alias = f"__aq_sumsq_{idx}"
                extra_exprs.append(
                    sqlglot.parse_one(f"SUM({arg_sql}) AS {s_alias}", read="sqlite")
                )
                extra_exprs.append(
                    sqlglot.parse_one(
                        f"SUM(({arg_sql}) * ({arg_sql})) AS {s2_alias}", read="sqlite"
                    )
                )
                agg_specs.append(
                    {
                        "idx": idx,
                        "col": col_name,
                        "kind": "SUM",
                        "sum_alias": s_alias,
                        "sumsq_alias": s2_alias,
                    }
                )
            elif isinstance(inner, exp.Avg):
                has_agg = True
                arg_sql = inner.this.sql(dialect="sqlite")
                s_alias = f"__aq_sum_{idx}"
                s2_alias = f"__aq_sumsq_{idx}"
                extra_exprs.append(
                    sqlglot.parse_one(f"SUM({arg_sql}) AS {s_alias}", read="sqlite")
                )
                extra_exprs.append(
                    sqlglot.parse_one(
                        f"SUM(({arg_sql}) * ({arg_sql})) AS {s2_alias}", read="sqlite"
                    )
                )
                agg_specs.append(
                    {
                        "idx": idx,
                        "col": col_name,
                        "kind": "AVG",
                        "sum_alias": s_alias,
                        "sumsq_alias": s2_alias,
                    }
                )

        if not has_agg:
            return sql, [], 0

        extra_exprs.insert(0, sqlglot.parse_one("COUNT(*) AS __aq_n", read="sqlite"))
        tree.set("expressions", orig_exprs + extra_exprs)
        return tree.sql(dialect="sqlite"), agg_specs, len(orig_exprs)

    def run(
        self,
        parsed: ParsedQuery,
        sample_rate: float = 0.05,
        max_rows: int = 1000,
        timeout_s: float = 30.0,
    ) -> ApproxOutcome:
        """Execute query on sample tables, scale COUNT/SUM, and compute 95% CIs."""
        # Pre-materialised sample tables are 5%; use 0.05 as effective sample rate
        effective_rate = 0.05 if abs(sample_rate - 0.05) < 0.02 else 0.05
        rewritten_sql, _ = self._rewrite_to_sample_tables(parsed.normalized_sql)
        helper_sql, agg_specs, orig_col_count = self._inject_ci_helpers(rewritten_sql)

        est = self.cost_estimator.estimate(rewritten_sql)
        raw_res = self.adapter.execute(helper_sql, max_rows=max_rows, timeout_s=timeout_s)

        if not agg_specs:
            raw_res.estimated_rows_scanned = est.estimated_rows_scanned
            raw_res.actual_rows_scanned = max(est.estimated_rows_scanned, raw_res.row_count)
            return ApproxOutcome(
                query_result=raw_res,
                approximation=ApproximationBlock(
                    sample_rate=effective_rate,
                    rows_sampled=raw_res.actual_rows_scanned,
                ),
            )

        helper_col_idx = {
            name: i for i, name in enumerate(raw_res.columns) if name.startswith("__aq_")
        }
        n_idx = helper_col_idx.get("__aq_n")

        scaled_rows: list[list[Any]] = []
        ci_95: dict[str, list[dict[str, float]]] = {s["col"]: [] for s in agg_specs}
        low_conf_groups: list[str] = []
        total_sampled_rows = 0

        for r_idx, row in enumerate(raw_res.rows):
            n_val = int(row[n_idx]) if (n_idx is not None and row[n_idx] is not None) else 0
            total_sampled_rows += n_val
            if n_val < 30:
                group_label = (
                    str(row[0]) if orig_col_count > 1 else f"row_{r_idx}"
                )
                if group_label not in low_conf_groups:
                    low_conf_groups.append(group_label)

            out_row = list(row[:orig_col_count])
            for spec in agg_specs:
                idx = spec["idx"]
                col = spec["col"]
                kind = spec["kind"]
                if kind == "COUNT":
                    raw_cnt = float(out_row[idx] or 0.0)
                    est_val, lo, hi = compute_count_ci95(raw_cnt, effective_rate)
                    out_row[idx] = round(est_val, 2)
                    ci_95[col].append({"low": round(lo, 2), "high": round(hi, 2)})
                elif kind == "SUM":
                    s_val = float(row[helper_col_idx[spec["sum_alias"]]] or 0.0)
                    s2_val = float(row[helper_col_idx[spec["sumsq_alias"]]] or 0.0)
                    est_val, lo, hi = compute_sum_ci95(s_val, s2_val, effective_rate)
                    out_row[idx] = round(est_val, 2)
                    ci_95[col].append({"low": round(lo, 2), "high": round(hi, 2)})
                elif kind == "AVG":
                    s_val = float(row[helper_col_idx[spec["sum_alias"]]] or 0.0)
                    s2_val = float(row[helper_col_idx[spec["sumsq_alias"]]] or 0.0)
                    est_val, lo, hi = compute_avg_ci95(s_val, s2_val, n_val)
                    out_row[idx] = round(est_val, 4)
                    ci_95[col].append({"low": round(lo, 4), "high": round(hi, 4)})
            scaled_rows.append(out_row)

        clean_res = QueryResult(
            columns=raw_res.columns[:orig_col_count],
            rows=scaled_rows,
            row_count=len(scaled_rows),
            truncated=raw_res.truncated,
            elapsed_ms=raw_res.elapsed_ms,
            estimated_rows_scanned=est.estimated_rows_scanned,
            actual_rows_scanned=max(est.estimated_rows_scanned, total_sampled_rows),
        )

        return ApproxOutcome(
            query_result=clean_res,
            approximation=ApproximationBlock(
                sample_rate=effective_rate,
                rows_sampled=max(est.estimated_rows_scanned, total_sampled_rows),
                ci_95=ci_95,
                low_confidence_groups=low_conf_groups[:20],
            ),
        )
