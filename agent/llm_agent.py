"""LLM-based SQL analysis agent supporting Ollama (default) and Anthropic."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

import anthropic
import httpx
from anthropic.types import MessageParam, ToolParam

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

JSON_FALLBACK_INSTRUCTION = (
    'Reply ONLY with a single JSON object. Either call a tool: '
    '{"action": "run_sql", "sql": "...", "mode": "explore|exact|what-if"} '
    'or {"action": "get_schema", "table": null}, '
    'or return the final answer: '
    '{"action": "final", "columns": [...], "rows": [...], "summary": "..."}.'
)


@dataclass
class AgentRunResult:
    """Outcome and telemetry from a single agent task execution."""

    task_id: str
    backend: str
    provider: str
    model: str
    final_answer: dict[str, Any] | None
    final_rows: list[list[Any]]
    elapsed_s: float
    db_queries: int
    rows_scanned: int
    steps: int
    tokens_used: int
    routes: list[str] = field(default_factory=list)
    hints_received: int = 0
    hints_acted_on: int = 0
    probe_logs: list[dict[str, Any]] = field(default_factory=list)
    step_logs: list[dict[str, Any]] = field(default_factory=list)


def _emit_step(
    on_step: Callable[[dict[str, Any]], None] | None,
    step_logs: list[dict[str, Any]],
    *,
    step: int,
    sql: str,
    out: dict[str, Any],
    tokens_used: int,
    is_schema: bool = False,
) -> None:
    cost = out.get("cost") or {}
    approx = out.get("approximation") or {}
    event: dict[str, Any] = {
        "step": step,
        "sql": sql,
        "route": "schema" if is_schema else str(out.get("route", "unknown")),
        "label": "schema" if is_schema else str(out.get("label", "unknown")),
        "status": "ok" if is_schema else str(out.get("status", "unknown")),
        "elapsed_ms": float(cost.get("elapsed_ms", 0.0)),
        "db_queries": int(cost.get("db_queries", 0)),
        "estimated_rows_scanned": int(cost.get("actual_rows_scanned", 0)),
        "ci_95": approx.get("ci_95") or {},
        "hints": out.get("hints") or [],
        "tokens_used": tokens_used,
    }
    step_logs.append(event)
    if on_step is not None:
        on_step(event)


def check_ollama_ready(
    base_url: str | None = None,
    model: str | None = None,
    http_client: Any = None,
) -> tuple[str, str]:
    """Verify Ollama is reachable and `model` is pulled; raise RuntimeError with clear message."""
    url = (base_url or os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")).rstrip("/")
    mdl = model or os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
    root = url[:-3] if url.endswith("/v1") else url
    tags_url = f"{root}/api/tags"
    try:
        if http_client is not None:
            resp = http_client.get(tags_url, timeout=5.0)
        else:
            resp = httpx.get(tags_url, timeout=5.0)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(
            f"Ollama is not reachable at {tags_url}. Start Ollama (`ollama serve`) "
            f"and pull '{mdl}' (`ollama pull {mdl}`). Error: {exc}"
        ) from exc

    models = [m.get("name", "") for m in data.get("models", [])]
    if mdl not in models and not any(m.startswith(mdl.split(":")[0]) for m in models):
        raise RuntimeError(
            f"Ollama model '{mdl}' is not pulled. Available: {models}. "
            f"Run: `ollama pull {mdl}`"
        )
    return url, mdl


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """Extract first JSON object from text, or None if invalid."""
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _build_tools(backend: QueryBackend) -> list[dict[str, Any]]:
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
    return tools


def _run_anthropic_loop(
    *,
    task_id: str,
    question: str,
    backend: QueryBackend,
    model_name: str,
    max_steps: int,
    client: Any,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> AgentRunResult:
    llm = client or anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))
    tools = cast(list[ToolParam], _build_tools(backend))
    messages: list[MessageParam] = [{"role": "user", "content": question}]
    t0 = time.perf_counter()
    db_queries = 0
    rows_scanned = 0
    tokens_used = 0
    routes: list[str] = []
    probe_logs: list[dict[str, Any]] = []
    step_logs: list[dict[str, Any]] = []
    step_logs: list[dict[str, Any]] = []
    hints_received = 0
    hints_acted_on = 0
    pending_suggestions: list[str] = []
    last_sql: str | None = None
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
        tool_uses: list[Any] = [
            b for b in assistant_blocks if getattr(b, "type", None) == "tool_use"
        ]
        if not tool_uses:
            text_parts = [
                getattr(b, "text", "")
                for b in assistant_blocks
                if getattr(b, "type", None) == "text"
            ]
            raw_text = "\n".join(text_parts).strip()
            parsed = _parse_json_object(raw_text)
            if parsed is not None:
                final_answer = parsed
                if "rows" in parsed:
                    last_rows = parsed["rows"]
            else:
                final_answer = {"summary": raw_text}
            return AgentRunResult(
                task_id=task_id,
                backend=backend.name,
                provider="anthropic",
                model=model_name,
                final_answer=final_answer,
                final_rows=last_rows,
                elapsed_s=round(time.perf_counter() - t0, 4),
                db_queries=db_queries,
                rows_scanned=rows_scanned,
                steps=step,
                tokens_used=tokens_used,
                routes=routes,
                hints_received=hints_received,
                hints_acted_on=hints_acted_on,
                probe_logs=probe_logs,
                step_logs=step_logs,
            )

        tool_results: list[dict[str, Any]] = []
        for tu in tool_uses:
            if tu.name == "get_schema":
                out = backend.get_schema(tu.input.get("table"))
                probe_logs.append(
                    {
                        "task_id": task_id,
                        "backend": backend.name,
                        "step": step,
                        "route": "schema",
                        "label": "schema",
                        "db_queries": 0,
                        "rows_scanned": 0,
                    }
                )
                _emit_step(
                    on_step,
                    step_logs,
                    step=step,
                    sql=f"-- get_schema({tu.input.get('table') or 'all'})",
                    out=out,
                    tokens_used=tokens_used,
                    is_schema=True,
                )
            else:
                cur_sql = str(tu.input.get("sql", ""))
                if pending_suggestions and cur_sql != last_sql:
                    if any(s and s.lower() in cur_sql.lower() for s in pending_suggestions) or (
                        last_sql is not None and cur_sql.strip() != last_sql.strip()
                    ):
                        hints_acted_on += 1
                    pending_suggestions = []

                out = backend.run_sql(
                    cur_sql,
                    mode=tu.input.get("mode", "explore"),
                    intent=tu.input.get("intent", ""),
                    what_if_statements=tu.input.get("what_if_statements"),
                    session_id=f"{backend.name}-{task_id}",
                )
                last_sql = cur_sql
                cost = out.get("cost", {})
                db_queries += int(cost.get("db_queries", 0))
                rows_scanned += int(cost.get("actual_rows_scanned", 0))
                route = str(out.get("route", "unknown"))
                routes.append(route)
                probe_logs.append(
                    {
                        "task_id": task_id,
                        "backend": backend.name,
                        "step": step,
                        "route": route,
                        "label": str(out.get("label", "unknown")),
                        "status": str(out.get("status", "unknown")),
                        "db_queries": int(cost.get("db_queries", 0)),
                        "rows_scanned": int(cost.get("actual_rows_scanned", 0)),
                    }
                )
                raw_hints = out.get("hints") or []
                if raw_hints:
                    hints_received += len(raw_hints)
                    pending_suggestions = [
                        str(h.get("suggestion")) for h in raw_hints if h.get("suggestion")
                    ]
                if out.get("status") == "ok":
                    last_rows = out.get("result", {}).get("rows", [])
                _emit_step(
                    on_step,
                    step_logs,
                    step=step,
                    sql=cur_sql,
                    out=out,
                    tokens_used=tokens_used,
                )

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": json.dumps(out)[:8000],
                }
            )
        messages.append(
            cast(MessageParam, {"role": "user", "content": tool_results})
        )

    return AgentRunResult(
        task_id=task_id,
        backend=backend.name,
        provider="anthropic",
        model=model_name,
        final_answer=final_answer,
        final_rows=last_rows,
        elapsed_s=round(time.perf_counter() - t0, 4),
        db_queries=db_queries,
        rows_scanned=rows_scanned,
        steps=max_steps,
        tokens_used=tokens_used,
        routes=routes,
        hints_received=hints_received,
        hints_acted_on=hints_acted_on,
        probe_logs=probe_logs,
        step_logs=step_logs,
    )


def _run_ollama_loop(
    *,
    task_id: str,
    question: str,
    backend: QueryBackend,
    base_url: str,
    model_name: str,
    max_steps: int,
    seed: int,
    http_client: Any,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> AgentRunResult:
    """Run agent loop against Ollama OpenAI-compatible /chat/completions with JSON fallback."""
    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in _build_tools(backend)
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n{JSON_FALLBACK_INSTRUCTION}"},
        {"role": "user", "content": question},
    ]
    t0 = time.perf_counter()
    db_queries = 0
    rows_scanned = 0
    tokens_used = 0
    routes: list[str] = []
    probe_logs: list[dict[str, Any]] = []
    step_logs: list[dict[str, Any]] = []
    hints_received = 0
    hints_acted_on = 0
    pending_suggestions: list[str] = []
    last_sql: str | None = None
    last_rows: list[list[Any]] = []
    final_answer: dict[str, Any] | None = None
    bad_json_retried = False
    endpoint = f"{base_url.rstrip('/')}/chat/completions"

    for step in range(1, max_steps + 1):
        payload = {
            "model": model_name,
            "messages": messages,
            "tools": openai_tools,
            "temperature": 0,
            "seed": seed,
        }
        if http_client is not None:
            resp = http_client.post(endpoint, json=payload, timeout=120.0)
        else:
            resp = httpx.post(endpoint, json=payload, timeout=120.0)
        resp.raise_for_status()
        data = resp.json()

        usage = data.get("usage") or {}
        tokens_used += int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))

        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        content = str(msg.get("content") or "").strip()
        messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})

        # 1. Native OpenAI tool calling
        if tool_calls:
            bad_json_retried = False
            for tc in tool_calls:
                fn = tc.get("function") or {}
                fname = fn.get("name", "")
                raw_args = fn.get("arguments", "{}")
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                if fname == "get_schema":
                    out = backend.get_schema(args.get("table"))
                    probe_logs.append(
                        {
                            "task_id": task_id,
                            "backend": backend.name,
                            "step": step,
                            "route": "schema",
                            "label": "schema",
                            "db_queries": 0,
                            "rows_scanned": 0,
                        }
                    )
                    _emit_step(
                        on_step,
                        step_logs,
                        step=step,
                        sql=f"-- get_schema({args.get('table') or 'all'})",
                        out=out,
                        tokens_used=tokens_used,
                        is_schema=True,
                    )
                else:
                    cur_sql = str(args.get("sql", ""))
                    if pending_suggestions and cur_sql != last_sql:
                        if any(
                            s and s.lower() in cur_sql.lower() for s in pending_suggestions
                        ) or (last_sql is not None and cur_sql.strip() != last_sql.strip()):
                            hints_acted_on += 1
                        pending_suggestions = []
                    out = backend.run_sql(
                        cur_sql,
                        mode=args.get("mode", "explore"),
                        intent=args.get("intent", ""),
                        what_if_statements=args.get("what_if_statements"),
                        session_id=f"{backend.name}-{task_id}",
                    )
                    last_sql = cur_sql
                    cost = out.get("cost", {})
                    db_queries += int(cost.get("db_queries", 0))
                    rows_scanned += int(cost.get("actual_rows_scanned", 0))
                    route = str(out.get("route", "unknown"))
                    routes.append(route)
                    probe_logs.append(
                        {
                            "task_id": task_id,
                            "backend": backend.name,
                            "step": step,
                            "route": route,
                            "label": str(out.get("label", "unknown")),
                            "status": str(out.get("status", "unknown")),
                            "db_queries": int(cost.get("db_queries", 0)),
                            "rows_scanned": int(cost.get("actual_rows_scanned", 0)),
                        }
                    )
                    raw_hints = out.get("hints") or []
                    if raw_hints:
                        hints_received += len(raw_hints)
                        pending_suggestions = [
                            str(h.get("suggestion")) for h in raw_hints if h.get("suggestion")
                        ]
                    if out.get("status") == "ok":
                        last_rows = out.get("result", {}).get("rows", [])
                    _emit_step(
                        on_step,
                        step_logs,
                        step=step,
                        sql=cur_sql,
                        out=out,
                        tokens_used=tokens_used,
                    )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id", f"tc_{step}"),
                        "content": json.dumps(out)[:8000],
                    }
                )
            continue

        # 2. JSON-action fallback
        parsed = _parse_json_object(content)
        if parsed is None:
            if not bad_json_retried:
                bad_json_retried = True
                messages.append(
                    {
                        "role": "user",
                        "content": f"Invalid JSON. {JSON_FALLBACK_INSTRUCTION}",
                    }
                )
                continue
            final_answer = {"summary": content}
            break

        bad_json_retried = False
        action = str(parsed.get("action") or parsed.get("name") or "").lower()
        args_obj = parsed.get("arguments") if isinstance(parsed.get("arguments"), dict) else parsed
        if action == "run_sql":
            cur_sql = str(args_obj.get("sql", ""))
            if pending_suggestions and cur_sql != last_sql:
                if any(s and s.lower() in cur_sql.lower() for s in pending_suggestions) or (
                    last_sql is not None and cur_sql.strip() != last_sql.strip()
                ):
                    hints_acted_on += 1
                pending_suggestions = []
            out = backend.run_sql(
                cur_sql,
                mode=str(args_obj.get("mode", "explore")),
                intent=str(args_obj.get("intent", "")),
                what_if_statements=args_obj.get("what_if_statements"),
                session_id=f"{backend.name}-{task_id}",
            )
            last_sql = cur_sql
            cost = out.get("cost", {})
            db_queries += int(cost.get("db_queries", 0))
            rows_scanned += int(cost.get("actual_rows_scanned", 0))
            route = str(out.get("route", "unknown"))
            routes.append(route)
            probe_logs.append(
                {
                    "task_id": task_id,
                    "backend": backend.name,
                    "step": step,
                    "route": route,
                    "label": str(out.get("label", "unknown")),
                    "status": str(out.get("status", "unknown")),
                    "db_queries": int(cost.get("db_queries", 0)),
                    "rows_scanned": int(cost.get("actual_rows_scanned", 0)),
                }
            )
            raw_hints = out.get("hints") or []
            if raw_hints:
                hints_received += len(raw_hints)
                pending_suggestions = [
                    str(h.get("suggestion")) for h in raw_hints if h.get("suggestion")
                ]
            if out.get("status") == "ok":
                last_rows = out.get("result", {}).get("rows", [])
            _emit_step(
                on_step,
                step_logs,
                step=step,
                sql=cur_sql,
                out=out,
                tokens_used=tokens_used,
            )
            messages.append({"role": "user", "content": json.dumps(out)[:8000]})
            continue
        if action == "get_schema" and backend.supports_schema_tool:
            out = backend.get_schema(args_obj.get("table"))
            probe_logs.append(
                {
                    "task_id": task_id,
                    "backend": backend.name,
                    "step": step,
                    "route": "schema",
                    "label": "schema",
                    "db_queries": 0,
                    "rows_scanned": 0,
                }
            )
            _emit_step(
                on_step,
                step_logs,
                step=step,
                sql=f"-- get_schema({args_obj.get('table') or 'all'})",
                out=out,
                tokens_used=tokens_used,
                is_schema=True,
            )
            messages.append({"role": "user", "content": json.dumps(out)[:8000]})
            continue

        # Final answer (either action == "final" or plain {"columns":..., "rows":...})
        final_answer = parsed
        if "rows" in parsed and isinstance(parsed["rows"], list):
            last_rows = parsed["rows"]
        return AgentRunResult(
            task_id=task_id,
            backend=backend.name,
            provider="ollama",
            model=model_name,
            final_answer=final_answer,
            final_rows=last_rows,
            elapsed_s=round(time.perf_counter() - t0, 4),
            db_queries=db_queries,
            rows_scanned=rows_scanned,
            steps=step,
            tokens_used=tokens_used,
            routes=routes,
            hints_received=hints_received,
            hints_acted_on=hints_acted_on,
            probe_logs=probe_logs,
            step_logs=step_logs,
        )

    return AgentRunResult(
        task_id=task_id,
        backend=backend.name,
        provider="ollama",
        model=model_name,
        final_answer=final_answer,
        final_rows=last_rows,
        elapsed_s=round(time.perf_counter() - t0, 4),
        db_queries=db_queries,
        rows_scanned=rows_scanned,
        steps=max_steps,
        tokens_used=tokens_used,
        routes=routes,
        hints_received=hints_received,
        hints_acted_on=hints_acted_on,
        probe_logs=probe_logs,
        step_logs=step_logs,
    )


def run_llm_task(
    *,
    task_id: str,
    question: str,
    backend: QueryBackend,
    provider: str | None = None,
    model: str | None = None,
    max_steps: int = 15,
    seed: int = 42,
    client: Any = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> AgentRunResult:
    """Run an LLM agent loop over `question` using `backend` (Ollama default or Anthropic)."""
    prov = (provider or os.environ.get("LLM_PROVIDER", "ollama")).lower()
    if prov == "anthropic":
        model_name = model or os.environ.get("AGENTQ_LLM_MODEL", "claude-sonnet-4-20250514")
        return _run_anthropic_loop(
            task_id=task_id,
            question=question,
            backend=backend,
            model_name=model_name,
            max_steps=max_steps,
            client=client,
            on_step=on_step,
        )
    if prov == "ollama":
        base_url = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
        model_name = model or os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:7b")
        if client is None:
            check_ollama_ready(base_url=base_url, model=model_name)
        return _run_ollama_loop(
            task_id=task_id,
            question=question,
            backend=backend,
            base_url=base_url,
            model_name=model_name,
            max_steps=max_steps,
            seed=seed,
            http_client=client,
            on_step=on_step,
        )
    raise ValueError(f"Unsupported LLM_PROVIDER: {prov}")
