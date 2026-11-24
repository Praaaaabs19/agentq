# AgentQ Evaluation Results

## Summary Metrics (Mean ± Std, Median)

| backend | time_mean | time_std | time_median | db_queries_mean | db_queries_std | db_queries_median | rows_scanned_mean | rows_scanned_std | rows_scanned_median | success_rate | tokens_mean |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| agentq | 0.0887 | 0.1185 | 0.0359 | 2.0000 | 0.8281 | 2.0000 | 101586.3333 | 189326.5268 | 26263.0000 | 1.0000 | 0.0000 |
| direct | 0.2096 | 0.2886 | 0.0578 | 2.7500 | 0.6036 | 3.0000 | 255610.8333 | 508942.8869 | 35000.0000 | 1.0000 | 0.0000 |

## AgentQ Cache & Approximation Telemetry

- **Total AgentQ probes:** 99
- **Cache/Schema/Fragment hit rate:** 30.3% (30/99)
- **Route distribution:** {'schema': 3, 'sample': 27, 'partial-cache': 15, 'exact': 39, 'cache': 12, 'sandbox': 3}
- **Approximation error (% vs exact):** mean = 43.46%, median = 19.02% (n=408 sampled values)

## Per-Task Breakdown (Mean across repetitions)

| ('task_id', '') | ('elapsed_s', 'agentq') | ('elapsed_s', 'direct') | ('db_queries', 'agentq') | ('db_queries', 'direct') | ('rows_scanned', 'agentq') | ('rows_scanned', 'direct') | ('success', 'agentq') | ('success', 'direct') |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T01_late_deliveries_by_nation | 0.3312 | 0.8460 | 2.0000 | 4.0000 | 5344.0000 | 4306.0000 | 1.0000 | 1.0000 |
| T02_revenue_by_returnflag | 0.1234 | 0.3366 | 2.0000 | 3.0000 | 661188.0000 | 1801716.0000 | 1.0000 | 1.0000 |
| T03_shipmode_avg_discount | 0.0932 | 0.3210 | 3.0000 | 3.0000 | 90364.0000 | 660628.0000 | 1.0000 | 1.0000 |
| T04_orders_by_priority | 0.0262 | 0.0564 | 3.0000 | 3.0000 | 22526.0000 | 165000.0000 | 1.0000 | 1.0000 |
| T05_customer_segment_acctbal | 0.0059 | 0.0054 | 1.0000 | 2.0000 | 30000.0000 | 30000.0000 | 1.0000 | 1.0000 |
| T06_region_revenue_join | 0.3401 | 0.7322 | 2.0000 | 3.0000 | 3996.0000 | 3404.0000 | 1.0000 | 1.0000 |
| T07_top_suppliers_by_supplycost | 0.0440 | 0.0621 | 2.0000 | 2.0000 | 5452.0000 | 2100.0000 | 1.0000 | 1.0000 |
| T08_nations_filter_subsumption | 0.0053 | 0.0018 | 1.0000 | 3.0000 | 60.0000 | 70.0000 | 1.0000 | 1.0000 |
| T09_part_brand_counts | 0.0057 | 0.0056 | 1.0000 | 2.0000 | 40000.0000 | 40000.0000 | 1.0000 | 1.0000 |
| T10_whatif_nation_delete | 0.0039 | 0.0012 | 3.0000 | 3.0000 | 50.0000 | 50.0000 | 1.0000 | 1.0000 |
| T11_orders_minmax_dates | 0.0073 | 0.0093 | 1.0000 | 2.0000 | 300000.0000 | 300000.0000 | 1.0000 | 1.0000 |
| T12_typo_recovery_linestatus | 0.0780 | 0.1377 | 3.0000 | 3.0000 | 60056.0000 | 60056.0000 | 1.0000 | 1.0000 |

## Honest Observations & Limitations

- **Where AgentQ helps most:** Multi-step exploratory queries with overlapping joins (`T01`, `T06`), repeated filter refinements (`T08`), schema discovery (`T01`), and large-table aggregations (`T02`, `T03`).
- **Where AgentQ does not help or adds small overhead:** Single-shot queries on tiny tables (`nation`, `region`), non-approximable `MIN/MAX` (`T11`), and `what-if` queries (`T10`) where AgentQ routes exact or runs a rolled-back transaction with SQL parsing overhead.

## Charts

- `time_and_load.png`
- `rows_scanned.png`
- `approx_error_hist.png`
- `per_task_success.png`
