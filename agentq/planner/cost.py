"""Cost estimation using EXPLAIN QUERY PLAN and SchemaFactsStore."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agentq.cache.schema_facts import SchemaFactsStore
from agentq.engine.adapter import DBAdapter

_SCAN_RE = re.compile(r"\bSCAN\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_SEARCH_RE = re.compile(r"\bSEARCH\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


@dataclass
class CostEstimate:
    """Estimated scan cost and query plan details."""

    estimated_rows_scanned: int
    tables_touched: list[str]
    plan_lines: list[str]
    uses_full_scan: bool


class CostEstimator:
    """Estimate query scan cost from EXPLAIN QUERY PLAN and table row counts."""

    def __init__(self, adapter: DBAdapter, schema_facts: SchemaFactsStore) -> None:
        self.adapter = adapter
        self.schema_facts = schema_facts

    def estimate(
        self, sql: str, alias_map: dict[str, str] | None = None
    ) -> CostEstimate:
        """Estimate rows scanned for a SQL query."""
        try:
            plan_lines = self.adapter.explain(sql)
        except Exception:
            return CostEstimate(
                estimated_rows_scanned=0,
                tables_touched=[],
                plan_lines=[],
                uses_full_scan=False,
            )

        estimated_rows = 0
        tables_touched: list[str] = []
        uses_full_scan = False
        amap = {k.lower(): v.lower() for k, v in (alias_map or {}).items()}

        for line in plan_lines:
            scan_match = _SCAN_RE.search(line)
            if scan_match:
                raw_tbl = scan_match.group(1)
                tbl = amap.get(raw_tbl.lower(), raw_tbl)
                if tbl not in tables_touched:
                    tables_touched.append(tbl)
                uses_full_scan = True
                estimated_rows += self._table_rows(tbl)
                continue

            search_match = _SEARCH_RE.search(line)
            if search_match:
                raw_tbl = search_match.group(1)
                tbl = amap.get(raw_tbl.lower(), raw_tbl)
                if tbl not in tables_touched:
                    tables_touched.append(tbl)
                rows = self._table_rows(tbl)
                upper = line.upper()
                if "PRIMARY KEY" in upper or "ROWID=?" in upper or "INTEGER PRIMARY KEY" in upper:
                    estimated_rows += 1
                else:
                    estimated_rows += max(1, int(rows * 0.05))

        return CostEstimate(
            estimated_rows_scanned=estimated_rows,
            tables_touched=tables_touched,
            plan_lines=plan_lines,
            uses_full_scan=uses_full_scan,
        )

    def _table_rows(self, table: str) -> int:
        fact = self.schema_facts.get_table(table)
        if fact is not None:
            return fact.row_count
        # Fallback for sample tables (agentq_<base>_s05)
        if table.startswith("agentq_") and table.endswith("_s05"):
            base = table[len("agentq_") : -len("_s05")]
            base_fact = self.schema_facts.get_table(base)
            if base_fact is not None:
                return max(1, int(base_fact.row_count * 0.05))
        return 1000
