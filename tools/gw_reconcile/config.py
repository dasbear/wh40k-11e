"""Configuration, constants, and catalogue-to-GW-slug mapping."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GW_BASE_URL = "https://40k-rules.warhammer-community.com/en"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_RETRIES = 1
DEFAULT_MAX_WORKERS = 6

# BSData GameSystem IDs (from Warhammer 40,000.json)
PTS_COST_TYPE_ID = "51b2-306e-1021-d207"
DP_COST_TYPE_ID = "82ae-1066-5107-6ae0"
THREE_DP_CATEGORY_NAME = "3DP Detachment"
THREE_DP_CATEGORY_ID = "7d80-2de5-816e-9d2b"
ABILITIES_PROFILE_TYPE_ID = "9cc3-6d83-4dd3-9b64"
ABILITIES_DESCRIPTION_CHAR_ID = "9b8f-694b-e5e-b573"

# Root JSON files that are not faction catalogues
NON_CATALOGUE_JSON_FILES: frozenset[str] = frozenset(
    {
        "Warhammer 40,000.json",
        "index.json",
    }
)

DEFAULT_OVERLAY_PATH = Path(__file__).resolve().parent / "overlay.json"
DEFAULT_SOURCE_VERDICTS_PATH = Path(__file__).resolve().parent / "source_verdicts.json"

TOTAL_FAILURE_BANNER = "GW-RECONCILE-TOTAL-FAILURE"


@dataclass(frozen=True)
class CatalogueMapping:
    """Explicit mapping from a repository catalogue JSON file to GW page(s)."""

    slug: str
    # Optional allowlist of uppercase GW <h3> unit section names (None = all unit sections).
    unit_sections: frozenset[str] | None = None
    # Additional GW slugs whose units also belong to this catalogue (e.g. Aeldari Library).
    extra_unit_slugs: tuple[str, ...] = ()
    # Additional GW slugs whose detachment enhancements live in this catalogue
    # (e.g. SM chapter enhancements hosted inside Imperium - Space Marines.json).
    extra_enhancement_slugs: tuple[str, ...] = ()
    # Optional GW unit name prefix stripped when matching catalogue names
    # (e.g. chaos-titan-legions lists "CHAOS WARLORD TITAN" while catalogue uses "Warlord Titan").
    strip_gw_unit_prefix: str | None = None

    def all_slugs(self) -> tuple[str, ...]:
        seen: list[str] = [self.slug]
        for s in (*self.extra_unit_slugs, *self.extra_enhancement_slugs):
            if s not in seen:
                seen.append(s)
        return tuple(seen)


# Explicit slug map covering every catalogue JSON file in the repository root.
# Entries mapped to None have no GW faction points page and are reported as uncovered.
CATALOGUE_SLUG_MAP: dict[str, CatalogueMapping | None] = {
    # --- Aeldari / Drukhari ---
    "Aeldari - Craftworlds.json": CatalogueMapping(slug="aeldari"),
    "Aeldari - Drukhari.json": CatalogueMapping(slug="drukhari"),
    "Aeldari - Aeldari Library.json": CatalogueMapping(
        slug="aeldari",
        extra_unit_slugs=("drukhari",),
    ),
    # --- Chaos ---
    "Chaos - Chaos Daemons.json": CatalogueMapping(slug="chaos-daemons"),
    "Chaos - Chaos Daemons Library.json": CatalogueMapping(slug="chaos-daemons"),
    "Chaos - Chaos Knights.json": CatalogueMapping(slug="chaos-knights"),
    "Chaos - Chaos Knights Library.json": CatalogueMapping(slug="chaos-knights"),
    "Chaos - Chaos Space Marines.json": CatalogueMapping(slug="chaos-space-marines"),
    "Chaos - Death Guard.json": CatalogueMapping(slug="death-guard"),
    "Chaos - Emperor's Children.json": CatalogueMapping(slug="emperors-children"),
    "Chaos - Thousand Sons.json": CatalogueMapping(slug="thousand-sons"),
    "Chaos - Titanicus Traitoris.json": CatalogueMapping(
        slug="chaos-titan-legions",
        strip_gw_unit_prefix="chaos ",
    ),
    "Chaos - World Eaters.json": CatalogueMapping(slug="world-eaters"),
    # --- Genestealer Cults ---
    "Genestealer Cults.json": CatalogueMapping(slug="genestealer-cults"),
    # --- Imperium ---
    "Imperium - Adepta Sororitas.json": CatalogueMapping(slug="adepta-sororitas"),
    "Imperium - Adeptus Custodes.json": CatalogueMapping(slug="adeptus-custodes"),
    "Imperium - Adeptus Mechanicus.json": CatalogueMapping(slug="adeptus-mechanicus"),
    "Imperium - Adeptus Titanicus.json": CatalogueMapping(slug="titan-legions"),
    # Note: imperial-agents has two unit sections: "UNITS" (Agents army) and
    # "EVERY MODEL HAS THE IMPERIUM KEYWORD" (Assigned Agents ally surcharge).
    # Reconcile the Agents catalogue strictly against its primary "UNITS" section.
    "Imperium - Agents of the Imperium.json": CatalogueMapping(
        slug="imperial-agents",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Astra Militarum.json": CatalogueMapping(slug="astra-militarum"),
    "Imperium - Astra Militarum - Library.json": CatalogueMapping(slug="astra-militarum"),
    "Imperium - Black Templars.json": CatalogueMapping(
        slug="black-templars",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Blood Angels.json": CatalogueMapping(
        slug="blood-angels",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Dark Angels.json": CatalogueMapping(
        slug="dark-angels",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Deathwatch.json": CatalogueMapping(
        slug="deathwatch",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Grey Knights.json": CatalogueMapping(slug="grey-knights"),
    "Imperium - Imperial Fists.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"IMPERIAL FISTS"}),
    ),
    "Imperium - Imperial Knights.json": CatalogueMapping(slug="imperial-knights"),
    "Imperium - Imperial Knights - Library.json": CatalogueMapping(slug="imperial-knights"),
    "Imperium - Iron Hands.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"IRON HANDS"}),
    ),
    "Imperium - Raven Guard.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"RAVEN GUARD"}),
    ),
    "Imperium - Salamanders.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"SALAMANDERS"}),
    ),
    "Imperium - Space Marines.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"UNITS"}),
        extra_enhancement_slugs=(
            "black-templars",
            "blood-angels",
            "dark-angels",
            "deathwatch",
            "space-wolves",
        ),
    ),
    "Imperium - Space Wolves.json": CatalogueMapping(
        slug="space-wolves",
        unit_sections=frozenset({"UNITS"}),
    ),
    "Imperium - Ultramarines.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"ULTRAMARINES"}),
    ),
    "Imperium - White Scars.json": CatalogueMapping(
        slug="space-marines",
        unit_sections=frozenset({"WHITE SCARS"}),
    ),
    # --- Xenos ---
    "Leagues of Votann.json": CatalogueMapping(slug="leagues-of-votann"),
    "Necrons.json": CatalogueMapping(slug="necrons"),
    "Orks.json": CatalogueMapping(slug="orks"),
    "T'au Empire.json": CatalogueMapping(slug="tau-empire"),
    "Tyranids.json": CatalogueMapping(slug="tyranids"),
    # --- Shared Libraries ---
    "Library - Titans.json": CatalogueMapping(slug="titan-legions"),
    "Library - Tyranids.json": CatalogueMapping(slug="tyranids"),
    # --- Uncovered Catalogues (no GW points page) ---
    "Library - Astartes Heresy Legends.json": None,
    "Orks (wahapedia-pilot).json": None,
    "Unaligned Forces.json": None,
}
