#!/usr/bin/env bash
# CI-style gate: the lockfile is current, code is formatted and lint-clean, tests pass.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked
# Distributor tests need PostgreSQL; start the throwaway container if Docker is available.
if command -v docker >/dev/null 2>&1; then
  docker compose -f docker/compose.test.yml up -d --wait >/dev/null
fi
uv run ruff format --check .
uv run ruff check .
uv run pytest
