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

# Run the unit & integration test suite
python3 -m unittest discover -s tests -v
```

### What Gets Generated

- **Preserved BSData IDs & Schema:** Keeps existing catalogue `id`s, filenames, `gameSystemId` (`sys-352e-adc2-7639-d610`), profile types, cost types, and core GameSystem rule/category links.
- **11th Edition Rules Fidelity:**
  - Multi-size `Unit Size` groups with accurate points deltas.
  - 11th Edition tiered copy surcharges (`YOUR 2ND+`, `YOUR 3RD+`, `YOUR 4TH+ UNIT COSTS`) via `localConditionGroups` (`before` + `instanceOf`).
  - Paid `WARGEAR OPTIONS` (`per <weapon>` costs) attached to parsed wargear replacement/add-on `selectionEntryGroups` & `selectionEntries`.
  - Detachments with 11th Edition `Detachment Points` costs, `3DP Detachment` tags, Force Disposition categories (`Take and Hold`, `Disruption`, `Purge the Foe`, `Priority Assets`, `Reconnaissance`), Space Marine chapter DP overrides (`Detachments_chapter_dp.csv`), detachment abilities, and stratagems.
  - Enhancements grouped by Detachment (auto-hidden unless that Detachment is selected) with `Enhancements` cost tracking and weapon profiles (`Enhancements_wargear.csv`).
  - `Leading` / `Supporting` associations from `Datasheets_leader.csv`, Legends gating via `Show Legends`, and clean plain-text rule descriptions.
  - Space Marine chapter catalogues inherit `Imperium - Space Marines.json` without duplicating root `Detachment` / `Warlord` / `Enhancements` entries.

### GitLab CI Scheduled Automation (`.gitlab-ci.yml`)

1. In GitLab (**Settings -> Access Tokens**), create a Project Access Token with the `write_repository` scope (Maintainer or Developer role if pushing to a protected branch).
2. In **Settings -> CI/CD -> Variables**, add `GITLAB_SYNC_TOKEN` (masked & protected) set to that token.
3. In **Build -> Pipeline schedules**, create a schedule (e.g., daily at `06:00` UTC) on `main`.

When the schedule runs, GitLab CI checks Wahapedia's `Last_update.csv`; if new data is available, it downloads the CSVs, rebuilds and validates all 43 catalogues, updates `.wahapedia-state.json`, and pushes a commit with `[skip ci]`.
