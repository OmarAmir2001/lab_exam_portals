#!/usr/bin/env bash
# CI-style gate: the lockfile is current, code is formatted and lint-clean, tests pass.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest
