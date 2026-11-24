"""Phase 4 unit tests: scale-up maths, CLT CI computation, and CI coverage on SF 0.1."""

import random

from agentq.engine.adapter import SQLiteAdapter
from agentq.engine.approximate import (
    compute_avg_ci95,
    compute_count_ci95,
    compute_sum_ci95,
)


def test_ci_math_formulas() -> None:
    est_c, lo_c, hi_c = compute_count_ci95(500, 0.05)
    assert est_c == 10_000.0
    assert lo_c < est_c < hi_c

    est_s, lo_s, hi_s = compute_sum_ci95(1000.0, 25000.0, 0.05)
    assert est_s == 20_000.0
    assert lo_s < est_s < hi_s

    est_a, lo_a, hi_a = compute_avg_ci95(500.0, 3000.0, 100)
    assert est_a == 5.0
    assert lo_a < est_a < hi_a


def test_ci_coverage_on_sf01(sqlite_adapter: SQLiteAdapter) -> None:
    """Verify 95% CLT CI achieves >= 90% empirical coverage across 30 random 5% samples."""
    res = sqlite_adapter.execute(
        "SELECT l_quantity FROM lineitem LIMIT 20000", max_rows=20000
    )
    vals = [float(r[0]) for r in res.rows]
    true_count = len(vals)
    true_sum = sum(vals)
    true_avg = true_sum / true_count

    rng = random.Random(42)
    hits_count = 0
    hits_sum = 0
    hits_avg = 0
    trials = 40
    rate = 0.05

    for _ in range(trials):
        sample = [v for v in vals if rng.random() < rate]
        n = len(sample)
        s = sum(sample)
        s2 = sum(v * v for v in sample)

        _, c_lo, c_hi = compute_count_ci95(n, rate)
        _, s_lo, s_hi = compute_sum_ci95(s, s2, rate)
        _, a_lo, a_hi = compute_avg_ci95(s, s2, n)

        if c_lo <= true_count <= c_hi:
            hits_count += 1
        if s_lo <= true_sum <= s_hi:
            hits_sum += 1
        if a_lo <= true_avg <= a_hi:
            hits_avg += 1

    assert hits_count / trials >= 0.90
    assert hits_sum / trials >= 0.90
    assert hits_avg / trials >= 0.90
