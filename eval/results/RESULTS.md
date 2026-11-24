# AgentQ Evaluation Results

## Summary Metrics (Mean ± Std, Median)

| backend | time_mean | time_std | time_median | db_queries_mean | db_queries_std | db_queries_median | rows_scanned_mean | rows_scanned_std | rows_scanned_median | success_rate | tokens_mean |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| agentq | 0.0925 | 0.1216 | 0.0346 | 2.0000 | 0.8281 | 2.0000 | 101586.3333 | 189326.5268 | 26263.0000 | 1.0000 | 0.0000 |
| direct | 0.2151 | 0.3044 | 0.0575 | 2.7500 | 0.6036 | 3.0000 | 255610.8333 | 508942.8869 | 35000.0000 | 1.0000 | 0.0000 |

## AgentQ Cache & Approximation Telemetry

- **Total AgentQ probes:** 99
- **Cache/Schema/Fragment hit rate:** 30.3% (30/99)
- **Route distribution:** {'schema': 3, 'sample': 27, 'partial-cache': 15, 'exact': 39, 'cache': 12, 'sandbox': 3}
- **Approximation error (% vs exact):** mean = 43.46%, median = 19.02% (n=408 sampled values)

## Per-Task Breakdown (Mean across repetitions)

| ('task_id', '') | ('elapsed_s', 'agentq') | ('elapsed_s', 'direct') | ('db_queries', 'agentq') | ('db_queries', 'direct') | ('rows_scanned', 'agentq') | ('rows_scanned', 'direct') | ('success', 'agentq') | ('success', 'direct') |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T01_late_deliveries_by_nation | 0.3344 | 0.8345 | 2.0000 | 4.0000 | 5344.0000 | 4306.0000 | 1.0000 | 1.0000 |
| T02_revenue_by_returnflag | 0.1384 | 0.3282 | 2.0000 | 3.0000 | 661188.0000 | 1801716.0000 | 1.0000 | 1.0000 |
| T03_shipmode_avg_discount | 0.1142 | 0.2713 | 3.0000 | 3.0000 | 90364.0000 | 660628.0000 | 1.0000 | 1.0000 |
| T04_orders_by_priority | 0.0254 | 0.0560 | 3.0000 | 3.0000 | 22526.0000 | 165000.0000 | 1.0000 | 1.0000 |
| T05_customer_segment_acctbal | 0.0058 | 0.0052 | 1.0000 | 2.0000 | 30000.0000 | 30000.0000 | 1.0000 | 1.0000 |
| T06_region_revenue_join | 0.3476 | 0.8472 | 2.0000 | 3.0000 | 3996.0000 | 3404.0000 | 1.0000 | 1.0000 |
| T07_top_suppliers_by_supplycost | 0.0437 | 0.0670 | 2.0000 | 2.0000 | 5452.0000 | 2100.0000 | 1.0000 | 1.0000 |
| T08_nations_filter_subsumption | 0.0053 | 0.0020 | 1.0000 | 3.0000 | 60.0000 | 70.0000 | 1.0000 | 1.0000 |
| T09_part_brand_counts | 0.0057 | 0.0060 | 1.0000 | 2.0000 | 40000.0000 | 40000.0000 | 1.0000 | 1.0000 |
| T10_whatif_nation_delete | 0.0039 | 0.0012 | 3.0000 | 3.0000 | 50.0000 | 50.0000 | 1.0000 | 1.0000 |
| T11_orders_minmax_dates | 0.0073 | 0.0096 | 1.0000 | 2.0000 | 300000.0000 | 300000.0000 | 1.0000 | 1.0000 |
| T12_typo_recovery_linestatus | 0.0786 | 0.1530 | 3.0000 | 3.0000 | 60056.0000 | 60056.0000 | 1.0000 | 1.0000 |

## Honest Observations & Limitations

- **Where AgentQ helps most:** Multi-step exploratory queries with overlapping joins (`T01`, `T06`), repeated filter refinements (`T08`), schema discovery (`T01`), and large-table aggregations (`T02`, `T03`).
- **Where AgentQ does not help or adds small overhead:** Single-shot queries on tiny tables (`nation`, `region`), non-approximable `MIN/MAX` (`T11`), and `what-if` queries (`T10`) where AgentQ routes exact or runs a rolled-back transaction with SQL parsing overhead.

## Charts

- `time_and_load.png`
- `rows_scanned.png`
- `approx_error_hist.png`
- `per_task_success.png`
