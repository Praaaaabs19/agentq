"""Phase 5 unit tests: query decomposition and filter subsumption."""

import sqlglot

from agentq.planner.decompose import decompose_query, filters_subsume


def test_decompose_join_hash_invariant_to_filter_and_join_order() -> None:
    q1 = (
        "SELECT n.n_name, COUNT(*) FROM lineitem l "
        "JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "WHERE l.l_shipmode = 'AIR' GROUP BY n.n_name"
    )
    q2 = (
        "SELECT n.n_name, AVG(l.l_quantity) FROM lineitem l "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "WHERE l.l_returnflag = 'R' GROUP BY n.n_name"
    )
    f1 = decompose_query(q1)
    f2 = decompose_query(q2)
    assert f1.has_joins and f2.has_joins
    assert f1.join_hash is not None
    assert f1.join_hash == f2.join_hash


def test_filters_subsume_numeric_and_conjunction() -> None:
    def parse_preds(where_sql: str):
        tree = sqlglot.parse_one(f"SELECT * FROM t WHERE {where_sql}", read="sqlite")
        return decompose_query(tree.sql(dialect="sqlite")).filters

    assert filters_subsume(parse_preds("a > 1"), parse_preds("a > 2"))
    assert filters_subsume(parse_preds("a > 1"), parse_preds("a >= 2"))
    assert filters_subsume(parse_preds("a >= 1"), parse_preds("a = 1"))
    assert not filters_subsume(parse_preds("a > 2"), parse_preds("a > 1"))
    assert filters_subsume(parse_preds("a = 1"), parse_preds("a = 1 AND b = 2"))
    assert not filters_subsume(parse_preds("a = 1 AND b = 2"), parse_preds("a = 1"))
