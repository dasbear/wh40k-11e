"""Configuration, faction source inventory, and constants for tools/gw_rules."""

from __future__ import annotations

from pathlib import Path

from tools.gw_reconcile.config import (
    CATALOGUE_SLUG_MAP,
    DEFAULT_MAX_WORKERS,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    GW_BASE_URL,
    USER_AGENT,
)

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_SNAPSHOTS_DIR = PACKAGE_DIR / "snapshots"
DEFAULT_DOCUMENTS_REGISTRY = PACKAGE_DIR / "documents.json"

GW_RULES_BASE_URL = GW_BASE_URL
GW_DOWNLOADS_API_URL = "https://www.warhammer-community.com/api/search/downloads/"
GW_ASSETS_BASE_URL = "https://assets.warhammer-community.com"

# Live GW 11e Faction Pack and Universal Rules Updates PDFs are Adobe InDesign
# PDF 1.5+ files using /ObjStm compressed object streams, /Type0 Identity-H CID
# fonts, and custom subsetted glyph encodings (\037\036... for display headings).
# Clean section-level text extraction is not possible with Python stdlib alone,
# so PDFs are tracked as detect-only (URL, publication/update date, SHA-256 hash)
# in v1.
PDF_TEXT_EXTRACTION_MODE = "detect-only"
PDF_TEXT_EXTRACTION_NOTE = (
    "GW 11e PDFs use PDF 1.5+ /ObjStm compressed object streams, /Type0 Identity-H "
    "CID fonts, and custom subsetted glyph encodings for headings that do not yield "
    "clean text with Python stdlib alone; PDFs are detect-only in v1."
)

# Max characters kept in candidate finding before/after excerpts.
MAX_EXCERPT_CHARS = 400

# Polite pause between sequential download/HEAD bursts (seconds).
DEFAULT_POLITE_DELAY_SECONDS = 0.0

# Explicit primary playable catalogue for each of the 30 GW faction slugs.
SLUG_TO_PRIMARY_CATALOGUE: dict[str, str] = {
    "adepta-sororitas": "Imperium - Adepta Sororitas.json",
    "adeptus-custodes": "Imperium - Adeptus Custodes.json",
    "adeptus-mechanicus": "Imperium - Adeptus Mechanicus.json",
    "aeldari": "Aeldari - Craftworlds.json",
    "astra-militarum": "Imperium - Astra Militarum.json",
    "black-templars": "Imperium - Black Templars.json",
    "blood-angels": "Imperium - Blood Angels.json",
    "chaos-daemons": "Chaos - Chaos Daemons.json",
    "chaos-knights": "Chaos - Chaos Knights.json",
    "chaos-space-marines": "Chaos - Chaos Space Marines.json",
    "chaos-titan-legions": "Chaos - Titanicus Traitoris.json",
    "dark-angels": "Imperium - Dark Angels.json",
    "death-guard": "Chaos - Death Guard.json",
    "deathwatch": "Imperium - Deathwatch.json",
    "drukhari": "Aeldari - Drukhari.json",
    "emperors-children": "Chaos - Emperor's Children.json",
    "genestealer-cults": "Genestealer Cults.json",
    "grey-knights": "Imperium - Grey Knights.json",
    "imperial-agents": "Imperium - Agents of the Imperium.json",
    "imperial-knights": "Imperium - Imperial Knights.json",
    "leagues-of-votann": "Leagues of Votann.json",
    "necrons": "Necrons.json",
    "orks": "Orks.json",
    "space-marines": "Imperium - Space Marines.json",
    "space-wolves": "Imperium - Space Wolves.json",
    "tau-empire": "T'au Empire.json",
    "thousand-sons": "Chaos - Thousand Sons.json",
    "titan-legions": "Imperium - Adeptus Titanicus.json",
    "tyranids": "Tyranids.json",
    "world-eaters": "Chaos - World Eaters.json",
}


def all_faction_slugs() -> tuple[str, ...]:
    """Return sorted unique GW faction slugs covered by CATALOGUE_SLUG_MAP."""
    slugs: set[str] = set(SLUG_TO_PRIMARY_CATALOGUE.keys())
    for mapping in CATALOGUE_SLUG_MAP.values():
        if mapping is not None:
            slugs.update(mapping.all_slugs())
    return tuple(sorted(slugs))


FACTION_SLUGS: tuple[str, ...] = all_faction_slugs()


