# AgentQ: An Agent-Native Query-Processing Gateway

AgentQ is a research prototype gateway between an LLM agent and a SQLite database (a PostgreSQL adapter exists via `AGENTQ_DB_BACKEND=postgres` but has not been run end to end; query parsing is currently SQLite-specific). It is designed for high-volume, overlapping, exploratory, and "what-if" agent query workloads ("agentic speculation").

## Architecture

```mermaid
flowchart LR
    Agent["LLM Agent"] -->|"1. Probe / Schema"| API["Probe API (FastAPI)"]
    API --> Planner["2. Query Planner (sqlglot)"]
    Planner <-->|"Full / Fragment / Subsumption / Schema Facts"| Cache["Shared cache (in-memory; Redis experimental)"]
    Planner -->|"explore"| Approx["4a. Approximate Engine (5% Sample + CIs)"]
    Planner -->|"exact / fallback"| Exact["4b. Exact Engine (Timeout + Row Cap)"]
    Planner -->|"what-if"| Sandbox["5. Sandbox Manager (Rolled-Back Tx)"]
    Approx --> DB[("SQLite")]
    Exact --> DB
    Sandbox --> DB
    Approx --> Feedback["6. Hint & Feedback Envelope"]
    Exact --> Feedback
    Sandbox --> Feedback
    Cache --> Feedback
    Feedback --> Agent
```

- **Shared cache:** Uses an in-process LRU + TTL cache (`MemoryCache`) by default; an optional Redis cache backend (`AGENTQ_CACHE_BACKEND=redis`) exists, experimental and not covered by tests.
- **Database:** Primary backend is SQLite (`SQLiteAdapter`); a PostgreSQL adapter exists (`AGENTQ_DB_BACKEND=postgres`) but has not been run end to end, and query parsing is currently SQLite-specific.

## How AgentQ Solves the Four Problems

1. **Repeated work:** `sqlglot` AST normalization (`agentq/planner/parser.py`), fragment decomposition (`agentq/planner/decompose.py`), join-subtree materialisation (`agentq/cache/fragment_store.py`), and numeric/conjunctive filter subsumption reuse overlapping scans and joins across probe variations (`route: cache | partial-cache`).
2. **Too much exactness:** `explore` mode rewrites fact tables onto pre-materialised 5% correlated sample tables (`agentq_*_s05`), scales `COUNT`/`SUM` by `1/rate`, and attaches per-group 95% Student's `t` / CLT confidence intervals (`agentq/engine/approximate.py`), while escalating tiny tables and unsafe aggregates (`MIN`, `MAX`, `DISTINCT`) to `exact`.
3. **Unsafe what-if queries:** `what-if` mode validates statements with `sqlglot` (blocking DDL/`ATTACH`/`PRAGMA`), executes `INSERT`/`UPDATE`/`DELETE` + `SELECT` inside a dedicated transaction that is always rolled back (`agentq/sandbox/manager.py`), and never pollutes the real database or shared cache.
4. **Agents working blind:** Startup introspection builds a `SchemaFactsStore` (`agentq/cache/schema_facts.py`) answering schema questions in 0 DB queries; errors return fuzzy `did_you_mean` column/table suggestions, schema summaries, syntax positions, and cost advisories (`agentq/feedback/hints.py`).

## Quick Start

