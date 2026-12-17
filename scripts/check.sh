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

if [[ ${1:-} == --fast ]]; then
  exit 0
fi

export CHALLENGE_TEST_DATABASE_URL="${CHALLENGE_TEST_DATABASE_URL:-postgresql://challenge_test:isolated-test@127.0.0.1:55433/challenge_test}"
env -u ANTHROPIC_API_KEY -u LANGSMITH_TRACING uv run --locked coverage run --branch --source app -m pytest -q
uv run --locked coverage report

cd "$root/frontend"
npm ci
npm test
env -u REAL_STACK_URL npm run test:e2e
