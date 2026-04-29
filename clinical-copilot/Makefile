.PHONY: install check check-integration eval audit-deps format clean

install:
	pip install -e ".[dev]"

check:
	ruff format --check app tests
	ruff check app tests
	mypy app
	pytest tests/unit -v

check-integration:
	pytest tests/integration -v

eval:
	python eval/run_eval.py

audit-deps:
	pip-audit --skip-editable

format:
	ruff format app tests
	ruff check --fix app tests

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage
