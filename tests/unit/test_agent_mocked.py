"""Phase 8 & 11 unit tests: mocked Anthropic and Ollama agent loops."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from agent.backends import AgentQBackend, DirectBackend
from agent.llm_agent import check_ollama_ready, run_llm_task


class _FakeAnthropicClient:
    """Mock Anthropic client that issues one run_sql tool call then returns final JSON."""

    def __init__(self) -> None:
        self.calls = 0
        self.messages = self

    def create(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return SimpleNamespace(
                usage=SimpleNamespace(input_tokens=100, output_tokens=50),
                content=[
                    SimpleNamespace(
                        type="tool_use",
                        id="tu_1",
                        name="run_sql",
                        input={
                            "sql": "SELECT COUNT(*) FROM region",
                            "mode": "exact",
                        },
                    )
                ],
            )
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=120, output_tokens=40),
            content=[
                SimpleNamespace(
                    type="text",
                    text='{"columns": ["COUNT(*)"], "rows": [[5]], "summary": "5 regions"}',
                )
            ],
        )


class _FakeOllamaResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeOllamaHTTPClient:
    """Mock Ollama /v1/chat/completions client testing tool-call and JSON-fallback paths."""

    def __init__(self, use_fallback: bool = False) -> None:
        self.calls = 0
        self.use_fallback = use_fallback

    def get(self, url: str, **kwargs):
        return _FakeOllamaResponse({"models": [{"name": "qwen2.5-coder:7b"}]})

    def post(self, url: str, **kwargs):
        self.calls += 1
        if not self.use_fallback:
            if self.calls == 1:
                return _FakeOllamaResponse(
                    {
                        "usage": {"prompt_tokens": 80, "completion_tokens": 30},
                        "choices": [
                            {
                                "message": {
                                    "content": "",
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "function": {
                                                "name": "run_sql",
                                                "arguments": (
                                                    '{"sql": "SELECT COUNT(*) FROM region", '
                                                    '"mode": "exact"}'
                                                ),
                                            },
                                        }
                                    ],
                                }
                            }
                        ],
                    }
                )
            return _FakeOllamaResponse(
                {
                    "usage": {"prompt_tokens": 90, "completion_tokens": 25},
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"columns": ["COUNT(*)"], "rows": [[5]], "summary": "ok"}'
                                ),
                                "tool_calls": [],
                            }
                        }
                    ],
                }
            )
        # Fallback path: 1) invalid JSON -> retry, 2) JSON action, 3) final JSON
        if self.calls == 1:
            return _FakeOllamaResponse(
                {
                    "usage": {"prompt_tokens": 40, "completion_tokens": 10},
                    "choices": [{"message": {"content": "not json yet", "tool_calls": []}}],
                }
            )
        if self.calls == 2:
            return _FakeOllamaResponse(
                {
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"action": "run_sql", '
                                    '"sql": "SELECT COUNT(*) FROM region", "mode": "exact"}'
                                ),
                                "tool_calls": [],
                            }
                        }
                    ],
                }
            )
        return _FakeOllamaResponse(
            {
                "usage": {"prompt_tokens": 60, "completion_tokens": 20},
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"action": "final", "columns": ["COUNT(*)"], '
                                '"rows": [[5]], "summary": "5"}'
                            ),
                            "tool_calls": [],
                        }
                    }
                ],
            }
        )


def test_mocked_anthropic_agent_both_backends(test_client: TestClient, tpch_db_path) -> None:
    aq = AgentQBackend(client=test_client)
    res_aq = run_llm_task(
        task_id="mock-1",
        question="How many regions?",
        backend=aq,
        provider="anthropic",
        client=_FakeAnthropicClient(),
    )
    assert res_aq.final_rows == [[5]]
    assert res_aq.db_queries == 1
    assert res_aq.tokens_used == 310
    assert res_aq.provider == "anthropic"

    direct = DirectBackend(tpch_db_path)
    res_dir = run_llm_task(
        task_id="mock-1",
        question="How many regions?",
        backend=direct,
        provider="anthropic",
        client=_FakeAnthropicClient(),
    )
    assert res_dir.final_rows == [[5]]
    assert res_dir.db_queries == 1


def test_mocked_ollama_tool_call_and_json_fallback(test_client: TestClient) -> None:
    aq = AgentQBackend(client=test_client)
    fake_http = _FakeOllamaHTTPClient(use_fallback=False)
    url, mdl = check_ollama_ready(http_client=fake_http)
    assert mdl == "qwen2.5-coder:7b"

    res = run_llm_task(
        task_id="mock-ollama-1",
        question="How many regions?",
        backend=aq,
        provider="ollama",
        client=fake_http,
    )
    assert res.provider == "ollama"
    assert res.final_rows == [[5]]
    assert res.tokens_used == 225

    fake_fb = _FakeOllamaHTTPClient(use_fallback=True)
    res_fb = run_llm_task(
        task_id="mock-ollama-2",
        question="How many regions?",
        backend=aq,
        provider="ollama",
        client=fake_fb,
    )
    assert res_fb.final_rows == [[5]]
    assert res_fb.steps == 3


def test_on_step_callback_called_with_expected_fields(test_client: TestClient) -> None:
    aq = AgentQBackend(client=test_client)
    events: list[dict] = []

    res = run_llm_task(
        task_id="mock-step-cb",
        question="How many regions?",
        backend=aq,
        provider="ollama",
        client=_FakeOllamaHTTPClient(use_fallback=False),
        on_step=events.append,
    )
    assert res.final_rows == [[5]]
    assert len(events) == 1
    assert len(res.step_logs) == 1
    ev = events[0]
    expected_keys = {
        "step",
        "sql",
        "route",
        "label",
        "status",
        "elapsed_ms",
        "db_queries",
        "estimated_rows_scanned",
        "ci_95",
        "hints",
        "tokens_used",
    }
    assert expected_keys.issubset(ev.keys())
    assert ev["step"] == 1
    assert ev["sql"] == "SELECT COUNT(*) FROM region"
    assert ev["status"] == "ok"
    assert ev["tokens_used"] == 110
