"""Phase 8 unit tests: mocked LLM agent loop over AgentQBackend and DirectBackend."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from agent.backends import AgentQBackend, DirectBackend
from agent.llm_agent import run_llm_task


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


def test_mocked_llm_agent_both_backends(test_client: TestClient, tpch_db_path) -> None:
    aq = AgentQBackend(client=test_client)
    res_aq = run_llm_task(
        task_id="mock-1",
        question="How many regions?",
        backend=aq,
        client=_FakeAnthropicClient(),
    )
    assert res_aq.final_rows == [[5]]
    assert res_aq.db_queries == 1
    assert res_aq.tokens_used == 310

    direct = DirectBackend(tpch_db_path)
    res_dir = run_llm_task(
        task_id="mock-1",
        question="How many regions?",
        backend=direct,
        client=_FakeAnthropicClient(),
    )
    assert res_dir.final_rows == [[5]]
    assert res_dir.db_queries == 1
