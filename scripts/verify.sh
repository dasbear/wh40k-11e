#!/usr/bin/env bash
# scripts/verify.sh — wh40k-11e data repo
#
# Mirrors .gitlab-ci.yml, test_and_validate job (the MR/push gate):
#   python3 -m unittest discover -s tests -v
#   python3 -m tools.wahapedia_sync validate
#   python3 -m tools.wahapedia_sync manifest --check
#
# Deliberately NOT run here:
#   - sync_wahapedia job (`bash tools/ci_sync.sh`): schedule/manual only,
#     and it WRITES and COMMITS catalogue changes. A verify script must
#     never mutate the repo, so the sync is excluded on purpose. Verify
#     the read-only validate/manifest steps above; run a sync only as
#     its own explicitly-approved task. (Dec 25, 2026 lesson: a fix that
#     passed its unit test failed in the full sync pipeline — when a
#     change touches ci_sync.sh or the sync path, unit/validate checks
#     alone are not enough; flag that gap instead of hiding it.)
#   - pages job: a deploy step, not verification.
#
# Usage: scripts/verify.sh   (runnable from any cwd)
# Exit:  0 = all steps passed, non-zero = first failing step.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: 'python3' not found on PATH. CI uses python:3.12-slim; install Python 3, then re-run." >&2
  exit 2
fi

declare -a RESULTS=()
run_step() {
  local name="$1"; shift
  echo
  echo "=== $name ==="
  echo "\$ $*"
  if "$@"; then
    RESULTS+=("PASS  $name")
    echo "--- PASS: $name"
  else
    local rc=$?
    RESULTS+=("FAIL  $name (exit $rc)")
    echo "--- FAIL: $name (exit $rc)"
    echo
    echo "=== verify.sh summary ==="
    printf '%s\n' "${RESULTS[@]}"
    echo "RESULT: FAIL — stopped at '$name' (CI would fail here too)."
    exit "$rc"
  fi
}

echo "verify.sh — wh40k-11e — repo: $REPO_ROOT"
echo "NOTE: tools/ci_sync.sh (sync_wahapedia job) is intentionally excluded — it writes/commits and runs schedule/manual only in CI."

run_step "unittest discover (CI test_and_validate)" python3 -m unittest discover -s tests -v
run_step "wahapedia_sync validate (CI test_and_validate)" python3 -m tools.wahapedia_sync validate
run_step "wahapedia_sync manifest --check (CI test_and_validate)" python3 -m tools.wahapedia_sync manifest --check

echo
echo "=== verify.sh summary ==="
printf '%s\n' "${RESULTS[@]}"
echo "SKIP  bash tools/ci_sync.sh (excluded by design — writes/commits, schedule/manual only)"
echo "RESULT: PASS"
