# `tools/errata_check` — Phase 2 Errata Drift Checker

Automated, read-only drift checker for `wh40k-11e` BSData JSON catalogues. Encodes the 8 check classes from the Dec 14, 2026 12-faction manual sweep so Wahapedia sync / MFM drift is detected automatically in CI.

Report-only in v1 (exits `0` after writing `drift-report.json` and `drift-report.md`; returns `2` only on configuration/schema errors in assertions, registries, or baseline; optional `--fail-on-new` exits `1` when new findings appear).

## CLI Usage

```bash
# Run against post-overlay catalogues on disk (CI mode, consuming gw_reconcile report)
python3 -m tools.errata_check run \
  --report-dir reports \
  --reconcile-report reports/gw-reconcile-report.json

# Run locally against un-synced repo data, applying overlay.json in memory (read-only)
python3 -m tools.errata_check run --apply-overlay --report-dir reports
```

## Check Classes

1. **`points-coverage`** — Verifies every unit in every managed catalogue has a numeric base `pts > 0`, every offered `Unit Size` band has a numeric `pts` delta with `delta >= 0` and `base + delta > 0`, and every copy-surcharge modifier has a valid threshold and non-negative increment. Emits per-catalogue `(units_checked, bands_checked)` coverage so silence always means verified.
2. **`enhancement-eligibility`** (Acastus class) — Full-text scan of all ability/rule/profile/sharedRule texts on every playable unit for `/cannot\s+be\s+given\s+an\s+enhancement/i`. Asserts that matching units have zero `ELIGIBLE_ENH` IDs and no `Enhancements` entryLink or inline group.
3. **`leader-list-consistency`** — For every playable unit carrying a `Leader` or `Support` ability profile, asserts set equality between the bulleted unit list in the ability description and the structured `associations` conditions (and flags unparseable text or missing associations).
4. **`phantom-id-census`** — Checks every `ELIGIBLE_ENH` ID referenced across all playable catalogues against all defined enhancement IDs in the corpus. Reports per-catalogue census counts every run; baseline diffing flags any new phantom ID or resolved ID.
5. **`cross-catalogue-agreement`** — Verifies that units representing the same datasheet across catalogues agree on base points, size bands, and copy-count surcharges across:
   - Embedded ally copies vs their canonical home faction catalogue (e.g., World Eaters Blood Legions / Death Guard Plague Legions / Thousand Sons Scintillating Legions / Emperor's Children Legions of Excess vs Chaos Daemons; GSC vs Astra Militarum/Tyranids; CK/CD vs CSM; IK vs AdMech).
   - Shared library catalogues vs playable catalogues sharing `faction_ids`.
   - Same-faction cross-catalogue duplicates (and untagged cross-catalogue fixtures).
   Distinct faction homonyms with different `Faction:` keywords (e.g., CSM vs Death Guard `Chaos Rhino`) are counted separately in coverage.
6. **`detachment-registry`** — Checks every expected detachment in `registries/detachments.json` exists and is visible when that faction's catalogue is primary (resolving `catalogueLinks` and chapter `notInstanceOf` visibility modifiers for Space Marine chapters).
7. **`errata-assertions`** — Evaluates every per-faction assertion file in `assertions/<faction>.json`.
8. **`overlay-obsolescence`** — Reads `tools/gw_reconcile/source_verdicts.json` (recorded against raw Wahapedia catalogues before `gw_reconcile` applies the overlay) and flags an `overlay.json` entry ONLY when its recorded source verdict is `noop`. Entries recorded `applied` or `error`, entries without a recorded verdict (or when the state file is missing), and stale verdicts for retired entries are never flagged as obsolete.

## Assertion JSON Schema (`assertions/<faction>.json`)

```json
{
  "schemaVersion": 1,
  "faction": "necrons",
  "assertions": [
    {
      "id": "necrons-27-silent-king-relentless-march",
      "catalogue": "Necrons.json",
      "target": "The Silent King",
      "targetType": "unit",
      "check": "ability-text-not-contains",
      "ability": "Relentless March (Aura)",
      "expected": "(excluding Monster units)",
      "source": "Faction Pack: Necrons v1.4, Rules Updates p.30",
      "date": "2026-12-09",
      "note": "Errata removes Monster exclusion from Relentless March (Aura)"
    }
  ]
}
```

### Common fields (required)

| Field | Type | Description |
| --- | --- | --- |
| `id` | string | Globally unique assertion identifier (used in finding keys). |
| `catalogue` | string | Target BSData catalogue filename (e.g., `"Necrons.json"`). |
| `target` | string | Unit, detachment, or enhancement name (normalized match). |
| `check` | string | One of the 8 check types below. |
| `expected` | varies | Expected value for `check`. |
| `source` | string | Provenance copied from the sweep checklist / GW document. |
| `date` | string | ISO date (or document legal date) from the checklist row. |

Optional common fields: `targetType` (`"unit"` default, `"detachment"`, `"enhancement"`), `detachment` (disambiguates enhancements sharing a name across detachments), `note`.

### Supported `check` types

| `check` | Extra fields | `expected` | Semantics |
| --- | --- | --- | --- |
| `category-present` | — | `string` | Target has matching categoryLink (fails if target missing). |
| `category-absent` | — | `string` | Target lacks matching categoryLink (fails if target missing). |
| `profile-field-equals` | `field` (req), `profileType` (default `"Unit"`), `profileName` (opt) | `string` | Every matched profile has `field == expected` (normalized punctuation/whitespace). |
| `ability-text-contains` | `ability` (req; name or `"*"`), `caseSensitive` (default `false`) | `string` | Named ability must exist and contain `expected`; `"*"` scans all abilities/rules (fails if 0 abilities). |
| `ability-text-not-contains` | `ability` (req; name or `"*"`), `caseSensitive` (default `false`) | `string` | Named ability **must exist** and NOT contain `expected`; `"*"` asserts target has abilities and none contain `expected`. |
| `points-equals` | `band` (opt int/str), `copyTier` (opt int `copiesBefore`), `wargear` (opt str), `field` (opt str for detachments) | `number` | Unit base/band/surcharge/wargear pts, enhancement pts, or detachment DP equals `expected`. |
| `leader-list-equals` | `role` (opt `"Leader"`/`"Support"`) | `string[]` | Exact normalized set equality against `associations` (and optional role label match). |
| `enhancement-eligible-count` | — | `int >= 0` | For `0`: asserts zero `ELIGIBLE_ENH` IDs AND no `Enhancements` link/group. For `> 0`: asserts count of corpus-resolved `ELIGIBLE_ENH` IDs equals `expected`. |

## Detachment Registry Schema (`registries/detachments.json`)

```json
{
  "schemaVersion": 1,
  "factions": [
    {
      "faction": "dark-angels",
      "catalogue": "Imperium - Dark Angels.json",
      "source": "gw-article",
      "sourceDetail": "GW Jun 8, 2026 Space Marine Faction Packs article",
      "date": "2026-06-08",
      "detachments": ["Company of Hunters", "..."]
    }
  ]
}
```

`source` must be `"gw-article"` or `"data-seeded"`.

## Baseline Schema (`baseline.json`)

```json
{
  "schemaVersion": 1,
  "entries": [
    {
      "key": "detachment-registry::Imperium - Dark Angels.json::Company of Hunters",
      "check": "detachment-registry",
      "catalogue": "Imperium - Dark Angels.json",
      "target": "Company of Hunters",
      "reason": "Known sync gap (Dec 14, 2026 sweep): Dark Angels Faction Pack detachment absent from Wahapedia sync."
    }
  ]
}
```

Findings are diffed by exact `key` into `new_findings`, `known_findings` (annotated with `baseline_reason`), and `resolved_findings` (present in baseline but no longer observed). All output arrays are stably sorted with no timestamps inside finding records for clean git/artifact diffs.
