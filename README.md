Warhammer 40,000: 11th Edition
==============================

BSData-compatible JSON datafiles for Warhammer 40,000 11th Edition, kept up to date automatically from [Wahapedia's 11th Edition Data Export](https://wahapedia.ru/wh40k11ed/the-rules/data-export/).

> **Powered by Wahapedia** — Datasheets, points, detachments, enhancements, stratagems, and wargear options are sourced from Wahapedia's bulk CSV exports and compiled into BSData JSON catalogues referencing `Warhammer 40,000.json`.

## Automatic Sync Pipeline (`tools/wahapedia_sync`)

Requires Python 3.10+ (standard library only, no external dependencies).

### Local CLI Usage

```bash
# Check if Wahapedia has published a newer Last_update.csv
python3 -m tools.wahapedia_sync check

# Full sync: check -> download CSVs -> rebuild all 43 catalogues -> validate -> update .wahapedia-state.json
python3 -m tools.wahapedia_sync sync

# Force a full rebuild even if Last_update.csv matches .wahapedia-state.json
python3 -m tools.wahapedia_sync sync --force

# Download CSVs only (into .wahapedia-cache/)
python3 -m tools.wahapedia_sync fetch

# Rebuild a single faction or catalogue from cached CSVs
python3 -m tools.wahapedia_sync build --faction ORK
python3 -m tools.wahapedia_sync build --catalogue "Orks.json"

# Validate all generated BSData JSON catalogues
python3 -m tools.wahapedia_sync validate -v

# Regenerate or verify index.json (list-builder manifest) and build GitLab Pages bundle
python3 -m tools.wahapedia_sync manifest
python3 -m tools.wahapedia_sync manifest --check
python3 -m tools.wahapedia_sync manifest --pages-dir public

# Run the unit & integration test suite
python3 -m unittest discover -s tests -v
```

### What Gets Generated

- **Preserved BSData IDs & Schema:** Keeps existing catalogue `id`s, filenames, `gameSystemId` (`sys-352e-adc2-7639-d610`), profile types, cost types, and core GameSystem rule/category links.
- **List-Builder Manifest (`index.json`) & GitLab Pages Feed:** `index.json` catalogs `Warhammer 40,000.json` and all 44 catalogues with `id`, `name`, `urlPath`, `revision`, `library`, `factionIds`, `catalogueLinks`, unit/detachment/enhancement counts, byte sizes, and SHA-256 checksums. On every push to `main`, GitLab Pages publishes `index.json`, `index.html`, and every `.json` catalogue over HTTPS.
- **11th Edition Rules Fidelity:**
  - Multi-size `Unit Size` groups with accurate points deltas.
  - 11th Edition tiered copy surcharges (`YOUR 2ND+`, `YOUR 3RD+`, `YOUR 4TH+ UNIT COSTS`) via `localConditionGroups` (`before` + `instanceOf`).
  - Paid `WARGEAR OPTIONS` (`per <weapon>` costs) attached to parsed wargear replacement/add-on `selectionEntryGroups` & `selectionEntries`.
  - Detachments with 11th Edition `Detachment Points` costs, `3DP Detachment` tags, Force Disposition categories (`Take and Hold`, `Disruption`, `Purge the Foe`, `Priority Assets`, `Reconnaissance`), Space Marine chapter DP overrides (`Detachments_chapter_dp.csv`), detachment abilities, and stratagems.
  - Enhancements grouped by Detachment (auto-hidden unless that Detachment is selected) with `Enhancements` cost tracking and weapon profiles (`Enhancements_wargear.csv`).
  - `Leading` / `Supporting` associations from `Datasheets_leader.csv`, Legends gating via `Show Legends`, and clean plain-text rule descriptions.
  - Space Marine chapter catalogues inherit `Imperium - Space Marines.json` without duplicating root `Detachment` / `Warlord` / `Enhancements` entries.

### GitLab CI/CD Automation (`.gitlab-ci.yml`)

The pipeline has three stages:

1. **`test_and_validate`** (pushes & MRs): Runs `unittest`, validates all 43 generated catalogues, and verifies `index.json` is up to date.
2. **`sync_wahapedia`** (daily schedule at `06:00 UTC` or manual web trigger): Runs [`tools/ci_sync.sh`](tools/ci_sync.sh) under `resource_group: wahapedia-sync`. Checks `Last_update.csv`; if updated, rebuilds and validates all catalogues + `index.json`, saves `reports/sync-summary.{md,json}` as an artifact, and pushes directly to `main` (triggering `test_and_validate` + `pages`). Set `SYNC_MODE=mr` to open a Merge Request instead, or `FORCE_SYNC=true` to force a rebuild.
3. **`pages`** (pushes to `main`): Builds `public/` (`index.html`, `index.json`, `Warhammer 40,000.json`, and all catalogues) and publishes GitLab Pages.

#### One-Step GitLab Setup (`tools/setup_gitlab_ci.py`)

Create a GitLab Project Access Token with `write_repository` scope (for `GITLAB_SYNC_TOKEN`) and use an `api`-scoped token to configure the project automatically:

```bash
export GITLAB_ADMIN_TOKEN="<token with api scope>"
export GITLAB_SYNC_TOKEN="<project access token with write_repository scope>"

# Preview changes first
python3 tools/setup_gitlab_ci.py --dry-run

# Configure GITLAB_SYNC_TOKEN variable + daily 06:00 UTC schedule on main
python3 tools/setup_gitlab_ci.py --cron "0 6 * * *" --ref main
```

(Pass `--insecure` if your self-hosted GitLab uses a self-signed certificate, or `--trigger` to run the first scheduled sync immediately.)
