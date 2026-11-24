"""SQL parsing, normalization, and fingerprinting using sqlglot."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers


@dataclass
class ParsedQuery:
    """Normalized representation and fingerprints of a SQL query."""

    raw_sql: str
    normalized_sql: str
    shape_sql: str
    query_hash: str
    shape_hash: str
    statement_type: str
    tables: list[str] = field(default_factory=list)
    aggregates: list[str] = field(default_factory=list)
    has_distinct: bool = False
    has_limit: bool = False
    limit_value: int | None = None
    has_group_by: bool = False


def _flatten_and(node: exp.Expr) -> list[exp.Expr]:
    if isinstance(node, exp.And):
        return _flatten_and(node.left) + _flatten_and(node.right)
    return [node]


def _rebuild_and(parts: list[exp.Expr]) -> exp.Expr:
    res = parts[0]
    for p in parts[1:]:
        res = exp.And(this=res, expression=p)
    return res


def _canonicalize_ast(tree: exp.Expr) -> exp.Expr:
    """Apply canonical ordering of AND predicates, commutative equality, and identifiers."""
    tree = normalize_identifiers(tree.copy(), dialect="sqlite")

    # Lowercase table & column identifiers
    for ident in tree.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())

    # Canonicalize AND-ed predicates in WHERE
    for where in tree.find_all(exp.Where):
        conjuncts = _flatten_and(where.this)
        # Canonicalize commutative = comparisons (col = lit, or lexicographically)
        canon_conjuncts: list[exp.Expr] = []
        for c in conjuncts:
            if isinstance(c, exp.EQ):
                left_s = c.left.sql(dialect="sqlite")
                right_s = c.right.sql(dialect="sqlite")
                if isinstance(c.left, exp.Literal) and not isinstance(c.right, exp.Literal):
                    c = exp.EQ(this=c.right.copy(), expression=c.left.copy())
                elif (
                    not isinstance(c.right, exp.Literal)
                    and not isinstance(c.left, exp.Literal)
                    and right_s < left_s
                ):
                    c = exp.EQ(this=c.right.copy(), expression=c.left.copy())
            canon_conjuncts.append(c)
        canon_conjuncts.sort(key=lambda e: e.sql(dialect="sqlite"))
        where.set("this", _rebuild_and(canon_conjuncts))

    # Canonicalize SELECT projection order if not SELECT * (preserve original order for output
    # correctness; only sort inner join clauses if purely INNER JOINs without outer joins)
    for select in tree.find_all(exp.Select):
        joins = select.args.get("joins") or []
        is_inner = all(
            (j.side or "").upper() == "" and (j.kind or "").upper() in ("", "INNER")
            for j in joins
        )
        if joins and is_inner:
            sorted_joins = sorted(joins, key=lambda j: j.sql(dialect="sqlite"))
            select.set("joins", sorted_joins)

    return tree


def _strip_literals(tree: exp.Expr) -> exp.Expr:
    """Replace literals with '?' placeholders for shape fingerprinting."""
    stripped = tree.copy()
    for lit in list(stripped.find_all(exp.Literal)):
        lit.replace(exp.Placeholder())
    return stripped


def parse_and_normalize(sql: str) -> ParsedQuery:
    """Parse SQL with sqlglot, normalize, and compute exact + shape hashes."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    stmt_type = type(tree).__name__.upper()

    canon = _canonicalize_ast(tree)
    normalized_sql = canon.sql(dialect="sqlite")
    shape_sql = _strip_literals(canon).sql(dialect="sqlite")

    query_hash = hashlib.sha256(normalized_sql.encode("utf-8")).hexdigest()[:24]
    shape_hash = hashlib.sha256(shape_sql.encode("utf-8")).hexdigest()[:24]

    tables: list[str] = []
    for tbl in canon.find_all(exp.Table):
        name = tbl.name.lower()
        if name and name not in tables:
            tables.append(name)

    aggs: list[str] = []
    for agg in canon.find_all(exp.AggFunc):
        agg_name = type(agg).__name__.upper()
        if agg_name not in aggs:
            aggs.append(agg_name)

    has_distinct = any(True for _ in canon.find_all(exp.Distinct))
    limit_node = canon.find(exp.Limit)
    has_limit = limit_node is not None
    limit_value: int | None = None
    if limit_node is not None and isinstance(limit_node.expression, exp.Literal):
        try:
            limit_value = int(limit_node.expression.this)
        except ValueError:
            limit_value = None

    has_group_by = canon.find(exp.Group) is not None

    return ParsedQuery(
        raw_sql=sql,
        normalized_sql=normalized_sql,
        shape_sql=shape_sql,
        query_hash=query_hash,
        shape_hash=shape_hash,
        statement_type=stmt_type,
        tables=tables,
        aggregates=aggs,
        has_distinct=has_distinct,
        has_limit=has_limit,
        limit_value=limit_value,
        has_group_by=has_group_by,
    )
