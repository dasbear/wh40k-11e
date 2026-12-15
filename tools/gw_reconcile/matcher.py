"""Name normalization and BSData catalogue entry matching (based on Dec 10 matcher)."""

from __future__ import annotations

import re
from typing import Any

from .config import PTS_COST_TYPE_ID

_QUOTE_TRANS = str.maketrans(
    {
        "\u2019": "'",
        "\u2018": "'",
        "\u02bc": "'",
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
    }
)

_ENH_TAG_SUFFIX_RE = re.compile(r"\s*\((?:upgrade|aura|psychic)\)\s*$", re.IGNORECASE)
_DET_ENH_SUFFIX_RE = re.compile(r"\s+enhancements$", re.IGNORECASE)
_SIZE_CHILD_RE = re.compile(r"^(\d+)\s+models?$", re.IGNORECASE)


def normalize_name(name: str) -> str:
    """Normalize names for matching (case, quotes/apostrophes, dashes, whitespace)."""
    return re.sub(r"\s+", " ", name.translate(_QUOTE_TRANS).lower()).strip()


def unit_name_variants(name: str, strip_prefix: str | None = None) -> set[str]:
    """Generate Dec-10-compatible singular/plural lookup variants for a unit name."""
    n = normalize_name(name)
    bases = {n}
    if strip_prefix:
        pref = normalize_name(strip_prefix)
        if n.startswith(pref + " "):
            bases.add(n[len(pref) + 1 :].strip())
        elif n.startswith(pref):
            bases.add(n[len(pref) :].strip())

    variants: set[str] = set()
    for base in bases:
        variants.add(base)
        if base.endswith("s"):
            variants.add(base[:-1])
        else:
            variants.add(base + "s")
        if base.endswith("es"):
            variants.add(base[:-2])
    return variants


def normalize_detachment_name(name: str) -> str:
    """Normalize a detachment or enhancement-subgroup name (strips trailing ' Enhancements')."""
    n = normalize_name(name)
    return _DET_ENH_SUFFIX_RE.sub("", n).strip()


def normalize_enhancement_name(name: str) -> str:
    """Normalize enhancement name stripping trailing '(Upgrade)' / '(Aura)' / '(Psychic)' tags."""
    n = normalize_name(name)
    while True:
        n2 = _ENH_TAG_SUFFIX_RE.sub("", n).strip()
        if n2 == n:
            return n
        n = n2


def relaxed_enhancement_key(name: str) -> str:
    """Relaxed enhancement key normalizing leading 'the ', hyphens/spaces, and trailing 's'."""
    n = normalize_enhancement_name(name)
    if n.startswith("the "):
        n = n[4:].strip()
    n = re.sub(r"[-']+", " ", n)
    n = re.sub(r"\s+", " ", n).strip()
    return n


