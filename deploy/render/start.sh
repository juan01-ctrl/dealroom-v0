#!/bin/sh
# Free-tier entry point: Render has no free background workers, so one service runs
# migrations, the worker (restarted if it exits) and the web app with the API.
set -e
# Set RESET_DEMO_TOKEN to a new value to clear conversations once (app/challenge/reset_demo.py).
# Set DELETE_BRAND_PREFIX (e.g. "ST-") to delete only the conversations of one test run, once.
if [ -n "$RESET_DEMO_TOKEN" ] || [ -n "$DELETE_BRAND_PREFIX" ]; then python -m app.challenge.reset_demo; fi
python -m app.challenge.migrate
(
  while true; do
    python -m app.challenge.worker || echo "worker exited with $?; restarting in 3 s" >&2
    sleep 3
  done
) &
exec uvicorn app.render_web:app --host 0.0.0.0 --port "${PORT:-10000}"
