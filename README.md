# AgentQ: An Agent-Native Query-Processing Gateway

AgentQ is a research prototype gateway between an LLM agent and an existing relational database (SQLite primary, PostgreSQL optional). It is designed for high-volume, overlapping, exploratory, and "what-if" agent query workloads ("agentic speculation").

## Architecture

```mermaid
flowchart LR
    Agent["LLM Agent"] -->|"1. Probe / Schema"| API["Probe API (FastAPI)"]
    API --> Planner["2. Query Planner (sqlglot)"]
    Planner <-->|"Full / Fragment / Subsumption / Schema Facts"| Cache["3. Shared Cache (LRU+TTL / Redis)"]
    Planner -->|"explore"| Approx["4a. Approximate Engine (5% Sample + CLT CIs)"]
    Planner -->|"exact / fallback"| Exact["4b. Exact Engine (Timeout + Row Cap)"]
    Planner -->|"what-if"| Sandbox["5. Sandbox Manager (Rolled-Back Tx)"]
    Approx --> DB[("RDBMS: SQLite / Postgres")]
    Exact --> DB
    Sandbox --> DB
    Approx --> Feedback["6. Hint & Feedback Envelope"]
    Exact --> Feedback
    Sandbox --> Feedback
    Cache --> Feedback
    Feedback --> Agent
```

## How AgentQ Solves the Four Problems

1. **Repeated work:** `sqlglot` AST normalization (`agentq/planner/parser.py`), fragment decomposition (`agentq/planner/decompose.py`), join-subtree materialisation (`agentq/cache/fragment_store.py`), and filter subsumption reuse overlapping scans and joins across probe variations (`route: cache | partial-cache`).
2. **Too much exactness:** `explore` mode routes large-table aggregations to pre-materialised 5% correlated sample tables (`agentq_*_s05`), scales `COUNT`/`SUM` by `1/rate`, and attaches per-group 95% CLT confidence intervals (`agentq/engine/approximate.py`), while escalating tiny tables and unsafe aggregates (`MIN`, `MAX`, `DISTINCT`) to `exact`.
3. **No safe way to try ideas:** `what-if` mode validates statements with `sqlglot` (blocking DDL/`ATTACH`/`PRAGMA`), executes `INSERT`/`UPDATE`/`DELETE` + `SELECT` inside an isolated transaction that is always rolled back (`agentq/sandbox/manager.py`), and never pollutes the real database or shared cache.
4. **Agents work blind:** Startup introspection builds a `SchemaFactsStore` (`agentq/cache/schema_facts.py`) answering schema questions in 0 DB queries; errors return fuzzy `did_you_mean` suggestions, column lists, syntax positions, and cost advisories (`agentq/feedback/hints.py`).

## Quickstart

```bash
# 1. Install dependencies
make install

# 2. Generate TPC-H data (SF 0.1 for dev/tests, or SF 5 for full evaluation)
make data-small
# make data   # SF 5 (~5 GB)

# 3. Start the gateway server
make serve

# 4. Run the 6-step worked example demo
make demo

# 5. Run unit and integration tests
make test

# 6. Run baseline vs AgentQ evaluation (replay mode by default) and generate charts
make eval
```

To run the live LLM evaluation against Anthropic's API, copy `.env.example` to `.env`, set `ANTHROPIC_API_KEY`, and run:

```bash
uv run python eval/run_eval.py --mode llm --reps 3
uv run python eval/analyse.py
```

## Evaluation Summary (Replay Benchmark, TPC-H SF 0.1, 12 Tasks x 3 Reps)

See [`eval/results/RESULTS.md`](eval/results/RESULTS.md) and the generated charts in `eval/results/`:
- **Time per task (mean):** `0.089s` (AgentQ) vs `0.210s` (Direct) — **2.36x faster**
- **DB queries per task (mean):** `2.00` (AgentQ) vs `2.75` (Direct) — **27% fewer DB queries**
- **Rows scanned per task (mean):** `101,586` (AgentQ) vs `255,611` (Direct) — **60% fewer rows scanned**
- **Task success rate:** `100%` on both backends

## Known Limitations & Future Work

- **Limitations:** Row sampling has high variance for rare values, small groups (`< 30` sampled rows, flagged in `low_confidence_groups`), and tiny tables (automatically escalated to exact). Cached results can become stale if external writers bypass AgentQ (mitigated via TTL + per-table data-version counters and `POST /cache/invalidate`).
- **Future Work Hooks:** Clean interfaces (`CacheBackend`, `DBAdapter`, `QueryPlanner`) are left for multi-agent shared caching, query prediction/precomputation, additional database backends, and richer cost-steering hints.
