.PHONY: install check check-integration check-all eval latency-cost-report audit-deps format clean

install:
	pip install -e ".[dev]"

check:
	ruff format --check app tests
	ruff check app tests
	mypy app
	pytest tests/unit -v

check-integration:
	pytest tests/integration -v

# Unit + integration tests in one shot. Skips lint/typecheck for speed;
# use ``make check`` first (or alongside) when you want the full
# pre-commit gate.
check-all:
	pytest tests/unit tests/integration -v

eval:
	python eval/run_eval.py

latency-cost-report:
	python -m app.reports.latency_cost --since-hours $${SINCE_HOURS:-24}

audit-deps:
	pip-audit --skip-editable

format:
	ruff format app tests
	ruff check --fix app tests

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage
