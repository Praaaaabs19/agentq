.PHONY: install data data-small data-sf1 serve ui test lint demo eval eval-sf01 eval-sf1 eval-sf5 duckdb-sf01 duckdb-sf1 duckdb-sf5 gt-sf01 gt-sf1 gt-sf5

UV ?= uv
SF ?= 5
DB_PATH ?= data/tpch_sf5.sqlite
REPS ?= 5
SEED ?= 42

install:
	$(UV) sync --extra dev

data:
	$(UV) run python data/generate_tpch.py --sf $(SF) --out $(DB_PATH)

data-sf1:
	$(UV) run python data/generate_tpch.py --sf 1 --out data/tpch_sf1.sqlite

data-small:
	$(UV) run python data/generate_tpch.py --sf 0.1 --out data/tpch_sf0_1.sqlite

serve:
	$(UV) run uvicorn agentq.api.app:app --host $${AGENTQ_HOST:-127.0.0.1} --port $${AGENTQ_PORT:-8000}

ui:
	$(UV) run streamlit run ui/app.py

test:
	$(UV) run pytest -q

lint:
	$(UV) run ruff check .
	$(UV) run mypy agentq

demo:
	$(UV) run python scripts/demo_worked_example.py

eval-sf01:
	$(UV) run python eval/run_eval.py --sf 0.1 --db data/tpch_sf0_1.sqlite --reps $(REPS) --seed $(SEED) --out eval/results/eval_sf0_1.jsonl --csv-out eval/results/raw_sf0_1.csv

eval-sf1:
	$(UV) run python eval/run_eval.py --sf 1 --db data/tpch_sf1.sqlite --reps $(REPS) --seed $(SEED) --out eval/results/eval_sf1.jsonl --csv-out eval/results/raw_sf1.csv

eval-sf5:
	$(UV) run python eval/run_eval.py --sf 5 --db data/tpch_sf5.sqlite --reps 3 --seed $(SEED) --timeout-s 300 --out eval/results/eval_sf5.jsonl --csv-out eval/results/raw_sf5.csv

eval: eval-sf01
	$(UV) run python eval/analyse.py

duckdb-sf01:
	$(UV) run python scripts/sqlite_to_duckdb.py --sqlite data/tpch_sf0_1.sqlite --out data/tpch_sf0_1.duckdb

duckdb-sf1:
	$(UV) run python scripts/sqlite_to_duckdb.py --sqlite data/tpch_sf1.sqlite --out data/tpch_sf1.duckdb

duckdb-sf5:
	$(UV) run python scripts/sqlite_to_duckdb.py --sqlite data/tpch_sf5.sqlite --out data/tpch_sf5.duckdb

gt-sf01:
	$(UV) run python eval/build_ground_truth.py --sf 0.1 --duckdb data/tpch_sf0_1.duckdb

gt-sf1:
	$(UV) run python eval/build_ground_truth.py --sf 1 --duckdb data/tpch_sf1.duckdb

gt-sf5:
	$(UV) run python eval/build_ground_truth.py --sf 5 --duckdb data/tpch_sf5.duckdb
