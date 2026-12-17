#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
root="$PWD"

if [[ $# -gt 1 || (${1:-} != "" && ${1:-} != --fast) ]]; then
  echo "Usage: scripts/check.sh [--fast]" >&2
  exit 2
fi

cd "$root/backend"
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked basedpyright
uv run --locked pytest -q tests/test_turn_import_boundaries.py

cd "$root/frontend"
if [[ ${1:-} != --fast || ! -x node_modules/.bin/biome || ! -x node_modules/.bin/openapi-typescript ]]; then
  npm ci
fi
npm run lint
"$root/scripts/api-types.sh" --check

if [[ ${1:-} == --fast ]]; then
  exit 0
fi

cd "$root/backend"
export CHALLENGE_TEST_DATABASE_URL="${CHALLENGE_TEST_DATABASE_URL:-postgresql://challenge_test:isolated-test@127.0.0.1:55433/challenge_test}"
env -u ANTHROPIC_API_KEY LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false \
  uv run --locked pytest -q -n "${CHECK_WORKERS:-4}" --dist worksteal --cov=app --cov-branch --cov-report=
uv run --locked coverage report

cd "$root/frontend"
npm test
env -u REAL_STACK_URL npm run test:e2e
