"""Query decomposition into fragments and filter subsumption logic."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from agentq.planner.parser import _flatten_and


@dataclass
class QueryFragments:
    """Decomposed SQL query fragments for partial-cache reuse."""

    tables: list[tuple[str, str]]  # (table_name, alias_or_name)
    join_hash: str | None
    join_sql: str | None
    filters: list[exp.Expr] = field(default_factory=list)
    filter_sqls: list[str] = field(default_factory=list)
    has_joins: bool = False


def decompose_query(sql: str) -> QueryFragments:
    """Decompose a SELECT query into base tables, join subtree, and WHERE filters."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    if not isinstance(tree, exp.Select):
        return QueryFragments(tables=[], join_hash=None, join_sql=None)

    from_node = tree.args.get("from_")
    tables: list[tuple[str, str]] = []
    if from_node and isinstance(from_node.this, exp.Table):
        tname = from_node.this.name.lower()
        alias = (from_node.this.alias or tname).lower()
        tables.append((tname, alias))

    joins = tree.args.get("joins") or []
    for j in joins:
        if isinstance(j.this, exp.Table):
            tname = j.this.name.lower()
            alias = (j.this.alias or tname).lower()
            tables.append((tname, alias))

    join_hash: str | None = None
    join_sql: str | None = None
    has_joins = len(joins) > 0 and all(
        (j.side or "").upper() == "" and (j.kind or "").upper() in ("", "INNER")
        for j in joins
    )

    if has_joins and from_node is not None:
        # Canonical join signature: sorted table names + sorted join predicates
        join_parts = [j.sql(dialect="sqlite").lower() for j in joins]
        join_parts.sort()
        base_from = from_node.sql(dialect="sqlite").lower()
        join_sig = f"{base_from} | " + " | ".join(join_parts)
        join_hash = hashlib.sha256(join_sig.encode("utf-8")).hexdigest()[:24]
        join_sql = f"{from_node.sql(dialect='sqlite')} " + " ".join(
            j.sql(dialect="sqlite") for j in joins
        )

    where_node = tree.args.get("where")
    filters: list[exp.Expr] = []
    filter_sqls: list[str] = []
    if where_node is not None and where_node.this is not None:
        filters = _flatten_and(where_node.this)
        filter_sqls = [f.sql(dialect="sqlite").lower() for f in filters]

    return QueryFragments(
        tables=tables,
        join_hash=join_hash,
        join_sql=join_sql,
        filters=filters,
        filter_sqls=filter_sqls,
        has_joins=has_joins,
    )


def _extract_numeric_bound(expr: exp.Expr) -> tuple[str, str, float] | None:
    """Extract (col_name, op, numeric_val) for simple comparisons like col > 1.5."""
    if not isinstance(expr, exp.Binary):
        return None
    op_map: dict[type[exp.Binary], str] = {
        exp.GT: ">",
        exp.GTE: ">=",
        exp.LT: "<",
        exp.LTE: "<=",
        exp.EQ: "=",
    }
    op = op_map.get(type(expr))
    if op is None:
        return None
    left, right = expr.left, expr.right
    if isinstance(left, exp.Column) and isinstance(right, exp.Literal) and right.is_number:
        return left.name.lower(), op, float(right.this)
    return None


def _predicate_subsumes(cached_pred: exp.Expr, new_pred: exp.Expr) -> bool:
    """Return True if cached_pred is weaker than or equal to new_pred."""
    if cached_pred.sql(dialect="sqlite").lower() == new_pred.sql(dialect="sqlite").lower():
        return True

    cb = _extract_numeric_bound(cached_pred)
    nb = _extract_numeric_bound(new_pred)
    if cb is None or nb is None:
        return False

    c_col, c_op, c_val = cb
    n_col, n_op, n_val = nb
    if c_col != n_col:
        return False

    # Lower-bound subsumption: cached (col > 1) subsumes new (col > 2), (col >= 2), (col = 2)
    if c_op == ">":
        if n_op in (">", ">=", "=") and n_val >= c_val:
            return n_val > c_val or n_op == ">"
    if c_op == ">=":
        if n_op in (">", ">=", "=") and n_val >= c_val:
            return True

    # Upper-bound subsumption: cached (col < 10) subsumes new (col < 5), (col <= 5), (col = 5)
    if c_op == "<":
        if n_op in ("<", "<=", "=") and n_val <= c_val:
            return n_val < c_val or n_op == "<"
    if c_op == "<=":
        if n_op in ("<", "<=", "=") and n_val <= c_val:
            return True

    return False


def filters_subsume(cached_filters: list[exp.Expr], new_filters: list[exp.Expr]) -> bool:
    """Return True if every predicate in cached_filters is satisfied by new_filters."""
    if not cached_filters:
        return True
    if not new_filters:
        return False
    for cf in cached_filters:
        if not any(_predicate_subsumes(cf, nf) for nf in new_filters):
            return False
    return True