**Prerequisites:** Python 3.14 (3.11+ supported), `uv`, and [Ollama](https://ollama.com) with `qwen2.5-coder:7b` pulled for live LLM runs.

```bash
# 1. Install dependencies
make install

# 2. Generate TPC-H demo data (SF 0.1)
make data-small
# Optional larger datasets (SF 5 is ~9 GB and slow to generate):
# make data-sf1
# make data

# 3. Start the three services (in separate terminals)
# Terminal 1: Ollama (required for the Ask page and live LLM eval)
ollama serve  # skip this if the Ollama app is already running; it will say 'address already in use'
# (if not pulled yet: ollama pull qwen2.5-coder:7b)

# Terminal 2: AgentQ API server on http://127.0.0.1:8000 (SF 0.1 by default)
make serve

# Terminal 3: Streamlit demo UI on http://localhost:8501
make ui
```

## Demo UI & Scripted Walkthrough

- **Streamlit Demo UI (`make ui`):**
  - **Probe (`ui/pages/1_Probe.py`):** Send raw SQL probes (`explore`, `exact`, `what-if`), load 4 example probes, view inline 95% CIs, `/explain` sample savings, what-if vs. real-DB checks, `did_you_mean` auto-fix, and session metrics.
  - **Ask (`ui/pages/2_Ask.py`):** Pick a benchmark task from `agent/tasks.yaml` or type a custom question, watch `qwen2.5-coder:7b` work step by step via `on_step`, inspect DB vs. LLM time, and check SF 0.1 ground truth.
  - **Results (`ui/pages/3_Results.py`):** View `eval/results/headline_comparison.csv` and all 5 benchmark charts labelled with estimated rows scanned.
- **Scripted worked example (`make demo`):** Runs `scripts/demo_worked_example.py`, executing the 6-step delivery-delay walkthrough (`schema` → `sample` → `partial-cache` → `sandbox` → `exact`/`cache` → `did_you_mean`).

## API Endpoints (`agentq/api/app.py`)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Health check returning DB backend, table count, and version |
| `GET` | `/schema` | Full schema summary from `SchemaFactsStore` (0 DB queries) |
| `GET` | `/schema/{table}` | Per-table columns, row count, null %, distinct estimate, and sample values |
| `POST` | `/explain` | `EXPLAIN QUERY PLAN` and estimated rows scanned without executing |
| `POST` | `/probe` | Main query gateway (`explore`, `exact`, `what-if`, schema questions, hints) |
| `POST` | `/cache/invalidate` | Clear `MemoryCache` and `FragmentStore` (for one table or all) |
| `GET` | `/metrics` | Global probe counters, route mix, cache hit rate, and cache stats |
| `GET` | `/metrics/{session_id}` | Session-scoped probe and route metrics |

## Evaluation

All `rows_scanned` metrics are **estimated rows scanned**: they come from query plans (`EXPLAIN QUERY PLAN` + table row counts in `agentq/planner/cost.py`), and both backends (`direct` and `agentq`) use the same estimator.

```bash
# Replay benchmarks (5 reps at SF 0.1 and SF 1; 3 reps with 300 s timeout at SF 5)
make eval-sf01
make eval-sf1
make eval-sf5

# Optional: convert SQLite DBs to DuckDB and build fast ground-truth JSONs
make duckdb-sf01 && make gt-sf01
make duckdb-sf1  && make gt-sf1
make duckdb-sf5  && make gt-sf5

# Exact-vs-sample accuracy, 95% CI coverage, and 4-way ablation (SF 0.1)
uv run python eval/run_accuracy_and_ablation.py

# Aggregate CSVs, regenerate 5 PNG charts, and write eval/results/RESULTS.md
uv run python eval/analyse.py

# Live LLM agent evaluation (Ollama qwen2.5-coder:7b, SF 0.1, 3 reps)
LLM_PROVIDER=ollama OLLAMA_MODEL=qwen2.5-coder:7b uv run python eval/run_eval.py --mode llm --reps 3 --sf 0.1 --db data/tpch_sf0_1.sqlite --out eval/results/eval_llm.jsonl --csv-out eval/results/eval_llm.csv
```

- **Replay benchmarks (`eval-sf01`, `eval-sf1`, `eval-sf5`):** Measure task time, DB queries, estimated rows scanned, cache hit rate, timeout rate, and task success across 12 TPC-H tasks.
- **Live LLM benchmark (`--mode llm`):** Measures the same metrics plus LLM turns, tokens used, and hint adoption using `qwen2.5-coder:7b`.
- **Accuracy & ablation (`run_accuracy_and_ablation.py`):** Compares every `sample`-routed query against its exact SQLite result and measures impact when disabling cache, approximation, fragments, or hints.

## Results

### Multi-Scale Replay Comparison (Tasks Completed on Both Backends)

| Scale | Tasks Compared | Timed Out | Direct Mean (s) | AgentQ Mean (s) | Speedup (Completed) | Fewer Est. Rows |
|---|---:|---:|---:|---:|---:|---:|
| **SF 0.1** (5 reps) | 12 | 0 | 0.21 | 0.09 | **2.27×** | **60.3%** |
| **SF 1.0** (5 reps) | 12 | 0 | 2.86 | 1.12 | **2.56×** | **60.5%** |
| **SF 5.0** (3 reps) | 10 | 2 | 53.22 | 28.94 | **1.84×** | **61.0%** |

At SF 5, `T01_late_deliveries_by_nation` and `T06_region_revenue_join` timed out at `300 s` on both backends (`1.27×` speedup if those capped `300 s` runs are included).

### Live LLM Evaluation (`qwen2.5-coder:7b`, SF 0.1, 3 reps, n=72)

- AgentQ needed fewer DB queries (`1.72` vs `2.72`, ~37% fewer) and fewer turns (`2.81` vs `3.64`, ~23% fewer) in **every** rep.
- Time varied by rep (`14.43 s` vs `15.48 s` on average, ~7% less; faster in reps 1 and 3, 11% slower in rep 2).
- Task success rate was **75.0%** (`27/36`) on both backends.

### Sampling Accuracy (Before vs. After Single-Root-Sample & Student's `t` Fix, n=75)

| Configuration | Mean Rel. Error | Median Rel. Error | P95 Rel. Error | 95% CI Coverage | `<30`-Row Groups Flagged |
|---|---:|---:|---:|---:|---:|
| Before fix (`accuracy_summary_before_fix.json`) | 19.27% | 2.98% | 94.82% | 88.0% | 6/63 (9.5%) |
| After fix (`accuracy_summary.json`) | **3.27%** | **1.96%** | **10.48%** | **94.7%** | 5/63 (7.9%) |

See [`eval/results/RESULTS.md`](eval/results/RESULTS.md) and [`eval/results/AgentQ_Progress_Report.pdf`](eval/results/AgentQ_Progress_Report.pdf) for full tables and charts.

## Project Structure

```text
agentq/     # Core gateway: FastAPI app, sqlglot planner/cost, cache, engines, sandbox, hints, metrics
agent/      # DirectBackend, AgentQBackend, 12 TPC-H tasks (tasks.yaml), Ollama/Anthropic agent loop
ui/         # Multipage Streamlit demo UI (Probe, Ask, Results)
data/       # DuckDB TPC-H generator (generate_tpch.py) and local SQLite/DuckDB databases
eval/       # Replay & LLM eval runner, DuckDB ground-truth builder, accuracy/ablation, analyse.py, results/
scripts/    # Worked-example demo, SQLite-to-DuckDB converter, and PDF progress report generator
tests/      # Unit and integration test suites (SF 0.1)
```

## Testing

```bash
make test   # pytest -q (one DuckDB test is skipped when the DuckDB sqlite extension cannot be downloaded)
make lint   # ruff check . && mypy agentq
```

## Limitations

- `rows_scanned` values are **estimated rows scanned** from `EXPLAIN QUERY PLAN` and table row counts, not runtime storage-engine counters.
- Speedups are measured on SQLite only (which lacks hash joins); a columnar engine such as DuckDB executes these queries orders of magnitude faster.
- Large multi-table joins (`T01`, `T06`) time out at `300 s` on SQLite at SF 5.
- The live LLM evaluation is a small sample (12 tasks × 3 reps with `qwen2.5-coder:7b`).
- PostgreSQL (`PostgresAdapter`) has not been run end to end, and `RedisCache` is experimental and untested.

## Future Work

- Run `agentq` on PostgreSQL or DuckDB with measured runtime row counts instead of plan estimates.
- Fall back to returning an approximate answer (with confidence intervals) when an exact query would time out.
- Expand the benchmark suite with more tasks and additional LLM models.
