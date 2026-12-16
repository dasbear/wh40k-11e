"""Schema validation and evaluation for per-faction errata assertions (Check 7)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools.gw_reconcile.matcher import (
    collect_catalogue_detachments,
    find_cost_by_name,
    normalize_detachment_name,
    normalize_name,
    pts_cost,
    tier_modifiers,
)

from .config import CHECK_ERRATA_ASSERTIONS, CHECK_INPUT_INTEGRITY
from .loader import (
    LoadedCatalogue,
    LoadedCorpus,
    collect_all_enhancements,
    collect_entry_texts,
    collect_size_options,
    extract_eligible_enh_ids,
    extract_leader_associations,
    has_enhancements_link_or_group,
    iter_units,
    normalize_text,
)
from .models import CheckerConfigError, Finding

CHECK_CATEGORY_PRESENT = "category-present"
CHECK_CATEGORY_ABSENT = "category-absent"
CHECK_PROFILE_FIELD_EQUALS = "profile-field-equals"
CHECK_ABILITY_TEXT_CONTAINS = "ability-text-contains"
CHECK_ABILITY_TEXT_NOT_CONTAINS = "ability-text-not-contains"
CHECK_POINTS_EQUALS = "points-equals"
CHECK_LEADER_LIST_EQUALS = "leader-list-equals"
CHECK_ENHANCEMENT_ELIGIBLE_COUNT = "enhancement-eligible-count"

VALID_ASSERTION_TYPES: frozenset[str] = frozenset(
    {
        CHECK_CATEGORY_PRESENT,
        CHECK_CATEGORY_ABSENT,
        CHECK_PROFILE_FIELD_EQUALS,
        CHECK_ABILITY_TEXT_CONTAINS,
        CHECK_ABILITY_TEXT_NOT_CONTAINS,
        CHECK_POINTS_EQUALS,
        CHECK_LEADER_LIST_EQUALS,
        CHECK_ENHANCEMENT_ELIGIBLE_COUNT,
    }
)

VALID_TARGET_TYPES: frozenset[str] = frozenset({"unit", "detachment", "enhancement"})

_REQUIRED_COMMON_KEYS = ("id", "catalogue", "target", "check", "expected", "source", "date")
_ALLOWED_KEYS = frozenset(
    (
        *_REQUIRED_COMMON_KEYS,
        "targetType",
        "detachment",
        "profileType",
        "profileName",
        "field",
        "ability",
        "caseSensitive",
        "band",
        "copyTier",
        "wargear",
        "role",
        "note",
    )
)

_STRATAGEM_PREFIX_RE = re.compile(r"^stratagem:\s*", re.IGNORECASE)
_TRAILING_CP_RE = re.compile(r"\s*[-–—]?\s*\d+\s*cp\s*$", re.IGNORECASE)
_TRAILING_PARENS_RE = re.compile(r"\s*\([^)]*\)\s*$")


@dataclass(frozen=True)
class ErrataAssertion:
    id: str
    faction: str
    catalogue: str
    target: str
    target_type: str  # "unit" | "detachment" | "enhancement"
    check: str
    expected: Any
    source: str
    date: str
    detachment: str | None = None
    profile_type: str | None = None
    profile_name: str | None = None
    field: str | None = None
    ability: str | None = None
    case_sensitive: bool = False
    band: int | str | None = None
    copy_tier: int | None = None
    wargear: str | None = None
    role: str | None = None
    note: str = ""


def _require_non_empty_str(obj: dict[str, Any], key: str, ctx: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise CheckerConfigError(f"{ctx}: field {key!r} must be a non-empty string")
    return val.strip()


def load_assertion_file(path: Path) -> tuple[str, list[ErrataAssertion]]:
    """Load and strictly validate one per-faction assertion JSON file."""
    if not path.exists():
        raise CheckerConfigError(f"Assertion file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CheckerConfigError(f"Malformed assertion JSON in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise CheckerConfigError(f"{path}: top-level JSON must be an object")
    if raw.get("schemaVersion") != 1:
        raise CheckerConfigError(f"{path}: 'schemaVersion' must be 1")
    faction = _require_non_empty_str(raw, "faction", str(path))
    items = raw.get("assertions")
    if not isinstance(items, list) or not items:
        raise CheckerConfigError(f"{path}: 'assertions' must be a non-empty array")

    assertions: list[ErrataAssertion] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(items):
        ctx = f"{path.name}#assertion[{idx}]"
        if not isinstance(item, dict):
            raise CheckerConfigError(f"{ctx}: must be an object")

        missing = [k for k in _REQUIRED_COMMON_KEYS if k not in item]
        if missing:
            raise CheckerConfigError(f"{ctx}: missing required key(s): {', '.join(missing)}")
        unexpected = sorted(set(item.keys()) - _ALLOWED_KEYS)
        if unexpected:
            raise CheckerConfigError(f"{ctx}: unexpected key(s): {', '.join(unexpected)}")

        aid = _require_non_empty_str(item, "id", ctx)
        if aid in seen_ids:
            raise CheckerConfigError(f"{ctx}: duplicate assertion id {aid!r}")
        seen_ids.add(aid)

        catalogue = _require_non_empty_str(item, "catalogue", ctx)
        target = _require_non_empty_str(item, "target", ctx)
        check = _require_non_empty_str(item, "check", ctx)
        if check not in VALID_ASSERTION_TYPES:
            raise CheckerConfigError(
                f"{ctx}: invalid check {check!r}; expected one of {sorted(VALID_ASSERTION_TYPES)}"
            )
        source = _require_non_empty_str(item, "source", ctx)
        date = _require_non_empty_str(item, "date", ctx)

        target_type = item.get("targetType", "unit")
        if not isinstance(target_type, str) or target_type not in VALID_TARGET_TYPES:
            raise CheckerConfigError(f"{ctx}: invalid targetType {target_type!r}")

        expected = item["expected"]
        detachment = item.get("detachment")
        if detachment is not None and (not isinstance(detachment, str) or not detachment.strip()):
            raise CheckerConfigError(f"{ctx}: 'detachment' must be a non-empty string when set")
        profile_type = item.get("profileType")
        if profile_type is not None and (not isinstance(profile_type, str) or not profile_type.strip()):
            raise CheckerConfigError(f"{ctx}: 'profileType' must be a non-empty string when set")
        profile_name = item.get("profileName")
        if profile_name is not None and (not isinstance(profile_name, str) or not profile_name.strip()):
            raise CheckerConfigError(f"{ctx}: 'profileName' must be a non-empty string when set")
        field_name = item.get("field")
        if field_name is not None and (not isinstance(field_name, str) or not field_name.strip()):
            raise CheckerConfigError(f"{ctx}: 'field' must be a non-empty string when set")
        ability = item.get("ability")
        if ability is not None and (not isinstance(ability, str) or not ability.strip()):
            raise CheckerConfigError(f"{ctx}: 'ability' must be a non-empty string when set")
        case_sensitive = item.get("caseSensitive", False)
        if not isinstance(case_sensitive, bool):
            raise CheckerConfigError(f"{ctx}: 'caseSensitive' must be boolean")

        band = item.get("band")
        if band is not None:
            if isinstance(band, bool) or not isinstance(band, (int, str)):
                raise CheckerConfigError(f"{ctx}: 'band' must be an int or string when set")
            if isinstance(band, int) and band < 1:
                raise CheckerConfigError(f"{ctx}: 'band' int must be >= 1")
            if isinstance(band, str) and not band.strip():
                raise CheckerConfigError(f"{ctx}: 'band' string must be non-empty")

        copy_tier = item.get("copyTier")
        if copy_tier is not None:
            if isinstance(copy_tier, bool) or not isinstance(copy_tier, int) or copy_tier < 1:
                raise CheckerConfigError(f"{ctx}: 'copyTier' must be an int >= 1 when set")

        wargear = item.get("wargear")
        if wargear is not None and (not isinstance(wargear, str) or not wargear.strip()):
            raise CheckerConfigError(f"{ctx}: 'wargear' must be a non-empty string when set")

        role = item.get("role")
        if role is not None and role not in ("Leader", "Support"):
            raise CheckerConfigError(f"{ctx}: 'role' must be 'Leader' or 'Support' when set")

        note = item.get("note", "")
        if not isinstance(note, str):
            raise CheckerConfigError(f"{ctx}: 'note' must be a string")

        # Per-check-type validation
        if check in (CHECK_CATEGORY_PRESENT, CHECK_CATEGORY_ABSENT):
            if not isinstance(expected, str) or not expected.strip():
                raise CheckerConfigError(f"{ctx}: {check} requires non-empty string 'expected'")
        elif check == CHECK_PROFILE_FIELD_EQUALS:
            if not field_name:
                raise CheckerConfigError(f"{ctx}: {check} requires non-empty 'field'")
            if not isinstance(expected, str) or not expected.strip():
                raise CheckerConfigError(f"{ctx}: {check} requires non-empty string 'expected'")
        elif check in (CHECK_ABILITY_TEXT_CONTAINS, CHECK_ABILITY_TEXT_NOT_CONTAINS):
            if not ability:
                raise CheckerConfigError(
                    f"{ctx}: {check} requires 'ability' (ability name or '*' for all)"
                )
            if not isinstance(expected, str) or not expected.strip():
                raise CheckerConfigError(f"{ctx}: {check} requires non-empty string 'expected'")
        elif check == CHECK_POINTS_EQUALS:
            if isinstance(expected, bool) or not isinstance(expected, (int, float)) or expected < 0:
                raise CheckerConfigError(
                    f"{ctx}: {check} requires non-negative number 'expected'"
                )
        elif check == CHECK_LEADER_LIST_EQUALS:
            if not isinstance(expected, list) or any(
                not isinstance(x, str) or not x.strip() for x in expected
            ):
                raise CheckerConfigError(
                    f"{ctx}: {check} requires 'expected' to be a list of non-empty strings"
                )
        elif check == CHECK_ENHANCEMENT_ELIGIBLE_COUNT:
            if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
                raise CheckerConfigError(
                    f"{ctx}: {check} requires non-negative integer 'expected'"
                )

        assertions.append(
            ErrataAssertion(
                id=aid,
                faction=faction,
                catalogue=catalogue,
                target=target,
                target_type=target_type,
                check=check,
                expected=expected,
                source=source,
                date=date,
                detachment=detachment.strip() if isinstance(detachment, str) else None,
                profile_type=profile_type.strip() if isinstance(profile_type, str) else None,
                profile_name=profile_name.strip() if isinstance(profile_name, str) else None,
                field=field_name.strip() if isinstance(field_name, str) else None,
                ability=ability.strip() if isinstance(ability, str) else None,
                case_sensitive=case_sensitive,
                band=band,
                copy_tier=copy_tier,
                wargear=wargear.strip() if isinstance(wargear, str) else None,
                role=role,
                note=note,
            )
        )

    return faction, assertions


def load_all_assertions(assertions_dir: Path) -> tuple[dict[str, list[ErrataAssertion]], list[str]]:
    """Load all *.json assertion files in `assertions_dir`. Raises CheckerConfigError on error."""
    if not assertions_dir.exists() or not assertions_dir.is_dir():
        raise CheckerConfigError(f"Assertions directory does not exist: {assertions_dir}")
    files = sorted(p for p in assertions_dir.glob("*.json") if p.is_file())
    if not files:
        raise CheckerConfigError(f"No assertion JSON files found in {assertions_dir}")

    by_faction: dict[str, list[ErrataAssertion]] = {}
    global_ids: dict[str, str] = {}
    loaded_files: list[str] = []

    for p in files:
        faction, items = load_assertion_file(p)
        if faction in by_faction:
            raise CheckerConfigError(f"Duplicate faction {faction!r} across assertion files")
        for a in items:
            if a.id in global_ids:
                raise CheckerConfigError(
                    f"Duplicate assertion id {a.id!r} in {p.name} (already in {global_ids[a.id]})"
                )
            global_ids[a.id] = p.name
        by_faction[faction] = items
        loaded_files.append(p.name)

    return by_faction, loaded_files


# ---------------------------------------------------------------------------
# Target & field lookup helpers
# ---------------------------------------------------------------------------


def _locate_target(
    corpus: LoadedCorpus, cat: LoadedCatalogue, assertion: ErrataAssertion
) -> tuple[dict[str, Any] | None, LoadedCatalogue | None, str | None]:
    """Resolve the assertion's target entry in `cat` (or linked parent for detachments/enhancements)."""
    want = normalize_name(assertion.target)

    if assertion.target_type == "unit":
        hits = [u for u in iter_units(cat.catalogue) if normalize_name(str(u.get("name", ""))) == want]
        if len(hits) == 1:
            return hits[0], cat, None
        if len(hits) > 1:
            return None, None, f"Ambiguous unit {assertion.target!r} ({len(hits)} matches in {cat.filename})"
        return None, None, f"Unit {assertion.target!r} not found in {cat.filename}"

    if assertion.target_type == "detachment":
        search_cats = [cat, *corpus.linked_catalogues(cat)]
        hits_with_cat: list[tuple[dict[str, Any], LoadedCatalogue]] = []
        for sc in search_cats:
            for d in collect_catalogue_detachments(sc.catalogue):
                if normalize_name(str(d.get("name", ""))) == want:
                    hits_with_cat.append((d, sc))
        if len(hits_with_cat) == 1:
            return hits_with_cat[0][0], hits_with_cat[0][1], None
        if len(hits_with_cat) > 1:
            return None, None, f"Ambiguous detachment {assertion.target!r} ({len(hits_with_cat)} matches)"
        return None, None, f"Detachment {assertion.target!r} not found in {cat.filename} (or linked catalogues)"

    if assertion.target_type == "enhancement":
        search_cats = [cat, *corpus.linked_catalogues(cat)]
        want_det = normalize_detachment_name(assertion.detachment) if assertion.detachment else None
        hits_with_cat = []
        for sc in search_cats:
            for det_grp, enh in collect_all_enhancements(sc.catalogue):
                if normalize_name(str(enh.get("name", ""))) != want:
                    continue
                if want_det is not None and normalize_detachment_name(det_grp) != want_det:
                    continue
                hits_with_cat.append((enh, sc))
        if len(hits_with_cat) == 1:
            return hits_with_cat[0][0], hits_with_cat[0][1], None
        if len(hits_with_cat) > 1:
            return (
                None,
                None,
                f"Ambiguous enhancement {assertion.target!r} ({len(hits_with_cat)} matches; set 'detachment')",
            )
        return None, None, f"Enhancement {assertion.target!r} not found in {cat.filename}"

    return None, None, f"Unsupported targetType {assertion.target_type!r}"


