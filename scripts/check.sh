#!/usr/bin/env bash
# CI-style gate: the lockfile is current, code is formatted and lint-clean, tests pass.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked
# Distributor tests need PostgreSQL; start the throwaway container if Docker is available.
if command -v docker >/dev/null 2>&1; then
  docker compose -f docker/compose.test.yml up -d --wait >/dev/null
  # real pg_dump/pg_restore for the backup tests (PostgreSQL 16, in a container)
  export MOMTAHAN_TEST_PG_BIN_DIR="${MOMTAHAN_TEST_PG_BIN_DIR:-$PWD/scripts/test_pg_tools}"
fi
# Front end: design-system build and its guard rails (RTL, tokens only, no inline JS/CSS, no CDN).
if command -v npm >/dev/null 2>&1; then
  npm ci --no-audit --no-fund --loglevel=error
  npm run build --silent
  npm run check --silent
fi
uv run ruff format --check .
uv run ruff check .
uv run pytest
