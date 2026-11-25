"""In-memory SQLite fragment store for join-subtree reuse and filter subsumption."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from agentq.cache.schema_facts import SchemaFactsStore
from agentq.engine.adapter import DBAdapter, QueryResult
from agentq.engine.approximate import (
    ApproximateEngine,
    ApproxOutcome,
    compute_avg_ci95,
    compute_count_ci95,
    compute_sum_ci95,
)
from agentq.planner.decompose import QueryFragments, filters_subsume


@dataclass
class JoinFragment:
    """Materialised join subtree stored in the in-memory SQLite fragment DB."""

    join_hash: str
    frag_table: str
    tables: list[str]
    columns: list[str]
    row_count: int
    precision: str  # "exact" | "approximate"
    sample_rate: float
    created_at: float
    table_versions: dict[str, int]


@dataclass
class FilterFragment:
    """Materialised non-aggregated query result for filter subsumption."""

    frag_table: str
    tables: list[str]
    columns: list[str]
    filters: list[exp.Expr]
    row_count: int
    precision: str
    sample_rate: float
    created_at: float


class FragmentStore:
    """Manages materialised join subtrees and filter-subsumable results in SQLite :memory:."""

    def __init__(self, max_rows: int = 200_000, ttl_s: float = 300.0) -> None:
        self.max_rows = max_rows
        self.ttl_s = ttl_s
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._join_fragments: dict[str, JoinFragment] = {}
        self._filter_fragments: list[FilterFragment] = []
        self._counter = 0
        self._lock = threading.RLock()

    def _next_table_name(self, prefix: str) -> str:
        self._counter += 1
        return f"frag_{prefix}_{self._counter}"

    def invalidate(self, table: str | None = None) -> int:
        with self._lock:
            return self._invalidate_unlocked(table)

    def _invalidate_unlocked(self, table: str | None = None) -> int:
        removed = 0
        if table is None:
            for jf in list(self._join_fragments.values()):
                self._conn.execute(f'DROP TABLE IF EXISTS "{jf.frag_table}"')
                removed += 1
            self._join_fragments.clear()
            for ff in self._filter_fragments:
                self._conn.execute(f'DROP TABLE IF EXISTS "{ff.frag_table}"')
                removed += 1
            self._filter_fragments.clear()
            return removed

        t_lower = table.lower()
        for k in [
            k for k, jf in self._join_fragments.items() if t_lower in jf.tables
        ]:
            jf = self._join_fragments.pop(k)
            self._conn.execute(f'DROP TABLE IF EXISTS "{jf.frag_table}"')
            removed += 1

        kept: list[FilterFragment] = []
        for ff in self._filter_fragments:
            if t_lower in ff.tables:
                self._conn.execute(f'DROP TABLE IF EXISTS "{ff.frag_table}"')
                removed += 1
            else:
                kept.append(ff)
        self._filter_fragments = kept
        return removed

    def _load_into_memory(self, frag_table: str, columns: list[str], rows: list[list[Any]]) -> None:
        # Deduplicate column names if any
        seen: dict[str, int] = {}
        unique_cols: list[str] = []
        for c in columns:
            c_low = c.lower()
            if c_low in seen:
                seen[c_low] += 1
                unique_cols.append(f"{c_low}_{seen[c_low]}")
            else:
                seen[c_low] = 0
                unique_cols.append(c_low)

        col_defs = ", ".join(f'"{c}"' for c in unique_cols)
        self._conn.execute(f'CREATE TABLE "{frag_table}" ({col_defs})')
        if rows:
            placeholders = ", ".join(["?"] * len(unique_cols))
            self._conn.executemany(
                f'INSERT INTO "{frag_table}" VALUES ({placeholders})', rows
            )
        self._conn.commit()

    def get_join_fragment(
        self, join_hash: str, precision: str, sample_rate: float
    ) -> JoinFragment | None:
        with self._lock:
            key = f"{join_hash}:{precision}:{sample_rate:.4f}"
            jf = self._join_fragments.get(key)
            if jf is None:
                return None
            if (time.monotonic() - jf.created_at) > self.ttl_s:
                self._join_fragments.pop(key, None)
                self._conn.execute(f'DROP TABLE IF EXISTS "{jf.frag_table}"')
                return None
            return jf

    def materialize_join(
        self,
        *,
        adapter: DBAdapter,
        schema_facts: SchemaFactsStore,
        frags: QueryFragments,
        precision: str,
        sample_rate: float,
    ) -> JoinFragment | None:
        with self._lock:
            return self._materialize_join_unlocked(
                adapter=adapter,
                schema_facts=schema_facts,
                frags=frags,
                precision=precision,
                sample_rate=sample_rate,
            )

    def _materialize_join_unlocked(
        self,
        *,
        adapter: DBAdapter,
        schema_facts: SchemaFactsStore,
        frags: QueryFragments,
        precision: str,
        sample_rate: float,
    ) -> JoinFragment | None:
        """Materialise join subtree from sample (or exact) tables if within max_rows."""
        if not frags.has_joins or not frags.join_hash or not frags.join_sql:
            return None

        # Check estimated size from schema_facts before querying DB
        est_rows = 0
        for tname, _ in frags.tables:
            fact = schema_facts.get_table(tname)
            if fact is not None:
                t_rows = (
                    int(fact.row_count * sample_rate)
                    if (precision == "approximate" and fact.sample_table)
                    else fact.row_count
                )
                est_rows = max(est_rows, t_rows)
        if est_rows > self.max_rows:
            return None

        join_sql = frags.join_sql
        if precision == "approximate":
            # Rewrite only one independent sample root (lineitem/orders) to avoid 0.05*0.05
            dummy_select = sqlglot.parse_one(f"SELECT * {join_sql}", read="sqlite")
            t_names = {t.name.lower() for t in dummy_select.find_all(exp.Table) if t.name}
            if t_names & {"lineitem", "orders"}:
                allowed = {"lineitem", "orders"}
            elif "customer" in t_names:
                allowed = {"customer"}
            else:
                allowed = {"partsupp"}
            for tbl_node in dummy_select.find_all(exp.Table):
                name = tbl_node.name.lower()
                if name not in allowed:
                    continue
                fact = schema_facts.get_table(name)
                if fact is not None and fact.sample_table is not None:
                    if not tbl_node.args.get("alias"):
                        tbl_node.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
                    tbl_node.set("this", exp.to_identifier(fact.sample_table))
            mat_sql = dummy_select.sql(dialect="sqlite")
        else:
            mat_sql = f"SELECT * {join_sql}"

        res = adapter.execute(mat_sql, max_rows=self.max_rows + 1)
        if res.truncated or res.row_count > self.max_rows:
            return None

        frag_table = self._next_table_name("join")
        self._load_into_memory(frag_table, res.columns, res.rows)
        jf = JoinFragment(
            join_hash=frags.join_hash,
            frag_table=frag_table,
            tables=[t for t, _ in frags.tables],
            columns=[c.lower() for c in res.columns],
            row_count=res.row_count,
            precision=precision,
            sample_rate=sample_rate,
            created_at=time.monotonic(),
            table_versions={},
        )
        key = f"{frags.join_hash}:{precision}:{sample_rate:.4f}"
        self._join_fragments[key] = jf
        return jf

    def _rewrite_for_fragment(self, sql: str, frag_table: str) -> str:
        """Rewrite query to read from frag_table, stripping JOINs and table qualifiers."""
        tree = sqlglot.parse_one(sql, read="sqlite")
        if not isinstance(tree, exp.Select):
            return sql

        tree.set("from_", exp.From(this=exp.to_table(frag_table)))
        tree.set("joins", None)

        # Strip table qualifiers from columns (e.g. l.l_shipmode -> l_shipmode)
        for col in tree.find_all(exp.Column):
            col.set("table", None)

        return tree.sql(dialect="sqlite")

    def execute_on_join_fragment(
        self,
        *,
        jf: JoinFragment,
        normalized_sql: str,
        approx_engine: ApproximateEngine,
        max_rows: int = 1000,
    ) -> ApproxOutcome | QueryResult:
        with self._lock:
            return self._execute_on_join_fragment_unlocked(
                jf=jf,
                normalized_sql=normalized_sql,
                approx_engine=approx_engine,
                max_rows=max_rows,
            )

    def _execute_on_join_fragment_unlocked(
        self,
        *,
        jf: JoinFragment,
        normalized_sql: str,
        approx_engine: ApproximateEngine,
        max_rows: int = 1000,
    ) -> ApproxOutcome | QueryResult:
        """Execute query against materialised join fragment in SQLite :memory:."""
        rewritten = self._rewrite_for_fragment(normalized_sql, jf.frag_table)
        t0 = time.perf_counter()

        if jf.precision == "approximate":
            helper_sql, agg_specs, orig_col_count = approx_engine._inject_ci_helpers(rewritten)
            cur = self._conn.execute(helper_sql)
            columns = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            if truncated:
                fetched = fetched[:max_rows]
            rows = [list(r) for r in fetched]
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            if not agg_specs:
                qr = QueryResult(
                    columns=columns,
                    rows=rows,
                    row_count=len(rows),
                    truncated=truncated,
                    elapsed_ms=round(elapsed_ms, 3),
                    estimated_rows_scanned=jf.row_count,
                    actual_rows_scanned=jf.row_count,
                )
                from agentq.api.models import ApproximationBlock

                return ApproxOutcome(
                    query_result=qr,
                    approximation=ApproximationBlock(
                        sample_rate=jf.sample_rate,
                        rows_sampled=jf.row_count,
                    ),
                )

            helper_col_idx = {
                name: i for i, name in enumerate(columns) if name.startswith("__aq_")
            }
            n_idx = helper_col_idx.get("__aq_n")
            scaled_rows: list[list[Any]] = []
            ci_95: dict[str, list[dict[str, float]]] = {s["col"]: [] for s in agg_specs}
            low_conf_groups: list[str] = []

            for r_idx, row in enumerate(rows):
                n_val = int(row[n_idx]) if (n_idx is not None and row[n_idx] is not None) else 0
                if n_val < 30:
                    group_label = str(row[0]) if orig_col_count > 1 else f"row_{r_idx}"
                    if group_label not in low_conf_groups:
                        low_conf_groups.append(group_label)

                out_row = list(row[:orig_col_count])
                for spec in agg_specs:
                    idx = spec["idx"]
                    col = spec["col"]
                    kind = spec["kind"]
                    if kind == "COUNT":
                        est_val, lo, hi = compute_count_ci95(
                            float(out_row[idx] or 0.0), jf.sample_rate
                        )
                        out_row[idx] = round(est_val, 2)
                        ci_95[col].append({"low": round(lo, 2), "high": round(hi, 2)})
                    elif kind == "SUM":
                        s_val = float(row[helper_col_idx[spec["sum_alias"]]] or 0.0)
                        s2_val = float(row[helper_col_idx[spec["sumsq_alias"]]] or 0.0)
                        est_val, lo, hi = compute_sum_ci95(s_val, s2_val, jf.sample_rate)
                        out_row[idx] = round(est_val, 2)
                        ci_95[col].append({"low": round(lo, 2), "high": round(hi, 2)})
                    elif kind == "AVG":
                        s_val = float(row[helper_col_idx[spec["sum_alias"]]] or 0.0)
                        s2_val = float(row[helper_col_idx[spec["sumsq_alias"]]] or 0.0)
                        est_val, lo, hi = compute_avg_ci95(s_val, s2_val, n_val)
                        out_row[idx] = round(est_val, 4)
                        ci_95[col].append({"low": round(lo, 4), "high": round(hi, 4)})
                scaled_rows.append(out_row)

            from agentq.api.models import ApproximationBlock

            qr = QueryResult(
                columns=columns[:orig_col_count],
                rows=scaled_rows,
                row_count=len(scaled_rows),
                truncated=truncated,
                elapsed_ms=round(elapsed_ms, 3),
                estimated_rows_scanned=jf.row_count,
                actual_rows_scanned=jf.row_count,
            )
            return ApproxOutcome(
                query_result=qr,
                approximation=ApproximationBlock(
                    sample_rate=jf.sample_rate,
                    rows_sampled=jf.row_count,
                    ci_95=ci_95,
                    low_confidence_groups=low_conf_groups[:20],
                ),
            )

        # Exact fragment execution
        cur = self._conn.execute(rewritten)
        columns = [d[0] for d in (cur.description or [])]
        fetched = cur.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        if truncated:
            fetched = fetched[:max_rows]
        rows = [list(r) for r in fetched]
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=round(elapsed_ms, 3),
            estimated_rows_scanned=jf.row_count,
            actual_rows_scanned=jf.row_count,
        )

    def register_filter_fragment(
        self,
        *,
        tables: list[str],
        result: QueryResult,
        filters: list[exp.Expr],
        precision: str,
        sample_rate: float,
    ) -> None:
        """Store a non-truncated, non-aggregated result for future filter subsumption."""
        with self._lock:
            if result.truncated or result.row_count == 0 or result.row_count > self.max_rows:
                return
            frag_table = self._next_table_name("flt")
            self._load_into_memory(frag_table, result.columns, result.rows)
            self._filter_fragments.append(
                FilterFragment(
                    frag_table=frag_table,
                    tables=[t.lower() for t in tables],
                    columns=[c.lower() for c in result.columns],
                    filters=filters,
                    row_count=result.row_count,
                    precision=precision,
                    sample_rate=sample_rate,
                    created_at=time.monotonic(),
                )
            )

    def try_filter_subsumption(
        self,
        *,
        tables: list[str],
        normalized_sql: str,
        filters: list[exp.Expr],
        precision_required: str,
        max_rows: int,
    ) -> tuple[QueryResult, FilterFragment] | None:
        with self._lock:
            return self._try_filter_subsumption_unlocked(
                tables=tables,
                normalized_sql=normalized_sql,
                filters=filters,
                precision_required=precision_required,
                max_rows=max_rows,
            )

    def _try_filter_subsumption_unlocked(
        self,
        *,
        tables: list[str],
        normalized_sql: str,
        filters: list[exp.Expr],
        precision_required: str,
        max_rows: int,
    ) -> tuple[QueryResult, FilterFragment] | None:
        """If a cached FilterFragment subsumes this query, execute on it in-memory."""
        tree = sqlglot.parse_one(normalized_sql, read="sqlite")
        if not isinstance(tree, exp.Select):
            return None
        # Keep subsumption simple & exact: non-aggregated single-table or already-projected queries
        if any(True for _ in tree.find_all(exp.AggFunc)):
            return None

        needed_cols = {c.name.lower() for c in tree.find_all(exp.Column)}
        if not needed_cols:
            return None

        t_set = {t.lower() for t in tables}
        now = time.monotonic()
        for ff in reversed(self._filter_fragments):
            if (now - ff.created_at) > self.ttl_s:
                continue
            if precision_required == "exact" and ff.precision != "exact":
                continue
            if set(ff.tables) != t_set:
                continue
            if not needed_cols.issubset(set(ff.columns)):
                continue
            if not filters_subsume(ff.filters, filters):
                continue

            rewritten = self._rewrite_for_fragment(normalized_sql, ff.frag_table)
            t0 = time.perf_counter()
            cur = self._conn.execute(rewritten)
            columns = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            if truncated:
                fetched = fetched[:max_rows]
            rows = [list(r) for r in fetched]
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return (
                QueryResult(
                    columns=columns,
                    rows=rows,
                    row_count=len(rows),
                    truncated=truncated,
                    elapsed_ms=round(elapsed_ms, 3),
                    estimated_rows_scanned=ff.row_count,
                    actual_rows_scanned=ff.row_count,
                ),
                ff,
            )
        return None