def pts_cost(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Return the 'pts' cost dict on a BSData entry, or None if absent."""
    for cost in entry.get("costs", []):
        if isinstance(cost, dict) and (
            cost.get("typeId") == PTS_COST_TYPE_ID or cost.get("name") == "pts"
        ):
            return cost
    return None


def find_cost_by_name(entry: dict[str, Any], field_name: str) -> dict[str, Any] | None:
    """Find a cost dict on a BSData entry matching `field_name` (case-insensitive)."""
    target = normalize_name(field_name)
    for cost in entry.get("costs", []):
        if isinstance(cost, dict) and normalize_name(str(cost.get("name", ""))) == target:
            return cost
    return None


def size_children(unit_entry: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Find model-count size option child entries (e.g. '10 models') with a pts cost.

    Matches the Dec 10 patch_points.py traversal (does not descend into nested unit/model entries).
    """
    out: dict[int, dict[str, Any]] = {}

    def _walk(node: Any, is_root: bool = False) -> None:
        if isinstance(node, dict):
            if not is_root and node.get("type") in ("unit", "model") and pts_cost(node):
                return
            nm = node.get("name") or ""
            m = _SIZE_CHILD_RE.match(str(nm))
            if m and pts_cost(node):
                out[int(m.group(1))] = node
            for v in node.values():
                _walk(v, is_root=False)
        elif isinstance(node, list):
            for v in node:
                _walk(v, is_root=False)

    _walk(unit_entry, is_root=True)
    return out


def tier_modifiers(unit_entry: dict[str, Any]) -> list[tuple[int | None, dict[str, Any]]]:
    """Return sorted list of (copy_threshold, modifier_dict) for copy-count pts increments."""
    mods: list[tuple[int | None, dict[str, Any]]] = []
    for mod in unit_entry.get("modifiers", []):
        if not isinstance(mod, dict):
            continue
        if mod.get("field") == PTS_COST_TYPE_ID and mod.get("type") == "increment":
            threshold: int | None = None
            for cg in mod.get("conditionGroups", []):
                if not isinstance(cg, dict):
                    continue
                for lcg in cg.get("localConditionGroups", []):
                    if isinstance(lcg, dict) and lcg.get("type") == "atLeast":
                        val = lcg.get("value")
                        if isinstance(val, int):
                            threshold = val
            mods.append((threshold, mod))
    return sorted(mods, key=lambda x: (x[0] is None, x[0] if x[0] is not None else 0))


def collect_catalogue_units(catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all top-level unit/model sharedSelectionEntries with a pts cost."""
    out: list[dict[str, Any]] = []
    for se in catalogue.get("sharedSelectionEntries", []):
        if isinstance(se, dict) and se.get("type") in ("unit", "model") and pts_cost(se):
            out.append(se)
    return out


def collect_catalogue_enhancements(catalogue: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return list of (detachment_group_name, enhancement_entry) from the Enhancements group."""
    out: list[tuple[str, dict[str, Any]]] = []
    for seg in catalogue.get("sharedSelectionEntryGroups", []):
        if not isinstance(seg, dict):
            continue
        if normalize_name(str(seg.get("name", ""))) != "enhancements":
            continue
        # Standard structure: Enhancements -> <Detachment> Enhancements -> entries
        for sub in seg.get("selectionEntryGroups", []):
            if not isinstance(sub, dict):
                continue
            det_group_name = str(sub.get("name", ""))
            for entry in sub.get("selectionEntries", []):
                if isinstance(entry, dict) and pts_cost(entry):
                    out.append((det_group_name, entry))
        # Flat fallback: Enhancements -> entries directly
        for entry in seg.get("selectionEntries", []):
            if isinstance(entry, dict) and pts_cost(entry):
                out.append(("", entry))
    return out


def collect_catalogue_detachments(catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all detachment selectionEntries from the Detachment sharedSelectionEntryGroup."""
    out: list[dict[str, Any]] = []
    for seg in catalogue.get("sharedSelectionEntryGroups", []):
        if not isinstance(seg, dict):
            continue
        if normalize_name(str(seg.get("name", ""))) != "detachment":
            continue
        for entry in seg.get("selectionEntries", []):
            if isinstance(entry, dict):
                out.append(entry)
    return out


def match_unit(
    gw_name: str,
    cat_units: list[dict[str, Any]],
    *,
    strip_prefix: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Match a GW unit name against catalogue unit entries.

    Returns (matched_entry_or_none, status) where status is one of:
    'matched', 'unmatched', 'ambiguous'. Never guesses when multiple entries match.
    """
    exact_key = normalize_name(gw_name)
    exact_matches = [u for u in cat_units if normalize_name(str(u.get("name", ""))) == exact_key]
    if len(exact_matches) == 1:
        return exact_matches[0], "matched"
    if len(exact_matches) > 1:
        return None, "ambiguous"

    variants = unit_name_variants(gw_name, strip_prefix=strip_prefix)
    var_matches = [u for u in cat_units if normalize_name(str(u.get("name", ""))) in variants]
    if len(var_matches) == 1:
        return var_matches[0], "matched"
    if len(var_matches) > 1:
        return None, "ambiguous"

    return None, "unmatched"


def match_enhancement(
    gw_detachment: str,
    gw_name: str,
    cat_enhancements: list[tuple[str, dict[str, Any]]],
) -> tuple[dict[str, Any] | None, str]:
    """Match a GW (detachment, enhancement) pair against catalogue enhancements.

    Uses detachment-scoped matching first to cleanly disambiguate identical enhancement
    names in different detachments (e.g. 'Grand Strategist', 'Mistweave').
    Returns (matched_entry_or_none, status) in {'matched', 'unmatched', 'ambiguous'}.
    """
    nd = normalize_detachment_name(gw_detachment)
    exact_name = normalize_name(gw_name)
    clean_name = normalize_enhancement_name(gw_name)
    relaxed_name = relaxed_enhancement_key(gw_name)

    det_scoped = [e for dn, e in cat_enhancements if dn and normalize_detachment_name(dn) == nd]
    if not det_scoped and nd:
        # Also allow singular/plural detachment name match (e.g. Brood Brothers vs Brood Brother)
        det_vars = unit_name_variants(nd)
        det_scoped = [
            e
            for dn, e in cat_enhancements
            if dn and normalize_detachment_name(dn) in det_vars
        ]

    # Pass 1: Scoped to matching detachment
    if det_scoped:
        for pred in (
            lambda e: normalize_name(str(e.get("name", ""))) == exact_name,
            lambda e: normalize_enhancement_name(str(e.get("name", ""))) == clean_name,
            lambda e: relaxed_enhancement_key(str(e.get("name", ""))) == relaxed_name,
            lambda e: normalize_enhancement_name(str(e.get("name", "")))
            in unit_name_variants(clean_name),
        ):
            hits = [e for e in det_scoped if pred(e)]
            if len(hits) == 1:
                return hits[0], "matched"
            if len(hits) > 1:
                return None, "ambiguous"

    # Pass 2: Global fallback (only if unique across the whole catalogue)
    all_entries = [e for _, e in cat_enhancements]
    for pred in (
        lambda e: normalize_name(str(e.get("name", ""))) == exact_name,
        lambda e: normalize_enhancement_name(str(e.get("name", ""))) == clean_name,
    ):
        hits = [e for e in all_entries if pred(e)]
        if len(hits) == 1:
            return hits[0], "matched"
        if len(hits) > 1:
            return None, "ambiguous"

    return None, "unmatched"
