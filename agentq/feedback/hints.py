"""Actionable error suggestions, fuzzy identifier matching, syntax and cost hints."""

from __future__ import annotations

import difflib
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from agentq.api.models import Hint
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.planner.cost import CostEstimate

_NO_SUCH_COL_RE = re.compile(
    r"no such column:\s*(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
_NO_SUCH_TBL_RE = re.compile(r"no such table:\s*([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _referenced_tables(sql: str) -> list[str]:
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
        return [t.name.lower() for t in tree.find_all(exp.Table) if t.name]
    except Exception:
        return []


def suggest_for_db_error(
    error_msg: str, sql: str, schema_facts: SchemaFactsStore
) -> list[Hint]:
    """Generate did_you_mean hints for unknown tables or columns."""
    hints: list[Hint] = []

    tbl_match = _NO_SUCH_TBL_RE.search(error_msg)
    if tbl_match:
        bad_tbl = tbl_match.group(1).lower()
        all_tables = schema_facts.table_names()
        matches = difflib.get_close_matches(bad_tbl, all_tables, n=3, cutoff=0.5)
        if matches:
            hints.append(
                Hint(
                    kind="did_you_mean",
                    message=f"Unknown table '{bad_tbl}'. Did you mean '{matches[0]}'?",
                    suggestion=matches[0],
                )
            )
        hints.append(
            Hint(
                kind="schema_summary",
                message=f"Available tables: {', '.join(all_tables)}",
            )
        )
        return hints

    col_match = _NO_SUCH_COL_RE.search(error_msg)
    if col_match:
        bad_col = col_match.group(1).lower()
        ref_tables = _referenced_tables(sql)
        candidate_cols: list[str] = []
        likely_table: str | None = None

        for tname in ref_tables:
            fact = schema_facts.get_table(tname)
            if fact is not None:
                if likely_table is None:
                    likely_table = fact.name
                candidate_cols.extend(fact.column_names())

        if not candidate_cols:
            for fact in schema_facts.get_all().values():
                candidate_cols.extend(fact.column_names())

        matches = difflib.get_close_matches(bad_col, candidate_cols, n=3, cutoff=0.5)
        if matches:
            hints.append(
                Hint(
                    kind="did_you_mean",
                    message=f"Unknown column '{bad_col}'. Did you mean '{matches[0]}'?",
                    suggestion=matches[0],
                )
            )
        else:
            hints.append(Hint(kind="db_error", message=error_msg))

        if likely_table:
            tfact = schema_facts.get_table(likely_table)
            if tfact:
                hints.append(
                    Hint(
                        kind="schema_summary",
                        message=f"Columns of '{tfact.name}': {', '.join(tfact.column_names())}",
                    )
                )
        return hints

    hints.append(Hint(kind="db_error", message=error_msg))
    return hints


def try_auto_fix_identifier(
    error_msg: str, sql: str, schema_facts: SchemaFactsStore
) -> tuple[str, str] | None:
    """If there is a single strong fuzzy match (>= 0.75), return (fixed_sql, note)."""
    col_match = _NO_SUCH_COL_RE.search(error_msg)
    if col_match:
        bad_col = col_match.group(1)
        ref_tables = _referenced_tables(sql)
        candidate_cols: list[str] = []
        for tname in ref_tables:
            fact = schema_facts.get_table(tname)
            if fact:
                candidate_cols.extend(fact.column_names())
        matches = difflib.get_close_matches(bad_col.lower(), candidate_cols, n=2, cutoff=0.75)
        if len(matches) == 1 or (
            len(matches) >= 2
            and difflib.SequenceMatcher(None, bad_col.lower(), matches[0]).ratio()
            - difflib.SequenceMatcher(None, bad_col.lower(), matches[1]).ratio()
            > 0.1
        ):
            good_col = matches[0]
            fixed = re.sub(rf"\b{re.escape(bad_col)}\b", good_col, sql)
            if fixed != sql:
                return fixed, f"Auto-fixed column '{bad_col}' -> '{good_col}'"
    return None


def suggest_for_syntax_error(exc: ParseError) -> list[Hint]:
    """Return syntax error hint with position details from sqlglot."""
    msg = str(exc)
    return [
        Hint(
            kind="syntax_error",
            message=f"SQL syntax error: {msg}",
            suggestion="Check SQLite syntax, parentheses, and comma placement.",
        )
    ]


def cost_advisory_hints(est: CostEstimate, mode: str) -> list[Hint]:
    """Return cost advisory hints for expensive full-scan queries."""
    if est.estimated_rows_scanned >= 100_000 and mode == "exact" and est.uses_full_scan:
        return [
            Hint(
                kind="cost_advisory",
                message=(
                    f"Query scanned ~{est.estimated_rows_scanned:,} rows on "
                    f"{', '.join(est.tables_touched)}."
                ),
                suggestion="Use mode='explore' for fast 5% sampling, or add a WHERE/LIMIT.",
            )
        ]
    return []
