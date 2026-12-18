#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

(cd backend && uv run --locked python -c   'import json; from app.challenge.api import create_app; from app.challenge.store import ChatStore; print(json.dumps(create_app(ChatStore("")).openapi()))')   > "$work/openapi.json"
cd frontend
./node_modules/.bin/openapi-typescript "$work/openapi.json" -o src/api.generated.ts "$@"
