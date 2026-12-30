#!/usr/bin/env bash
# scripts/verify.sh — wh40k-11e data repo
#
# FUNCTIONAL-FIRST (Dec 27, 2026): stages are labelled and reported in
# priority order — FUNCTIONAL before UNIT. A change is verified when
# its functional scenarios pass; unit tests support edge-case logic and
# regressions, they are not the headline gate.
#
# Functional coverage in this repo (audited Dec 27, 2026):
#   - `tools.wahapedia_sync validate` and `manifest --check` ARE the
#     functional stage: they run the real sync-tool entrypoint against
#     ALL committed catalogue data (43 catalogues) and assert the
#     user-visible result — the data Cogitator actually serves is
#     valid and the manifest matches it. They are run FIRST below.
#   - tests/ (unittest discover) mixes unit tests with integration
#     tests (several files drive the tools' cli_main against temp
#     dirs); as a whole it is the supporting UNIT stage.
#   - GAP (honest): the full sync pipeline sequence is NOT exercised
#     here. ci_sync.sh mutates state between steps (a sync advances
#     the state file, then tests/manifest re-run against the advanced
#     state) and it writes/commits, so it cannot run in a verify
#     script. Dec 25, 2026 lesson: a fix passed its unit test and
#     failed in exactly that pipeline. First scenario to build when
#     closing this gap: run ci_sync.sh end-to-end in a disposable
#     clone against a stubbed Wahapedia snapshot and assert the
#     post-sync validate/manifest/test sequence passes.
#
# Mirrors .github/workflows/validate.yml (translated from the old
# .gitlab-ci.yml test_and_validate job; the PR/push gate) —
# all CI steps still run, reordered functional-first:
#   python3 -m tools.wahapedia_sync validate          (FUNCTIONAL)
#   python3 -m tools.wahapedia_sync manifest --check  (FUNCTIONAL)
#   python3 -m unittest discover -s tests -v           (UNIT)
#
# Deliberately NOT run here:
#   - sync_wahapedia job (`bash tools/ci_sync.sh`): schedule/manual
#     only, and it WRITES and COMMITS catalogue changes. A verify
#     script must never mutate the repo, so the sync is excluded on
#     purpose — see the GAP note above; do not treat a green run here
#     as proof the sync pipeline passes.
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
    echo "=== verify.sh summary (functional first) ==="
    printf '%s\n' "${RESULTS[@]}"
    echo "RESULT: FAIL — stopped at '$name'."
    exit "$rc"
  fi
}

echo "verify.sh — wh40k-11e — repo: $REPO_ROOT"
echo "NOTE: tools/ci_sync.sh (sync_wahapedia job) is intentionally excluded — it writes/commits and runs schedule/manual only in CI."

echo
echo "######## FUNCTIONAL STAGE (primary gate) ########"
run_step "FUNCTIONAL: wahapedia_sync validate over all committed catalogues (CI test_and_validate)" python3 -m tools.wahapedia_sync validate
run_step "FUNCTIONAL: wahapedia_sync manifest --check (CI test_and_validate)" python3 -m tools.wahapedia_sync manifest --check

echo
echo "######## UNIT STAGE (supporting) ########"
run_step "UNIT: unittest discover (CI test_and_validate)" python3 -m unittest discover -s tests -v

echo
echo "=== verify.sh summary (functional first) ==="
printf '%s\n' "${RESULTS[@]}"
echo "SKIP  bash tools/ci_sync.sh (excluded by design — writes/commits, schedule/manual only)"
echo "GAP   Full sync pipeline sequence (state mutation between steps) is not exercised — see header."
echo "RESULT: PASS"
