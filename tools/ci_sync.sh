#!/usr/bin/env bash
set -euo pipefail

# CI entrypoint for scheduled/manual Wahapedia 11e -> BSData JSON sync.
#
# Environment variables:
#   FORCE_SYNC         - "true" to rebuild even if Last_update.csv is unchanged (default: false)
#   SYNC_MODE          - "commit" (push directly to target branch) or "mr" (open a GitLab MR)
#   GITLAB_SYNC_TOKEN  - GitLab Project Access Token with write_repository scope
#   GITLAB_SYNC_NAME   - Git commit author name (default: Wahapedia Sync Bot)
#   GITLAB_SYNC_EMAIL  - Git commit author email
#   REPORT_DIR         - Directory for sync summary artifacts (default: reports)

REPORT_DIR="${REPORT_DIR:-reports}"
SYNC_MODE="${SYNC_MODE:-commit}"
FORCE_SYNC="${FORCE_SYNC:-false}"

mkdir -p "$REPORT_DIR"

echo "==> Running unit tests before sync..."
python3 -m unittest discover -s tests -v

echo "==> Running Wahapedia 11e sync (FORCE_SYNC=${FORCE_SYNC})..."
SYNC_ARGS=(sync --report-dir "$REPORT_DIR")
if [ "$FORCE_SYNC" = "true" ]; then
  SYNC_ARGS+=(--force)
fi
python3 -m tools.wahapedia_sync "${SYNC_ARGS[@]}"

echo "==> Verifying tests and schema validation after sync..."
python3 -m unittest discover -s tests -v
python3 -m tools.wahapedia_sync validate

echo "==> Recording overlay source verdicts against raw catalogues (if rebuilt)..."
SYNC_STATUS="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get("status", ""))' "$REPORT_DIR/sync-summary.json" 2>/dev/null || echo "")"
if [ "$SYNC_STATUS" = "synced" ]; then
  python3 -m tools.gw_reconcile verdicts \
    --catalogue-dir . \
    --state-file .wahapedia-state.json \
    --output tools/gw_reconcile/source_verdicts.json
else
  echo "==> Wahapedia catalogues were not rebuilt (status=${SYNC_STATUS:-unknown}); preserving existing source verdicts."
fi

echo "==> Running GW points and overlay reconciliation..."
python3 -m tools.gw_reconcile run --report-dir "$REPORT_DIR"

echo "==> Verifying schema validation and manifest after GW reconciliation..."
python3 -m tools.wahapedia_sync validate
python3 -m tools.wahapedia_sync manifest --check

echo "==> Watching GW rules-update pages and errata/faction-pack PDFs (report-only)..."
python3 -m tools.gw_rules watch \
  --report-dir "$REPORT_DIR" \
  --update-snapshots || \
  echo "WARNING: gw_rules watch exited non-zero; continuing (report-only in v1)."

echo "==> Running Phase 2 errata drift checker (report-only)..."
ERRATA_ARGS=(run --report-dir "$REPORT_DIR" --source-verdicts tools/gw_reconcile/source_verdicts.json --reconcile-report "$REPORT_DIR/gw-reconcile-report.json")
if [ -f "$REPORT_DIR/gw-rules-diff.json" ]; then
  ERRATA_ARGS+=(--gw-rules-diff "$REPORT_DIR/gw-rules-diff.json")
fi
python3 -m tools.errata_check "${ERRATA_ARGS[@]}" || \
  echo "WARNING: errata_check exited non-zero; continuing (report-only in v1)."

SYNC_PATHS=(':(glob)*.json' .wahapedia-state.json tools/gw_reconcile/source_verdicts.json tools/gw_rules/snapshots tools/gw_rules/documents.json)

if git diff --quiet -- "${SYNC_PATHS[@]}" && [ -z "$(git status --porcelain -- "${SYNC_PATHS[@]}")" ]; then
  echo "==> No catalogue, manifest, or GW rules snapshot changes detected. Nothing to commit."
  exit 0
fi

echo "==> Changed files:"
git status --short -- "${SYNC_PATHS[@]}"

if [ -z "${GITLAB_SYNC_TOKEN:-}" ]; then
  echo "WARNING: GITLAB_SYNC_TOKEN is not set; skipping git commit/push."
  exit 0
fi

if [ -n "${CI_SERVER_TLS_CA_FILE:-}" ] && [ -f "${CI_SERVER_TLS_CA_FILE}" ]; then
  git config http.sslCAInfo "${CI_SERVER_TLS_CA_FILE}"
fi

git config user.name "${GITLAB_SYNC_NAME:-Wahapedia Sync Bot}"
git config user.email "${GITLAB_SYNC_EMAIL:-wahapedia-sync-bot@users.noreply.gitlab.local}"

LAST_UPDATE="$(python3 -c 'import json; print(json.load(open(".wahapedia-state.json")).get("wahapedia_last_update", "unknown"))')"
TARGET_BRANCH="${CI_COMMIT_REF_NAME:-main}"
REMOTE_URL="https://oauth2:${GITLAB_SYNC_TOKEN}@${CI_SERVER_HOST}/${CI_PROJECT_PATH}.git"

git add -- "${SYNC_PATHS[@]}"
git commit -m "chore(wahapedia): sync 11e catalogues (${LAST_UPDATE})"

if [ "$SYNC_MODE" = "mr" ]; then
  BRANCH_SLUG="$(echo "$LAST_UPDATE" | tr ' :' '--' | tr -cd '0-9-')"
  SYNC_BRANCH="wahapedia/sync-${BRANCH_SLUG:-latest}"
  echo "==> Pushing to branch ${SYNC_BRANCH} and opening Merge Request -> ${TARGET_BRANCH}..."
  git push --force "$REMOTE_URL" "HEAD:refs/heads/${SYNC_BRANCH}" \
    -o merge_request.create \
    -o "merge_request.target=${TARGET_BRANCH}" \
    -o "merge_request.title=chore(wahapedia): sync 11e catalogues (${LAST_UPDATE})" \
    -o merge_request.remove_source_branch
else
  echo "==> Pushing updated catalogues directly to ${TARGET_BRANCH}..."
  git push "$REMOTE_URL" "HEAD:refs/heads/${TARGET_BRANCH}"
fi

echo "==> Sync push complete (${LAST_UPDATE})."
