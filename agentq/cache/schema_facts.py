"""Schema facts store built from database introspection and enriched over time."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agentq.engine.adapter import DBAdapter


@dataclass
class ColumnFact:
    """Metadata and summary statistics for a single column."""

    name: str
    data_type: str
    nullable: bool
    is_pk: bool
    null_pct: float = 0.0
    distinct_estimate: int | None = None
    sample_values: list[Any] = field(default_factory=list)


@dataclass
class ForeignKeyFact:
    """Foreign key relationship from this table to another."""

    column: str
    ref_table: str
    ref_column: str


@dataclass
class TableFact:
    """Metadata and summary statistics for a single table."""

    name: str
    row_count: int
    columns: list[ColumnFact]
    foreign_keys: list[ForeignKeyFact] = field(default_factory=list)
    sample_table: str | None = None
    notes: list[str] = field(default_factory=list)

    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "row_count": self.row_count,
            "sample_table": self.sample_table,
            "columns": [
                {
                    "name": c.name,
                    "type": c.data_type,
                    "nullable": c.nullable,
                    "pk": c.is_pk,
                    "null_pct": c.null_pct,
                    "distinct_estimate": c.distinct_estimate,
                    "sample_values": c.sample_values,
                }
                for c in self.columns
            ],
            "foreign_keys": [
                {
                    "column": fk.column,
                    "ref_table": fk.ref_table,
                    "ref_column": fk.ref_column,
                }
                for fk in self.foreign_keys
            ],
            "notes": self.notes,
        }


class SchemaFactsStore:
    """In-memory store of table/column schema facts."""

    def __init__(self) -> None:
        self._tables: dict[str, TableFact] = {}

    def build_from_adapter(self, adapter: DBAdapter) -> None:
        """Introspect tables, columns, row counts, sample values, and null percentages."""
        all_tables = set(adapter.list_tables(include_internal=True))
        user_tables = adapter.list_tables(include_internal=False)
        self._tables.clear()

        for table in user_tables:
            row_count = adapter.row_count(table)
            cols_meta = adapter.table_info(table)
            fks_meta = adapter.foreign_keys(table)

            # Prefer pre-materialised sample table for fast stats on large tables
            sample_tbl_candidate = f"agentq_{table}_s05"
            sample_tbl = sample_tbl_candidate if sample_tbl_candidate in all_tables else None
            stats_source = sample_tbl if sample_tbl is not None else table
            stats_count = adapter.row_count(stats_source) if sample_tbl else row_count

            col_facts: list[ColumnFact] = []
            null_counts: dict[str, int] = {c["name"]: 0 for c in cols_meta}

            if stats_count > 0 and cols_meta:
                safe_src = stats_source.replace('"', '""')
                exprs = ", ".join(
                    f'SUM(CASE WHEN "{c["name"].replace(chr(34), chr(34)*2)}" IS NULL '
                    f'THEN 1 ELSE 0 END) AS "n_{i}"'
                    for i, c in enumerate(cols_meta)
                )
                res = adapter.execute(f'SELECT {exprs} FROM "{safe_src}"', max_rows=1)
                if res.rows:
                    for i, c in enumerate(cols_meta):
                        val = res.rows[0][i]
                        null_counts[c["name"]] = int(val) if val is not None else 0

            for c in cols_meta:
                cname = str(c["name"])
                safe_col = cname.replace('"', '""')
                safe_src = stats_source.replace('"', '""')
                null_pct = (
                    round((null_counts[cname] / stats_count) * 100.0, 2)
                    if stats_count > 0
                    else 0.0
                )

                sample_vals: list[Any] = []
                distinct_est: int | None = None
                if stats_count > 0:
                    sv_res = adapter.execute(
                        f'SELECT DISTINCT "{safe_col}" FROM "{safe_src}" '
                        f'WHERE "{safe_col}" IS NOT NULL LIMIT 5',
                        max_rows=5,
                    )
                    sample_vals = [r[0] for r in sv_res.rows]

                    dc_res = adapter.execute(
                        f'SELECT COUNT(DISTINCT "{safe_col}") FROM "{safe_src}"',
                        max_rows=1,
                    )
                    if dc_res.rows and dc_res.rows[0][0] is not None:
                        distinct_est = int(dc_res.rows[0][0])

                col_facts.append(
                    ColumnFact(
                        name=cname,
                        data_type=str(c["type"] or "TEXT"),
                        nullable=not bool(c["notnull"]),
                        is_pk=bool(c["pk"]),
                        null_pct=null_pct,
                        distinct_estimate=distinct_est,
                        sample_values=sample_vals,
                    )
                )

            fk_facts = [
                ForeignKeyFact(
                    column=str(fk["from"]),
                    ref_table=str(fk["table"]),
                    ref_column=str(fk["to"]),
                )
                for fk in fks_meta
            ]

            self._tables[table] = TableFact(
                name=table,
                row_count=row_count,
                columns=col_facts,
                foreign_keys=fk_facts,
                sample_table=sample_tbl,
            )

    def get_all(self) -> dict[str, TableFact]:
        return dict(self._tables)

    def get_table(self, name: str) -> TableFact | None:
        return self._tables.get(name.lower()) or self._tables.get(name)

    def table_names(self) -> list[str]:
        return list(self._tables.keys())

    def all_column_names(self) -> dict[str, list[str]]:
        return {t: fact.column_names() for t, fact in self._tables.items()}

    def add_note(self, table: str, note: str) -> None:
        fact = self.get_table(table)
        if fact and note not in fact.notes:
            fact.notes.append(note)

    def search(self, query: str) -> list[TableFact]:
        """Return tables whose name, column names, or notes match keywords in query."""
        tokens = {tok.strip("?,.;:!\"'").lower() for tok in query.split() if len(tok) > 2}
        # Map common logistics/business synonyms onto TPC-H concepts
        synonyms = {
            "delivery": {"shipdate", "receiptdate", "commitdate", "shipmode", "lineitem", "orders"},
            "deliveries": {
                "shipdate",
                "receiptdate",
                "commitdate",
                "shipmode",
                "lineitem",
                "orders",
            },
            "shipping": {"shipdate", "shipmode", "shipinstruct", "lineitem", "orders"},
            "shipment": {"shipdate", "shipmode", "lineitem", "orders"},
            "delay": {"receiptdate", "commitdate", "shipdate", "lineitem"},
            "delays": {"receiptdate", "commitdate", "shipdate", "lineitem"},
            "city": {"nation", "region", "address", "customer", "supplier"},
            "country": {"nation", "region"},
            "price": {"extendedprice", "retailprice", "totalprice", "supplycost"},
            "revenue": {"extendedprice", "discount", "totalprice", "lineitem", "orders"},
        }
        expanded = set(tokens)
        for tok in tokens:
            if tok in synonyms:
                expanded.update(synonyms[tok])

        scored: list[tuple[int, TableFact]] = []
        for fact in self._tables.values():
            score = 0
            t_lower = fact.name.lower()
            for kw in expanded:
                if kw in t_lower:
                    score += 3
                for col in fact.columns:
                    if kw in col.name.lower():
                        score += 2
                for note in fact.notes:
                    if kw in note.lower():
                        score += 1
            if score > 0:
                scored.append((score, fact))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [fact for _, fact in scored]
