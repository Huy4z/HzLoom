.PHONY: setup dev lint format check check-gpu

# Reference versions are pinned in .python-version, .node-version and docs.
setup:
	python3 tools/development/check_environment.py
	uv sync --locked
	npm --prefix web ci
	python3 tools/development/install_hook.py

dev:
	uv run --locked python tools/development/dev.py

lint:
	uv run --locked ruff check src tests tools
	uv run --locked python tools/development/quality.py

format:
	uv run --locked python tools/development/quality.py --write

check: lint
	uv run --locked mypy
	uv run --locked python -m pytest -m "not gpu"
	npm --prefix web test
	npm --prefix web run build

check-gpu:
	uv run --locked python tools/development/check_gpu.py
