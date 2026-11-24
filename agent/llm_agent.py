"""LLM-based SQL analysis agent using Anthropic SDK."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from agent.backends import QueryBackend

SYSTEM_PROMPT = """You are a data analyst querying a SQLite TPC-H database.
Answer the user's analytical question accurately using the provided SQL tool(s).
Guidelines:
- Keep SQL valid SQLite syntax.
- If using the AgentQ backend, use mode='explore' while investigating tables/trends
  and mode='exact' for your final verification query.
- When you have the final answer, reply with a concise JSON object:
  {"columns": [...], "rows": [...], "summary": "..."}.
"""


@dataclass
class AgentRunResult:
    """Outcome and telemetry from a single agent task execution."""

    task_id: str
    backend: str
    final_answer: dict[str, Any] | None
    final_rows: list[list[Any]]
    elapsed_s: float
    db_queries: int
    rows_scanned: int
    steps: int
    tokens_used: int
    routes: list[str] = field(default_factory=list)


def run_llm_task(
    *,
    task_id: str,
    question: str,
    backend: QueryBackend,
    model: str | None = None,
    max_steps: int = 12,
    client: Any = None,
) -> AgentRunResult:
    """Run an LLM agent loop over `question` using `backend`."""
    llm = client or anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    model_name = model or os.environ.get("AGENTQ_LLM_MODEL", "claude-sonnet-4-20250514")

    tools: list[dict[str, Any]] = [
        {
            "name": "run_sql",
            "description": "Execute a SQLite query against the database.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "sql": {"type": "string", "description": "SQLite query"},
                    "mode": {
                        "type": "string",
                        "enum": ["explore", "exact", "what-if"],
                        "default": "explore",
                    },
                    "intent": {"type": "string", "default": ""},
                    "what_if_statements": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["sql"],
            },
        }
    ]
    if backend.supports_schema_tool:
        tools.append(
            {
                "name": "get_schema",
                "description": "Get database schema summary or details for a specific table.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "table": {"type": "string", "description": "Optional table name"}
                    },
                },
            }
        )

    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    t0 = time.perf_counter()
    db_queries = 0
    rows_scanned = 0
    tokens_used = 0
    routes: list[str] = []
    last_rows: list[list[Any]] = []
    final_answer: dict[str, Any] | None = None

    for step in range(1, max_steps + 1):
        resp = llm.messages.create(
            model=model_name,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            tools=tools,
            messages=messages,
        )
        if hasattr(resp, "usage") and resp.usage is not None:
            tokens_used += int(getattr(resp.usage, "input_tokens", 0)) + int(
                getattr(resp.usage, "output_tokens", 0)
            )

        assistant_blocks = resp.content
        messages.append({"role": "assistant", "content": assistant_blocks})

        tool_uses = [b for b in assistant_blocks if getattr(b, "type", None) == "tool_use"]
        if not tool_uses:
            text_parts = [
                getattr(b, "text", "")
                for b in assistant_blocks
                if getattr(b, "type", None) == "text"
            ]
            raw_text = "\n".join(text_parts).strip()
            try:
                start_idx = raw_text.find("{")
                end_idx = raw_text.rfind("}")
                if start_idx != -1 and end_idx != -1:
                    final_answer = json.loads(raw_text[start_idx : end_idx + 1])
                    if isinstance(final_answer, dict) and "rows" in final_answer:
                        last_rows = final_answer["rows"]
            except Exception:
                final_answer = {"summary": raw_text}
            return AgentRunResult(
                task_id=task_id,
                backend=backend.name,
                final_answer=final_answer,
                final_rows=last_rows,
                elapsed_s=round(time.perf_counter() - t0, 4),
                db_queries=db_queries,
                rows_scanned=rows_scanned,
                steps=step,
                tokens_used=tokens_used,
                routes=routes,
            )

        tool_results: list[dict[str, Any]] = []
        for tu in tool_uses:
            if tu.name == "get_schema":
                out = backend.get_schema(tu.input.get("table"))
            else:
                out = backend.run_sql(
                    tu.input.get("sql", ""),
                    mode=tu.input.get("mode", "explore"),
                    intent=tu.input.get("intent", ""),
                    what_if_statements=tu.input.get("what_if_statements"),
                    session_id=f"{backend.name}-{task_id}",
                )
                cost = out.get("cost", {})
                db_queries += int(cost.get("db_queries", 0))
                rows_scanned += int(cost.get("actual_rows_scanned", 0))
                routes.append(str(out.get("route", "unknown")))
                if out.get("status") == "ok":
                    last_rows = out.get("result", {}).get("rows", [])

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": json.dumps(out)[:8000],
                }
            )
        messages.append({"role": "user", "content": tool_results})

    return AgentRunResult(
        task_id=task_id,
        backend=backend.name,
        final_answer=final_answer,
        final_rows=last_rows,
        elapsed_s=round(time.perf_counter() - t0, 4),
        db_queries=db_queries,
        rows_scanned=rows_scanned,
        steps=max_steps,
        tokens_used=tokens_used,
        routes=routes,
    )
