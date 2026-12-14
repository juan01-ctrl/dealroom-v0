#!/usr/bin/env bash
# Run every evaluation suite and the stress scenarios on one provider, and write the reports
# to docs/challenge-evals as <provider>-<version>[-<suite>].json.
#
#   scripts/baseline.sh local v3.0
#   ANTHROPIC_API_KEY=... scripts/baseline.sh claude v3.0
#   scripts/baseline.sh claude v3.0 core scenarios     # only these
#
# Needs the test database (compose.test.yaml) and, for local, Ollama with the model pulled.
# Simulated brands and the rubric judge run only when ANTHROPIC_API_KEY is set.
# A report replaces the previous one only when its run finishes, so starting the script again
# or stopping it never empties a finished report.
set -uo pipefail

provider="${1:?provider: local or claude}"
version="${2:?version label, for example v3.0}"
shift 2
suites=("$@")
[ ${#suites[@]} -eq 0 ] && suites=(core stress memory quality tough replay changes families reliability scenarios)
root="$(cd "$(dirname "$0")/.." && pwd)"
out="$root/docs/challenge-evals"
revision="$(git -C "$root" rev-parse --short HEAD)$(git -C "$root" diff --quiet || echo +local)"
python="${PYTHON:-$root/backend/.venv/bin/python}"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
export CHALLENGE_EVAL_DATABASE_URL="${CHALLENGE_EVAL_DATABASE_URL:-postgresql://challenge_test:isolated-test@127.0.0.1:55433/challenge_test}"
export OLLAMA_URL="${OLLAMA_URL:-http://127.0.0.1:11434}"

if [ "$provider" = claude ] && [ -z "${ANTHROPIC_API_KEY:-}" ]; then
  echo "Set ANTHROPIC_API_KEY to evaluate Claude." >&2
  exit 2
fi
cd "$root/backend" || exit 2

for suite in "${suites[@]}"; do
  name="$provider-$version-$suite.json"
  [ "$suite" = core ] && name="$provider-$version.json"
  if [ "$suite" = retest ]; then
    # Scripted live conversations kept outside the repository: RETEST_SCENARIOS names the file.
    [ -n "${RETEST_SCENARIOS:-}" ] || { echo "Set RETEST_SCENARIOS to run the retest suite." >&2; exit 2; }
    judge=(--no-judge)
    [ -n "${ANTHROPIC_API_KEY:-}" ] && judge=(--parallel 4)
    "$python" -m evals.stress.run --provider "$provider" --scenarios "$RETEST_SCENARIOS" \
      "${judge[@]}" --trials 1 --revision "$revision" --out "$work/$name" > /dev/null 2> "$work/log"
  elif [ "$suite" = scenarios ]; then
    # Qwen answers most turns from the grammar, so two trials are enough; Claude gets three.
    trials=2
    [ "$provider" = claude ] && trials=3
    kind=(--kind scripted --no-judge)
    [ -n "${ANTHROPIC_API_KEY:-}" ] && kind=(--parallel 4)
    "$python" -m evals.stress.run --provider "$provider" "${kind[@]}" --trials "$trials" \
      --revision "$revision" --out "$work/$name" > /dev/null 2> "$work/log"
  else
    "$python" -m evals.challenge --provider "$provider" --suite "$suite" --revision "$revision" \
      > "$work/$name" 2> "$work/log"
  fi
  code=$?
  if [ -s "$work/$name" ]; then
    mv "$work/$name" "$out/$name"
    echo "$suite: exit $code pass $(grep -c ' PASS' "$work/log") fail $(grep -c ' FAIL' "$work/log")"
  else
    echo "$suite: exit $code, no report written. Last lines:" >&2
    tail -5 "$work/log" >&2
  fi
done
