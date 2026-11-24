# AgentQ: Agent-Native Query-Processing Gateway

Prototype gateway between LLM agents and an RDBMS (SQLite primary, PostgreSQL optional) designed for exploratory, repetitive, and what-if agent workloads.

## Quickstart (Phase 1)

```bash
uv sync --extra dev
make data-small
AGENTQ_DB_PATH=data/tpch_sf0_1.sqlite make serve
make test
```