def _collect_profiles_recursive(entry: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for p in node.get("profiles", []):
                if isinstance(p, dict):
                    out.append(p)
            for child in node.get("selectionEntries", []):
                _walk(child)
            for grp in node.get("selectionEntryGroups", []):
                _walk(grp)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(entry)
    return out


def _collect_wargear_entries(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect all nested non-size selectionEntries on a unit that may represent priced wargear."""
    out: list[dict[str, Any]] = []

    def _walk(node: Any, is_root: bool = False) -> None:
        if isinstance(node, dict):
            if not is_root and node.get("type") in ("unit", "model") and pts_cost(node):
                return
            if not is_root and "name" in node and "costs" in node:
                out.append(node)
            for child in node.get("selectionEntries", []):
                _walk(child, False)
            for grp in node.get("selectionEntryGroups", []):
                if isinstance(grp, dict) and normalize_name(str(grp.get("name", ""))) == "unit size":
                    continue
                _walk(grp, False)
        elif isinstance(node, list):
            for item in node:
                _walk(item, False)

    _walk(entry, is_root=True)
    return out


def _match_ability_name(candidate_name: str, want_name: str) -> bool:
    cn = normalize_name(candidate_name)
    wn = normalize_name(want_name)
    if cn == wn:
        return True
    cn_no_strat = _STRATAGEM_PREFIX_RE.sub("", cn).strip()
    wn_no_strat = _STRATAGEM_PREFIX_RE.sub("", wn).strip()
    if cn_no_strat == wn_no_strat:
        return True
    cn_no_cp = _TRAILING_CP_RE.sub("", cn_no_strat).strip()
    wn_no_cp = _TRAILING_CP_RE.sub("", wn_no_strat).strip()
    if cn_no_cp == wn_no_cp:
        return True
    cn_no_paren = _TRAILING_PARENS_RE.sub("", cn_no_cp).strip()
    wn_no_paren = _TRAILING_PARENS_RE.sub("", wn_no_cp).strip()
    if cn_no_paren and cn_no_paren == wn_no_paren:
        return True
    return False


def _assertion_finding(
    assertion: ErrataAssertion, message: str, extra: dict[str, Any] | None = None
) -> Finding:
    details: dict[str, Any] = {
        "assertion_id": assertion.id,
        "faction": assertion.faction,
        "assertion_check": assertion.check,
        "source": assertion.source,
        "date": assertion.date,
    }
    if extra:
        details.update(extra)
    return Finding(
        key=f"{CHECK_ERRATA_ASSERTIONS}::{assertion.id}",
        check=CHECK_ERRATA_ASSERTIONS,
        severity="error",
        catalogue=assertion.catalogue,
        target=assertion.target,
        message=message,
        details=details,
    )


def evaluate_assertion(
    corpus: LoadedCorpus,
    assertion: ErrataAssertion,
    defined_enh_ids: set[str],
) -> Finding | None:
    """Evaluate a single ErrataAssertion. Returns Finding on failure, None on pass."""
    cat = corpus.catalogues.get(assertion.catalogue)
    if cat is None:
        return _assertion_finding(
            assertion,
            f"Target catalogue {assertion.catalogue!r} not found in corpus",
        )

    target, owner_cat, err = _locate_target(corpus, cat, assertion)
    if err is not None or target is None or owner_cat is None:
        return _assertion_finding(assertion, err or f"Target {assertion.target!r} not found")

    ck = assertion.check

    if ck in (CHECK_CATEGORY_PRESENT, CHECK_CATEGORY_ABSENT):
        want = normalize_name(str(assertion.expected))
        cats = [
            str(cl.get("name", ""))
            for cl in target.get("categoryLinks", [])
            if isinstance(cl, dict) and isinstance(cl.get("name"), str)
        ]
        norm_cats = {normalize_name(c) for c in cats}
        present = want in norm_cats
        if ck == CHECK_CATEGORY_PRESENT and not present:
            return _assertion_finding(
                assertion,
                f"Expected category {assertion.expected!r} on {assertion.target!r}, found {sorted(cats)}",
                {"expected": assertion.expected, "actual_categories": sorted(cats)},
            )
        if ck == CHECK_CATEGORY_ABSENT and present:
            return _assertion_finding(
                assertion,
                f"Category {assertion.expected!r} must be absent on {assertion.target!r}, but is present",
                {"forbidden": assertion.expected, "actual_categories": sorted(cats)},
            )
        return None

    if ck == CHECK_PROFILE_FIELD_EQUALS:
        want_type = normalize_name(assertion.profile_type or "Unit")
        want_field = normalize_name(str(assertion.field))
        want_val = normalize_text(str(assertion.expected))
        all_profs = _collect_profiles_recursive(target)

        matched_profs = [
            p for p in all_profs if normalize_name(str(p.get("typeName", ""))) == want_type
        ]
        if assertion.profile_name:
            want_pname = normalize_name(assertion.profile_name)
            matched_profs = [
                p for p in matched_profs if normalize_name(str(p.get("name", ""))) == want_pname
            ]
        if not matched_profs:
            return _assertion_finding(
                assertion,
                f"No profile matching type={assertion.profile_type or 'Unit'!r}"
                + (f" name={assertion.profile_name!r}" if assertion.profile_name else "")
                + f" on {assertion.target!r}",
            )

        observed_values: list[str] = []
        for p in matched_profs:
            for ch in p.get("characteristics", []):
                if isinstance(ch, dict) and normalize_name(str(ch.get("name", ""))) == want_field:
                    observed_values.append(normalize_text(str(ch.get("$text", ""))))

        if not observed_values:
            return _assertion_finding(
                assertion,
                f"Field {assertion.field!r} not found on matched profile(s) of {assertion.target!r}",
            )

        # Require every matched profile to agree (prevents silent pass when multi-model profiles drift).
        if not all(v.lower() == want_val.lower() for v in observed_values):
            return _assertion_finding(
                assertion,
                f"Profile field {assertion.field!r} on {assertion.target!r}"
                + (f" ({assertion.profile_name})" if assertion.profile_name else "")
                + f": expected {assertion.expected!r}, got {observed_values}",
                {"expected": assertion.expected, "actual": observed_values},
            )
        return None

    if ck in (CHECK_ABILITY_TEXT_CONTAINS, CHECK_ABILITY_TEXT_NOT_CONTAINS):
        assert assertion.ability is not None
        texts = collect_entry_texts(
            target, owner_cat.catalogue, gs_rules=corpus.game_system_rules, recursive=True
        )
        needle_raw = str(assertion.expected)
        needle = normalize_text(needle_raw)
        if not assertion.case_sensitive:
            needle = needle.lower()

        if assertion.ability == "*":
            if not texts:
                return _assertion_finding(
                    assertion,
                    f"Target {assertion.target!r} has no ability/rule texts to scan",
                )
            corpus_blob = "\n".join(f"{nm}: {txt}" for _, nm, txt in texts)
            hay = normalize_text(corpus_blob)
            if not assertion.case_sensitive:
                hay = hay.lower()
            found = needle in hay
            if ck == CHECK_ABILITY_TEXT_CONTAINS and not found:
                return _assertion_finding(
                    assertion,
                    f"Expected text {needle_raw!r} in abilities/rules of {assertion.target!r}, not found",
                    {"expected": needle_raw, "abilities_scanned": sorted({nm for _, nm, _ in texts})},
                )
            if ck == CHECK_ABILITY_TEXT_NOT_CONTAINS and found:
                return _assertion_finding(
                    assertion,
                    f"Forbidden text {needle_raw!r} found in abilities/rules of {assertion.target!r}",
                    {"forbidden": needle_raw},
                )
            return None

        # Named ability: MUST exist on the target for BOTH contains and not-contains!
        matched_texts = [
            (nm, txt) for _, nm, txt in texts if _match_ability_name(nm, assertion.ability)
        ]
        if not matched_texts:
            return _assertion_finding(
                assertion,
                f"Ability {assertion.ability!r} not found on {assertion.target!r}",
                {"available_abilities": sorted({nm for _, nm, _ in texts})},
            )
        combined = "\n".join(txt for _, txt in matched_texts)
        hay = normalize_text(combined)
        if not assertion.case_sensitive:
            hay = hay.lower()
        found = needle in hay
        if ck == CHECK_ABILITY_TEXT_CONTAINS and not found:
            return _assertion_finding(
                assertion,
                f"Ability {assertion.ability!r} on {assertion.target!r} missing expected text {needle_raw!r}",
                {"ability": assertion.ability, "expected": needle_raw, "actual_excerpt": combined[:240]},
            )
        if ck == CHECK_ABILITY_TEXT_NOT_CONTAINS and found:
            return _assertion_finding(
                assertion,
                f"Ability {assertion.ability!r} on {assertion.target!r} contains forbidden text {needle_raw!r}",
                {"ability": assertion.ability, "forbidden": needle_raw, "actual_excerpt": combined[:240]},
            )
        return None

    if ck == CHECK_POINTS_EQUALS:
        want_pts = assertion.expected
        if assertion.target_type == "detachment":
            field_nm = assertion.field or "Detachment Points"
            cost = find_cost_by_name(target, field_nm)
            if cost is None:
                return _assertion_finding(
                    assertion, f"Cost field {field_nm!r} missing on detachment {assertion.target!r}"
                )
            actual = cost.get("value")
            if actual != want_pts:
                return _assertion_finding(
                    assertion,
                    f"Detachment {assertion.target!r} {field_nm}: expected {want_pts}, got {actual}",
                    {"expected": want_pts, "actual": actual},
                )
            return None

        if assertion.target_type == "enhancement":
            cost = pts_cost(target)
            if cost is None:
                return _assertion_finding(
                    assertion, f"Missing pts cost on enhancement {assertion.target!r}"
                )
            actual = cost.get("value")
            if actual != want_pts:
                return _assertion_finding(
                    assertion,
                    f"Enhancement {assertion.target!r} pts: expected {want_pts}, got {actual}",
                    {"expected": want_pts, "actual": actual},
                )
            return None

        # Unit wargear option price
        if assertion.wargear is not None:
            want_wg = normalize_name(assertion.wargear)
            wg_entries = _collect_wargear_entries(target)
            exact_hits = [e for e in wg_entries if normalize_name(str(e.get("name", ""))) == want_wg]
            if not exact_hits:
                # Allow substring match when wargear is paired (e.g. "Storm Bolter & Cyclone Missile Launcher")
                exact_hits = [
                    e for e in wg_entries if want_wg in normalize_name(str(e.get("name", "")))
                ]
            priced_hits = [e for e in exact_hits if pts_cost(e) is not None]
            if not priced_hits:
                return _assertion_finding(
                    assertion,
                    f"Wargear {assertion.wargear!r} with pts cost not found on {assertion.target!r}",
                )
            vals = sorted({pts_cost(e)["value"] for e in priced_hits if pts_cost(e) is not None})
            if vals != [want_pts]:
                return _assertion_finding(
                    assertion,
                    f"Wargear {assertion.wargear!r} on {assertion.target!r}: expected {want_pts} pts, got {vals}",
                    {"expected": want_pts, "actual": vals},
                )
            return None

        # Unit base / band / copy-tier price
        bc = pts_cost(target)
        if bc is None or not isinstance(bc.get("value"), (int, float)):
            return _assertion_finding(assertion, f"Missing base pts cost on unit {assertion.target!r}")
        base_val = bc["value"]

        if assertion.band is not None:
            opts = collect_size_options(target)
            matched_opt = None
            if isinstance(assertion.band, int):
                for _lbl, parsed_sz, node in opts:
                    if parsed_sz == assertion.band:
                        matched_opt = node
                        break
            else:
                want_band_norm = normalize_name(assertion.band)
                for lbl, parsed_sz, node in opts:
                    if normalize_name(lbl) == want_band_norm or (
                        parsed_sz is not None and str(parsed_sz) == want_band_norm
                    ):
                        matched_opt = node
                        break
            if matched_opt is None:
                return _assertion_finding(
                    assertion,
                    f"Size band {assertion.band!r} not found on unit {assertion.target!r}",
                    {"available_bands": [lbl for lbl, _, _ in opts]},
                )
            cc = pts_cost(matched_opt)
            if cc is None or not isinstance(cc.get("value"), (int, float)):
                return _assertion_finding(
                    assertion,
                    f"Size band {assertion.band!r} on {assertion.target!r} has no pts cost",
                )
            unit_pts = base_val + cc["value"]
        else:
            unit_pts = base_val

        if assertion.copy_tier is not None:
            tiers = dict((t, m) for t, m in tier_modifiers(target) if t is not None)
            if assertion.copy_tier not in tiers:
                return _assertion_finding(
                    assertion,
                    f"Copy tier copiesBefore={assertion.copy_tier} not found on {assertion.target!r}",
                    {"available_tiers": sorted(tiers.keys())},
                )
            inc = tiers[assertion.copy_tier].get("value")
            if not isinstance(inc, (int, float)):
                return _assertion_finding(
                    assertion,
                    f"Copy tier copiesBefore={assertion.copy_tier} on {assertion.target!r} has non-numeric increment",
                )
            actual_pts = unit_pts + inc
        else:
            actual_pts = unit_pts

        if actual_pts != want_pts:
            return _assertion_finding(
                assertion,
                f"Points mismatch on {assertion.target!r}"
                + (f" (band={assertion.band})" if assertion.band is not None else "")
                + (f" (copyTier={assertion.copy_tier})" if assertion.copy_tier is not None else "")
                + f": expected {want_pts}, got {actual_pts}",
                {"expected": want_pts, "actual": actual_pts},
            )
        return None

    if ck == CHECK_LEADER_LIST_EQUALS:
        actual_set, raw_map, labels = extract_leader_associations(target)
        expected_set = {normalize_name(x) for x in assertion.expected}
        if assertion.role is not None:
            norm_labels = {normalize_name(lbl) for lbl in labels}
            if normalize_name(assertion.role) not in norm_labels:
                return _assertion_finding(
                    assertion,
                    f"Leader role mismatch on {assertion.target!r}: expected {assertion.role!r}, got {sorted(labels)}",
                    {"expected_role": assertion.role, "actual_roles": sorted(labels)},
                )
        if actual_set != expected_set:
            missing = sorted(expected_set - actual_set)
            extra = sorted(actual_set - expected_set)
            return _assertion_finding(
                assertion,
                f"Leader list mismatch on {assertion.target!r}: missing={missing}, unexpected={extra}",
                {
                    "expected": sorted(assertion.expected),
                    "actual": sorted(raw_map.values()),
                    "missing": missing,
                    "unexpected": extra,
                },
            )
        return None

    if ck == CHECK_ENHANCEMENT_ELIGIBLE_COUNT:
        want_count = int(assertion.expected)
        raw_ids = extract_eligible_enh_ids(target)
        has_link = has_enhancements_link_or_group(target, owner_cat.catalogue)
        if want_count == 0:
            if raw_ids or has_link:
                return _assertion_finding(
                    assertion,
                    f"Expected 0 eligible enhancements on {assertion.target!r}, found {len(raw_ids)} ELIGIBLE_ENH IDs (enhancements_link={has_link})",
                    {"expected": 0, "actual_raw_ids": len(raw_ids), "has_enhancements_link": has_link},
                )
            return None
        resolved_ids = [eid for eid in raw_ids if eid in defined_enh_ids]
        if len(resolved_ids) != want_count:
            return _assertion_finding(
                assertion,
                f"Expected {want_count} resolved eligible enhancements on {assertion.target!r}, found {len(resolved_ids)} (raw={len(raw_ids)})",
                {"expected": want_count, "actual_resolved": len(resolved_ids), "actual_raw": len(raw_ids)},
            )
        return None

    return _assertion_finding(assertion, f"Unsupported assertion check {ck!r}")


def run_errata_assertions(
    corpus: LoadedCorpus,
    assertions_dir: Path,
    defined_enh_ids: set[str],
) -> tuple[list[Finding], dict[str, Any]]:
    """Load and evaluate all per-faction errata assertion files."""
    by_faction, loaded_files = load_all_assertions(assertions_dir)
    findings: list[Finding] = []
    per_faction: dict[str, dict[str, int]] = {}
    total_checked = 0
    total_passed = 0
    total_failed = 0

    for faction in sorted(by_faction):
        items = by_faction[faction]
        f_passed = 0
        f_failed = 0
        for a in items:
            total_checked += 1
            res = evaluate_assertion(corpus, a, defined_enh_ids)
            if res is None:
                f_passed += 1
                total_passed += 1
            else:
                f_failed += 1
                total_failed += 1
                findings.append(res)
        per_faction[faction] = {
            "assertions_checked": len(items),
            "passed": f_passed,
            "failed": f_failed,
        }

    if total_checked == 0:
        findings.append(
            Finding(
                key=f"{CHECK_INPUT_INTEGRITY}::(assertions)::zero-assertions",
                check=CHECK_INPUT_INTEGRITY,
                severity="error",
                catalogue="(assertions)",
                target=str(assertions_dir),
                message="Zero errata assertions were evaluated",
            )
        )

    coverage = {
        "files_loaded": len(loaded_files),
        "factions_checked": len(by_faction),
        "assertions_checked": total_checked,
        "assertions_passed": total_passed,
        "assertions_failed": total_failed,
        "per_faction": per_faction,
    }
    return findings, coverage