def catalogues_for_slug(slug: str) -> list[str]:
    """Return all repository catalogues associated with a GW faction slug (primary first)."""
    out: list[str] = []
    primary = SLUG_TO_PRIMARY_CATALOGUE.get(slug)
    if primary:
        out.append(primary)
    for cat_fn, mapping in sorted(CATALOGUE_SLUG_MAP.items()):
        if mapping is None:
            continue
        if slug in mapping.all_slugs() and cat_fn not in out:
            out.append(cat_fn)
    return out


# Categories in GW's downloads_v2 index that are NOT core/faction rules updates.
EXCLUDED_DOWNLOAD_CATEGORIES: frozenset[str] = frozenset(
    {
        "terrain-area-footprints",
        "miscellaneous",
        "event-companions",
        "legends",
    }
)

# Categories explicitly tracked as 40K rules/errata/balance documents.
INCLUDED_DOWNLOAD_CATEGORIES: frozenset[str] = frozenset(
    {
        "faction-packs",
        "core-rules-and-key-downloads",
    }
)

# Substrings that opt in any future GW rules/errata/balance category automatically.
INCLUDED_CATEGORY_KEYWORDS: tuple[str, ...] = (
    "errata",
    "faq",
    "balance",
    "dataslate",
    "manual",
    "update",
    "detachment",
    "codex",
    "index",
    "faction",
    "rules",
)

# Normalize GW downloads API topic slugs / titles into canonical faction slugs.
DOWNLOAD_TOPIC_TO_FACTION: dict[str, str] = {
    "adepta-sororitas": "adepta-sororitas",
    "adeptus-custodes": "adeptus-custodes",
    "adeptus-mechanicus": "adeptus-mechanicus",
    "adeptus-titanicus": "titan-legions",
    "aeldari": "aeldari",
    "astra-militarum": "astra-militarum",
    "black-templars": "black-templars",
    "blood-angels": "blood-angels",
    "chaos-daemons": "chaos-daemons",
    "chaos-knights": "chaos-knights",
    "chaos-space-marines": "chaos-space-marines",
    "chaos-titan-legions": "chaos-titan-legions",
    "dark-angels": "dark-angels",
    "death-guard": "death-guard",
    "deathwatch": "deathwatch",
    "drukhari": "drukhari",
    "emperor-s-children": "emperors-children",
    "emperors-children": "emperors-children",
    "genestealer-cults": "genestealer-cults",
    "grey-knights": "grey-knights",
    "imperial-agents": "imperial-agents",
    "imperial-knights": "imperial-knights",
    "leagues-of-votann": "leagues-of-votann",
    "necrons": "necrons",
    "orks": "orks",
    "space-marines": "space-marines",
    "space-wolves": "space-wolves",
    "t-au-empire": "tau-empire",
    "tau-empire": "tau-empire",
    "thousand-sons": "thousand-sons",
    "titan-legions": "titan-legions",
    "tyranids": "tyranids",
    "world-eaters": "world-eaters",
}


def is_rules_download_category(categories: list[str]) -> bool:
    """Return True if a GW download hit belongs to tracked 40K rules/errata/balance categories."""
    if not categories:
        return False
    norm = [c.strip().lower() for c in categories if isinstance(c, str) and c.strip()]
    if not norm:
        return False
    if any(c in INCLUDED_DOWNLOAD_CATEGORIES for c in norm):
        return True
    if all(c in EXCLUDED_DOWNLOAD_CATEGORIES for c in norm):
        return False
    return any(any(kw in c for kw in INCLUDED_CATEGORY_KEYWORDS) for c in norm)


__all__ = [
    "CATALOGUE_SLUG_MAP",
    "DEFAULT_DOCUMENTS_REGISTRY",
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_POLITE_DELAY_SECONDS",
    "DEFAULT_RETRIES",
    "DEFAULT_SNAPSHOTS_DIR",
    "DEFAULT_TIMEOUT_SECONDS",
    "DOWNLOAD_TOPIC_TO_FACTION",
    "EXCLUDED_DOWNLOAD_CATEGORIES",
    "FACTION_SLUGS",
    "GW_ASSETS_BASE_URL",
    "GW_DOWNLOADS_API_URL",
    "GW_RULES_BASE_URL",
    "INCLUDED_DOWNLOAD_CATEGORIES",
    "MAX_EXCERPT_CHARS",
    "PACKAGE_DIR",
    "PDF_TEXT_EXTRACTION_MODE",
    "PDF_TEXT_EXTRACTION_NOTE",
    "SLUG_TO_PRIMARY_CATALOGUE",
    "USER_AGENT",
    "all_faction_slugs",
    "catalogues_for_slug",
    "is_rules_download_category",
]
