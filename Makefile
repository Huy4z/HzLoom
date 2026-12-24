.PHONY: setup dev lint format check check-gpu

# Reference versions are pinned in .python-version, .node-version and docs.
setup:
	python3 tools/development/check_environment.py
	uv sync --locked
	npm --prefix web ci

dev:
	uv run --locked python tools/development/dev.py

lint:
	uv run --locked ruff check src tests tools

format:
	uv run --locked ruff format src tests tools

check: lint
	uv run --locked mypy src
	uv run --locked pytest -m "not gpu"
	npm --prefix web test
	npm --prefix web run build

check-gpu:
	uv run --locked python tools/development/check_gpu.py
