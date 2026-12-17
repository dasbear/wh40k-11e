"""Configuration, paths, and constants for tools/errata_check."""

from __future__ import annotations

from pathlib import Path

from tools.gw_reconcile.config import (
    DEFAULT_OVERLAY_PATH,
    DEFAULT_SOURCE_VERDICTS_PATH,
    NON_CATALOGUE_JSON_FILES,
)
from tools.wahapedia_sync.config import DETACHMENT_UNIT_GATES

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_ASSERTIONS_DIR = PACKAGE_DIR / "assertions"
DEFAULT_DETACHMENTS_REGISTRY = PACKAGE_DIR / "registries" / "detachments.json"
DEFAULT_BASELINE_PATH = PACKAGE_DIR / "baseline.json"

# Non-managed / legacy / auxiliary JSON files excluded from standard repo scans.
# (In synthetic fixture directories, only files matching these exact names are skipped.)
IGNORED_CATALOGUE_FILES: frozenset[str] = NON_CATALOGUE_JSON_FILES | frozenset(
    {
        "Library - Astartes Heresy Legends.json",
        "Orks (wahapedia-pilot).json",
        "Unaligned Forces.json",
    }
)

# Canonical home catalogue for embedded ally faction keywords (mirrors DETACHMENT_UNIT_GATES).
# Used by Check 5 (cross-catalogue agreement) to compare embedded ally units against their
# authoritative home faction catalogue without false-positiving on distinct faction homonyms
# (such as CSM vs Death Guard Chaos Rhino or Space Marines vs Black Templars Gladiator Lancer).
ALLY_KEYWORD_HOME_CATALOGUE: dict[str, str] = {
    "plague legions": "Chaos - Chaos Daemons.json",
    "legions of excess": "Chaos - Chaos Daemons.json",
    "scintillating legions": "Chaos - Chaos Daemons.json",
    "blood legions": "Chaos - Chaos Daemons.json",
    "heretic astartes": "Chaos - Chaos Space Marines.json",
    "astra militarum": "Imperium - Astra Militarum.json",
    "tyranids": "Tyranids.json",
    "adeptus mechanicus": "Imperium - Adeptus Mechanicus.json",
}

# Check class identifiers (stable keys used in JSON/MD reports and baseline.json).
CHECK_INPUT_INTEGRITY = "input-integrity"
CHECK_POINTS_COVERAGE = "points-coverage"
CHECK_ENHANCEMENT_ELIGIBILITY = "enhancement-eligibility"
CHECK_LEADER_CONSISTENCY = "leader-list-consistency"
CHECK_PHANTOM_ID_CENSUS = "phantom-id-census"
CHECK_CROSS_CATALOGUE = "cross-catalogue-agreement"
CHECK_DETACHMENT_REGISTRY = "detachment-registry"
CHECK_ERRATA_ASSERTIONS = "errata-assertions"
CHECK_OVERLAY_OBSOLESCENCE = "overlay-obsolescence"
CHECK_GW_RULES_CHANGES = "gw-rules-changes"
CHECK_GW_RULES_SOURCE = "gw-rules-source"

ALL_CHECK_CLASSES: tuple[str, ...] = (
    CHECK_POINTS_COVERAGE,
    CHECK_ENHANCEMENT_ELIGIBILITY,
    CHECK_LEADER_CONSISTENCY,
    CHECK_PHANTOM_ID_CENSUS,
    CHECK_CROSS_CATALOGUE,
    CHECK_DETACHMENT_REGISTRY,
    CHECK_ERRATA_ASSERTIONS,
    CHECK_OVERLAY_OBSOLESCENCE,
    CHECK_GW_RULES_CHANGES,
)

__all__ = [
    "ALLY_KEYWORD_HOME_CATALOGUE",
    "ALL_CHECK_CLASSES",
    "CHECK_CROSS_CATALOGUE",
    "CHECK_DETACHMENT_REGISTRY",
    "CHECK_ENHANCEMENT_ELIGIBILITY",
    "CHECK_ERRATA_ASSERTIONS",
    "CHECK_GW_RULES_CHANGES",
    "CHECK_GW_RULES_SOURCE",
    "CHECK_INPUT_INTEGRITY",
    "CHECK_LEADER_CONSISTENCY",
    "CHECK_OVERLAY_OBSOLESCENCE",
    "CHECK_PHANTOM_ID_CENSUS",
    "CHECK_POINTS_COVERAGE",
    "DEFAULT_ASSERTIONS_DIR",
    "DEFAULT_BASELINE_PATH",
    "DEFAULT_DETACHMENTS_REGISTRY",
    "DEFAULT_OVERLAY_PATH",
    "DEFAULT_SOURCE_VERDICTS_PATH",
    "DETACHMENT_UNIT_GATES",
    "IGNORED_CATALOGUE_FILES",
    "PACKAGE_DIR",
]
