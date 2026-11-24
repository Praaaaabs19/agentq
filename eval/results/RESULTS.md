# AgentQ Evaluation Results

**Scale factors evaluated:** [0.1, 1.0]

## 1. Multi-Scale Summary (Mean, Median, P95, Std Dev)

| sf | backend | time_mean | time_median | time_p95 | time_std | db_queries_mean | db_queries_median | db_queries_p95 | db_queries_std | rows_scanned_mean | rows_scanned_median | rows_scanned_p95 | rows_scanned_std | cache_hit_rate_mean | success_rate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0.1000 | agentq | 0.0937 | 0.0355 | 0.3601 | 0.1247 | 2.0000 | 2.0000 | 3.0000 | 0.8234 | 101586.3333 | 26263.0000 | 661188.0000 | 188253.8466 | 0.2861 | 1.0000 |
| 0.1000 | direct | 0.2131 | 0.0586 | 0.8593 | 0.2984 | 2.7500 | 3.0000 | 4.0000 | 0.6001 | 255610.8333 | 35000.0000 | 1801716.0000 | 506059.3346 | 0.0000 | 1.0000 |
| 1.0000 | agentq | 1.1178 | 0.3400 | 4.6309 | 1.6226 | 2.3333 | 2.5000 | 4.0000 | 0.9508 | 1005542.0833 | 191387.5000 | 6603537.0000 | 1884203.4338 | 0.1833 | 1.0000 |
| 1.0000 | direct | 2.8588 | 0.7238 | 11.9179 | 4.1774 | 2.7500 | 3.0000 | 4.0000 | 0.6001 | 2547085.8333 | 350000.0000 | 18003645.0000 | 5060563.5507 | 0.0000 | 1.0000 |

## 2. Route Distribution

- **Total AgentQ probes:** 330
- **Route counts:** {'schema': 10, 'sample': 110, 'partial-cache': 35, 'exact': 130, 'cache': 35, 'sandbox': 10}

## 3. Approximation Accuracy & 95% CI Coverage

- **Comparisons (sample vs exact):** 75
- **Mean relative error:** 19.271%
- **Median relative error:** 2.98%
- **P95 relative error:** 94.818%
- **95% CI coverage:** 88.0%
- **Groups flagged (< 30 sampled rows):** 6/63 (9.5%)

## 4. Ablation Study (SF 0.1, 3 reps)

| variant | time_mean | db_queries_mean | rows_scanned_mean | hints_mean |
| --- | --- | --- | --- | --- |
| full_agentq | 0.0754 | 2.0000 | 101586.3333 | 0.5833 |
| no_approx | 0.1370 | 1.7500 | 255610.0000 | 0.1667 |
| no_cache | 0.0778 | 2.3333 | 101586.3333 | 0.6667 |
| no_fragments | 0.0808 | 2.4167 | 102066.0000 | 0.5833 |
| no_hints | 0.0761 | 2.0000 | 101586.3333 | 0.4167 |

## 5. Live LLM Agent Run (Phase 11 Note)

- Phase 11 is configured for a local open model (`LLM_PROVIDER=ollama`, `OLLAMA_MODEL=qwen2.5-coder:7b`) with JSON-action fallback and a pre-flight connectivity check (`check_ollama_ready`). On this machine, Ollama was not installed/running, so live LLM runs could not execute; mocked Ollama & Anthropic agent loops are verified in `tests/unit/test_agent_mocked.py`. Note that a 7B local open model typically requires more turns/retries and has lower SQL accuracy than a frontier model.

## 6. Threats to Validity

- **Single-node SQLite engine:** SQLite uses nested-loop joins (no hash joins), making unfiltered 4-way/5-way joins at SF 5 very slow; results on PostgreSQL or DuckDB with hash joins would show different absolute latencies.
- **Deterministic replay traces:** Multi-scale benchmarks use deterministic replay traces from `agent/tasks.yaml` rather than live LLM calls, which isolates gateway performance from LLM variance but does not capture adaptive LLM query reformulation.
- **Pre-materialised 5% samples:** Sampling accuracy degrades on high-cardinality `GROUP BY` queries with small groups (`< 30` rows, flagged in `low_confidence_groups`).

## 7. Figures

- `speedup_by_sf.png`
- `rows_scanned.png`
- `route_mix.png`
- `error_vs_ci.png`
- `ablation_bars.png`

## 8. Run Metadata

```json
[
  {
    "sf": 0.1,
    "seed": 42,
    "reps": 5,
    "mode": "replay",
    "commit": "5c29892",
    "db_path": "data/tpch_sf0_1.sqlite",
    "machine": {
      "os": "macOS-26.4.1-arm64-arm-64bit-Mach-O",
      "machine": "arm64",
      "python": "3.14.7",
      "cpu_count": 10,
      "memory_gb": 16.0
    }
  },
  {
    "sf": 1.0,
    "seed": 42,
    "reps": 5,
    "mode": "replay",
    "commit": "5c29892",
    "db_path": "data/tpch_sf1.sqlite",
    "machine": {
      "os": "macOS-26.4.1-arm64-arm-64bit-Mach-O",
      "machine": "arm64",
      "python": "3.14.7",
      "cpu_count": 10,
      "memory_gb": 16.0
    }
  }
]
```
