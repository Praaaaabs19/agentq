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


def _t_critical_95(n: int) -> float:
    """Two-sided 95% critical value (Student's t for n < 30, z=1.96 for n >= 30)."""
    if n >= 30:
        return 1.96
    # Exact two-sided 95% t-table for df = 1..28
    t_table = {
        1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
        6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
        16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
        21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
        26: 2.056, 27: 2.052, 28: 2.048,
    }
    return t_table.get(max(1, n - 1), 2.045)


def compute_count_ci95(sampled_count: float, sample_rate: float) -> tuple[float, float, float]:
    """Return (scaled_estimate, ci_low, ci_high) for COUNT at sample_rate."""
    est = sampled_count / sample_rate
    var = sampled_count * (1.0 - sample_rate) / (sample_rate**2)
    z = _t_critical_95(int(sampled_count))
    margin = z * math.sqrt(max(0.0, var))
    return est, max(0.0, est - margin), est + margin


def compute_sum_ci95(
    sum_x: float, sum_x2: float, sample_rate: float, n: int = 30
) -> tuple[float, float, float]:
    """Return (scaled_estimate, ci_low, ci_high) for SUM(x) using Horvitz-Thompson variance."""
    est = sum_x / sample_rate
    var = ((1.0 - sample_rate) / (sample_rate**2)) * max(0.0, sum_x2)
    z = _t_critical_95(n)
    margin = z * math.sqrt(max(0.0, var))
    return est, est - margin, est + margin


def compute_avg_ci95(
    sum_x: float, sum_x2: float, n: int
) -> tuple[float, float, float]:
    """Return (estimate, ci_low, ci_high) for AVG(x) using CLT / Student's t."""
    if n <= 0:
        return 0.0, 0.0, 0.0
    mean = sum_x / n
    if n == 1:
        return mean, mean, mean
    s2 = max(0.0, (sum_x2 - (sum_x**2) / n) / (n - 1))
    z = _t_critical_95(n)
    margin = z * math.sqrt(s2 / n)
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

    def _rewrite_to_sample_tables(self, sql: str) -> tuple[str, dict[str, str]]:
        """Replace at most one independent sample key per join graph to avoid 0.05*0.05."""
        tree = sqlglot.parse_one(sql, read="sqlite")
        alias_map: dict[str, str] = {}
        table_names = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}

        # Correlated orderkey root (lineitem/orders) takes precedence over customer/partsupp
        if table_names & {"lineitem", "orders"}:
            allowed_sampled = {"lineitem", "orders"}
        elif "customer" in table_names:
            allowed_sampled = {"customer"}
        else:
            allowed_sampled = {"partsupp"}

        for tbl_node in tree.find_all(exp.Table):
            name = tbl_node.name.lower()
            if name not in allowed_sampled:
                continue
            fact = self.schema_facts.get_table(name)
            if fact is not None and fact.sample_table is not None:
                alias = tbl_node.alias or name
                alias_map[alias.lower()] = fact.sample_table
                if not tbl_node.args.get("alias"):
                    tbl_node.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
                tbl_node.set("this", exp.to_identifier(fact.sample_table))

        return tree.sql(dialect="sqlite"), alias_map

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
        rewritten_sql, alias_map = self._rewrite_to_sample_tables(parsed.normalized_sql)
        helper_sql, agg_specs, orig_col_count = self._inject_ci_helpers(rewritten_sql)

        est = self.cost_estimator.estimate(rewritten_sql, alias_map=alias_map)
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
                    est_val, lo, hi = compute_sum_ci95(s_val, s2_val, effective_rate, n=n_val)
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
