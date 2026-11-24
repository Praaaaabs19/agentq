.PHONY: install data data-small serve test lint demo eval

UV ?= uv
SF ?= 5
DB_PATH ?= data/tpch_sf5.sqlite

install:
	$(UV) sync --extra dev

data:
	$(UV) run python data/generate_tpch.py --sf $(SF) --out $(DB_PATH)

data-small:
	$(UV) run python data/generate_tpch.py --sf 0.1 --out data/tpch_sf0_1.sqlite

serve:
	$(UV) run uvicorn agentq.api.app:app --host $${AGENTQ_HOST:-127.0.0.1} --port $${AGENTQ_PORT:-8000}

test:
	$(UV) run pytest -q

lint:
	$(UV) run ruff check .
	$(UV) run mypy agentq

demo:
	$(UV) run python scripts/demo_worked_example.py

eval:
	$(UV) run python eval/run_eval.py
	$(UV) run python eval/analyse.py
