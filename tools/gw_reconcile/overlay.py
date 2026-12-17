"""Errata overlay loading, strict validation, and idempotent application."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import (
    ABILITIES_DESCRIPTION_CHAR_ID,
    ABILITIES_PROFILE_TYPE_ID,
    PTS_COST_TYPE_ID,
    THREE_DP_CATEGORY_ID,
    THREE_DP_CATEGORY_NAME,
)
from .matcher import (
    collect_catalogue_detachments,
    collect_catalogue_enhancements,
    find_cost_by_name,
    normalize_name,
    pts_cost,
    size_children,
    tier_modifiers,
)


class OverlayConfigError(ValueError):
    """Raised on malformed overlay JSON, duplicate entries, or missing overlay target."""


KIND_FIELD_SET = "field-set"
KIND_LEADER_REMOVE = "leader-remove"
KIND_DETACHMENT_ABILITY_ATTACH = "detachment-ability-attach"
KIND_ENHANCEMENT_CLEAR = "enhancement-clear"
KIND_CATEGORY_ADD = "category-add"
KIND_ABILITY_TEXT_REPLACE = "ability-text-replace"
KIND_POINTS_SET = "points-set"

VALID_OVERLAY_KINDS: frozenset[str] = frozenset(
    {
        KIND_FIELD_SET,
        KIND_LEADER_REMOVE,
        KIND_DETACHMENT_ABILITY_ATTACH,
        KIND_ENHANCEMENT_CLEAR,
        KIND_CATEGORY_ADD,
        KIND_ABILITY_TEXT_REPLACE,
        KIND_POINTS_SET,
    }
)

_COMMON_REQUIRED_KEYS = ("catalogue", "entry", "source", "date", "note")
_COMMON_ALLOWED_KEYS = frozenset((*_COMMON_REQUIRED_KEYS, "kind"))

_KIND_REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    KIND_FIELD_SET: ("field", "value"),
    KIND_LEADER_REMOVE: ("remove",),
    KIND_DETACHMENT_ABILITY_ATTACH: ("ability",),
    KIND_ENHANCEMENT_CLEAR: (),
    KIND_CATEGORY_ADD: ("category",),
    KIND_ABILITY_TEXT_REPLACE: ("ability", "guard", "value"),
    KIND_POINTS_SET: ("points",),
}

_LEADER_BULLET_RE = re.compile(r"^\s*[-•*]\s*(.+?)\s*$")


@dataclass(frozen=True)
class PointsSurcharge:
    copies_before: int
    increment: int | float


@dataclass(frozen=True)
class PointsSpec:
    base: int | float
    bands: dict[int, int | float] | None = None
    surcharges: tuple[PointsSurcharge, ...] = ()


@dataclass(frozen=True)
class OverlayEntry:
    catalogue: str
    entry: str
    source: str
    date: str
    note: str
    kind: str = KIND_FIELD_SET
    field: str = ""
    value: int | float | str | None = None
    remove: str | None = None
    ability_name: str | None = None
    ability_description: str | None = None
    category: str | None = None
    guard: str | None = None
    points: PointsSpec | None = None

    def discriminator(self) -> str:
        """Return normalized per-kind uniqueness discriminator."""
        if self.kind == KIND_FIELD_SET:
            return normalize_name(self.field)
        if self.kind == KIND_LEADER_REMOVE:
            return normalize_name(self.remove or "")
        if self.kind == KIND_DETACHMENT_ABILITY_ATTACH:
            return normalize_name(self.ability_name or "")
        if self.kind == KIND_ENHANCEMENT_CLEAR:
            return ""
        if self.kind == KIND_CATEGORY_ADD:
            return normalize_name(self.category or "")
        if self.kind == KIND_ABILITY_TEXT_REPLACE:
            return normalize_name(self.ability_name or "")
        if self.kind == KIND_POINTS_SET:
            return ""
        return ""

    def field_label(self) -> str:
        """Return concise human-readable target facet label for reporting."""
        if self.kind == KIND_FIELD_SET:
            return self.field
        if self.kind == KIND_LEADER_REMOVE:
            return f"leader ({self.remove})"
        if self.kind == KIND_DETACHMENT_ABILITY_ATTACH:
            return f"ability ({self.ability_name})"
        if self.kind == KIND_ENHANCEMENT_CLEAR:
            return "enhancements"
        if self.kind == KIND_CATEGORY_ADD:
            return f"category ({self.category})"
        if self.kind == KIND_ABILITY_TEXT_REPLACE:
            return f"ability ({self.ability_name})"
        if self.kind == KIND_POINTS_SET:
            return "points"
        return self.kind

    def entry_key(self) -> str:
        """Return canonical stable identity shared with errata_check."""
        return overlay_entry_key(self.catalogue, self.kind, self.entry, self.field_label())


@dataclass(frozen=True)
class OverlayOutcome:
    catalogue: str
    entry: str
    field: str
    status: str  # "applied" | "noop" | "error"
    kind: str = KIND_FIELD_SET
    old_value: Any = None
    new_value: Any = None
    detail: str = ""
    source: str = ""
    date: str = ""
    note: str = ""

    def entry_key(self) -> str:
        """Return canonical stable identity shared with errata_check."""
        return overlay_entry_key(self.catalogue, self.kind, self.entry, self.field)


def overlay_entry_key(catalogue: str, kind: str, entry: str, field_label: str) -> str:
    """Return canonical stable entry identity used by source verdicts and errata_check."""
    return f"{catalogue}::{kind}::{entry}::{field_label}"


def _det_id(*parts: str) -> str:
    raw = "|".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def _collect_all_ids(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        nid = node.get("id")
        if isinstance(nid, str):
            out.add(nid)
        for v in node.values():
            _collect_all_ids(v, out)
    elif isinstance(node, list):
        for item in node:
            _collect_all_ids(item, out)


def _unique_det_id(cat_obj: dict[str, Any], *parts: str) -> str:
    existing: set[str] = set()
    _collect_all_ids(cat_obj, existing)
    cand = _det_id(*parts)
    if cand not in existing:
        return cand
    suffix = 1
    while True:
        cand = _det_id(*parts, str(suffix))
        if cand not in existing:
            return cand
        suffix += 1


def _require_non_empty_str(item: dict[str, Any], key: str, idx: int, ctx: str = "") -> str:
    val = item.get(key)
    prefix = f"Overlay entry #{idx}" + (f" {ctx}" if ctx else "")
    if not isinstance(val, str) or not val.strip():
        raise OverlayConfigError(f"{prefix} field {key!r} must be a non-empty string")
    return val


def _require_number(val: Any, label: str, idx: int, *, non_negative: bool = False) -> int | float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise OverlayConfigError(
            f"Overlay entry #{idx} {label} must be a number, got {type(val).__name__}"
        )
    if non_negative and val < 0:
        raise OverlayConfigError(f"Overlay entry #{idx} {label} must be non-negative, got {val}")
    return val


def _parse_points_spec(raw_points: Any, idx: int) -> PointsSpec:
    if not isinstance(raw_points, dict):
        raise OverlayConfigError(
            f"Overlay entry #{idx} field 'points' must be an object, got {type(raw_points).__name__}"
        )
    allowed_pts_keys = {"base", "bands", "surcharges"}
    unknown = sorted(set(raw_points.keys()) - allowed_pts_keys)
    if unknown:
        raise OverlayConfigError(
            f"Overlay entry #{idx} 'points' has unexpected key(s): {', '.join(unknown)}"
        )
    if "base" not in raw_points:
        raise OverlayConfigError(f"Overlay entry #{idx} 'points' missing required key 'base'")
    base = _require_number(raw_points["base"], "points.base", idx, non_negative=True)

    bands: dict[int, int | float] | None = None
    if "bands" in raw_points:
        raw_bands = raw_points["bands"]
        if not isinstance(raw_bands, dict) or not raw_bands:
            raise OverlayConfigError(
                f"Overlay entry #{idx} 'points.bands' must be a non-empty object mapping model counts to points"
            )
        parsed_bands: dict[int, int | float] = {}
        for k, v in raw_bands.items():
            if not isinstance(k, str) or not k.isdigit() or int(k) < 1:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.bands' key {k!r} must be a positive integer string"
                )
            sz = int(k)
            if sz in parsed_bands:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.bands' has duplicate size {sz}"
                )
            parsed_bands[sz] = _require_number(
                v, f"points.bands[{k!r}]", idx, non_negative=True
            )
        smallest = min(parsed_bands)
        if parsed_bands[smallest] != base:
            raise OverlayConfigError(
                f"Overlay entry #{idx} 'points.base' ({base}) must equal smallest band "
                f"points.bands['{smallest}'] ({parsed_bands[smallest]})"
            )
        bands = parsed_bands

    surcharges: list[PointsSurcharge] = []
    if "surcharges" in raw_points:
        raw_surcharges = raw_points["surcharges"]
        if not isinstance(raw_surcharges, list):
            raise OverlayConfigError(
                f"Overlay entry #{idx} 'points.surcharges' must be a list, got {type(raw_surcharges).__name__}"
            )
        seen_thresholds: set[int] = set()
        for s_idx, sc in enumerate(raw_surcharges):
            if not isinstance(sc, dict):
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.surcharges[{s_idx}]' must be an object"
                )
            expected_sc_keys = {"copiesBefore", "increment"}
            if set(sc.keys()) != expected_sc_keys:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.surcharges[{s_idx}]' must have exact keys "
                    "'copiesBefore' and 'increment'"
                )
            cb = sc["copiesBefore"]
            if isinstance(cb, bool) or not isinstance(cb, int) or cb < 1:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.surcharges[{s_idx}].copiesBefore' must be an integer >= 1"
                )
            if cb in seen_thresholds:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'points.surcharges' has duplicate copiesBefore={cb}"
                )
            seen_thresholds.add(cb)
            inc = _require_number(
                sc["increment"], f"points.surcharges[{s_idx}].increment", idx
            )
            surcharges.append(PointsSurcharge(copies_before=cb, increment=inc))

    return PointsSpec(
        base=base,
        bands=bands,
        surcharges=tuple(sorted(surcharges, key=lambda s: s.copies_before)),
    )


def load_overlay(overlay_path: Path) -> list[OverlayEntry]:
    """Load and strictly validate overlay.json. Raises OverlayConfigError on any schema issue."""
    if not overlay_path.exists():
        raise OverlayConfigError(f"Overlay file not found: {overlay_path}")

    try:
        raw = json.loads(overlay_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OverlayConfigError(f"Malformed overlay JSON in {overlay_path}: {exc}") from exc

    if not isinstance(raw, list):
        raise OverlayConfigError(
            f"Overlay JSON in {overlay_path} must be a JSON array, got {type(raw).__name__}"
        )

    entries: list[OverlayEntry] = []
    seen_keys: dict[tuple[str, str, str, str], int] = {}

    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise OverlayConfigError(
                f"Overlay entry #{idx} must be an object, got {type(item).__name__}"
            )

        raw_kind = item.get("kind", KIND_FIELD_SET)
        if not isinstance(raw_kind, str) or raw_kind not in VALID_OVERLAY_KINDS:
            raise OverlayConfigError(
                f"Overlay entry #{idx} invalid 'kind' {raw_kind!r}; "
                f"expected one of: {', '.join(sorted(VALID_OVERLAY_KINDS))}"
            )
        kind = raw_kind

        required_keys = (*_COMMON_REQUIRED_KEYS, *_KIND_REQUIRED_KEYS[kind])
        missing = [k for k in required_keys if k not in item]
        if missing:
            raise OverlayConfigError(
                f"Overlay entry #{idx} ({kind}) missing required key(s): {', '.join(missing)}"
            )

        allowed_keys = _COMMON_ALLOWED_KEYS | set(_KIND_REQUIRED_KEYS[kind])
        unexpected = sorted(set(item.keys()) - allowed_keys)
        if unexpected:
            raise OverlayConfigError(
                f"Overlay entry #{idx} ({kind}) has unexpected key(s): {', '.join(unexpected)}"
            )

        catalogue = _require_non_empty_str(item, "catalogue", idx)
        entry_name = _require_non_empty_str(item, "entry", idx)
        for meta_key in ("source", "date", "note"):
            if not isinstance(item[meta_key], str):
                raise OverlayConfigError(
                    f"Overlay entry #{idx} field {meta_key!r} must be a string"
                )
        source = item["source"]
        date = item["date"]
        note = item["note"]

        if kind == KIND_FIELD_SET:
            field_name = _require_non_empty_str(item, "field", idx)
            num_val = _require_number(item["value"], "field 'value'", idx)
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                field=field_name,
                value=num_val,
            )
        elif kind == KIND_LEADER_REMOVE:
            remove_unit = _require_non_empty_str(item, "remove", idx)
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                remove=remove_unit,
            )
        elif kind == KIND_DETACHMENT_ABILITY_ATTACH:
            ab = item["ability"]
            if not isinstance(ab, dict):
                raise OverlayConfigError(
                    f"Overlay entry #{idx} field 'ability' must be an object, got {type(ab).__name__}"
                )
            if set(ab.keys()) != {"name", "description"}:
                raise OverlayConfigError(
                    f"Overlay entry #{idx} 'ability' must have exact keys 'name' and 'description'"
                )
            ab_name = _require_non_empty_str(ab, "name", idx, ctx="'ability'")
            ab_desc = _require_non_empty_str(ab, "description", idx, ctx="'ability'")
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                ability_name=ab_name,
                ability_description=ab_desc,
            )
        elif kind == KIND_ENHANCEMENT_CLEAR:
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
            )
        elif kind == KIND_CATEGORY_ADD:
            cat_name = _require_non_empty_str(item, "category", idx)
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                category=cat_name,
            )
        elif kind == KIND_ABILITY_TEXT_REPLACE:
            ab_name = _require_non_empty_str(item, "ability", idx)
            guard = _require_non_empty_str(item, "guard", idx)
            rep_val = _require_non_empty_str(item, "value", idx)
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                ability_name=ab_name,
                guard=guard,
                value=rep_val,
            )
        elif kind == KIND_POINTS_SET:
            pts_spec = _parse_points_spec(item["points"], idx)
            ov = OverlayEntry(
                catalogue=catalogue,
                entry=entry_name,
                source=source,
                date=date,
                note=note,
                kind=kind,
                points=pts_spec,
            )
        else:  # pragma: no cover - guarded by VALID_OVERLAY_KINDS
            raise OverlayConfigError(f"Unsupported overlay kind: {kind!r}")

        dedup_key = (ov.kind, ov.catalogue, normalize_name(ov.entry), ov.discriminator())
        if dedup_key in seen_keys:
            prev_idx = seen_keys[dedup_key]
            raise OverlayConfigError(
                f"Duplicate overlay entry #{idx} conflicts with entry #{prev_idx}: "
                f"kind={ov.kind!r}, catalogue={ov.catalogue!r}, entry={ov.entry!r}, "
                f"discriminator={ov.discriminator()!r}"
            )
        seen_keys[dedup_key] = idx
        entries.append(ov)

    return entries


def load_gs_categories(catalogue_dir: Path) -> dict[str, tuple[str, str]]:
    """Load canonical GameSystem categories from Warhammer 40,000.json if present."""
    gs_path = catalogue_dir / "Warhammer 40,000.json"
    if not gs_path.exists():
        return {}
    try:
        raw = json.loads(gs_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    gs = raw.get("gameSystem") if isinstance(raw, dict) else None
    if not isinstance(gs, dict):
        return {}
    out: dict[str, tuple[str, str]] = {}
    for ce in gs.get("categoryEntries", []):
        if isinstance(ce, dict) and isinstance(ce.get("name"), str) and isinstance(ce.get("id"), str):
            out[normalize_name(ce["name"])] = (ce["name"], ce["id"])
    return out


def _collect_all_units(catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all top-level unit/model sharedSelectionEntries (with or without pts cost)."""
    return [
        se
        for se in catalogue.get("sharedSelectionEntries", [])
        if isinstance(se, dict) and se.get("type") in ("unit", "model")
    ]


def _find_detachment_target(catalogue: dict[str, Any], entry_name: str) -> dict[str, Any] | None:
    target = normalize_name(entry_name)
    hits = [
        d
        for d in collect_catalogue_detachments(catalogue)
        if normalize_name(str(d.get("name", ""))) == target
    ]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target detachment {entry_name!r} ({len(hits)} matches)"
        )
    return None


def _find_unit_target(catalogue: dict[str, Any], entry_name: str) -> dict[str, Any] | None:
    target = normalize_name(entry_name)
    hits = [
        u
        for u in _collect_all_units(catalogue)
        if normalize_name(str(u.get("name", ""))) == target
    ]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target unit {entry_name!r} ({len(hits)} matches)"
        )
    return None


def _find_enhancement_target(catalogue: dict[str, Any], entry_name: str) -> dict[str, Any] | None:
    target = normalize_name(entry_name)
    hits = [
        e
        for _, e in collect_catalogue_enhancements(catalogue)
        if normalize_name(str(e.get("name", ""))) == target
    ]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target enhancement {entry_name!r} ({len(hits)} matches)"
        )
    return None


def _find_overlay_target(catalogue: dict[str, Any], entry_name: str) -> tuple[dict[str, Any] | None, str]:
    """Locate an overlay target entry across detachments, units, and enhancements."""
    det = _find_detachment_target(catalogue, entry_name)
    if det is not None:
        return det, "detachment"
    unit = _find_unit_target(catalogue, entry_name)
    if unit is not None:
        return unit, "unit"
    enh = _find_enhancement_target(catalogue, entry_name)
    if enh is not None:
        return enh, "enhancement"
    return None, ""


def _find_target_for_entry(
    catalogue: dict[str, Any], ov: OverlayEntry
) -> tuple[dict[str, Any] | None, str]:
    """Locate the target entry appropriate for `ov.kind`."""
    if ov.kind == KIND_DETACHMENT_ABILITY_ATTACH:
        det = _find_detachment_target(catalogue, ov.entry)
        return (det, "detachment") if det is not None else (None, "")
    if ov.kind in (
        KIND_LEADER_REMOVE,
        KIND_ENHANCEMENT_CLEAR,
        KIND_CATEGORY_ADD,
        KIND_POINTS_SET,
    ):
        unit = _find_unit_target(catalogue, ov.entry)
        return (unit, "unit") if unit is not None else (None, "")
    # field-set and ability-text-replace can target detachments, units, or enhancements
    return _find_overlay_target(catalogue, ov.entry)


def _is_three_dp_link(link: Any) -> bool:
    if not isinstance(link, dict):
        return False
    return (
        link.get("targetId") == THREE_DP_CATEGORY_ID
        or normalize_name(str(link.get("name", ""))) == normalize_name(THREE_DP_CATEGORY_NAME)
    )


def _sync_three_dp_category_link(det_entry: dict[str, Any], target_dp: int | float) -> str:
    """Apply the 3DP Detachment categoryLink rule.

    - target_dp != 3: remove '3DP Detachment' categoryLink if present.
    - target_dp == 3: ensure '3DP Detachment' categoryLink is present.

    Returns a short description of any link change made, or '' if unchanged.
    """
    links = det_entry.get("categoryLinks")
    has_link = isinstance(links, list) and any(_is_three_dp_link(cl) for cl in links)

    if target_dp != 3:
        if not has_link:
            return ""
        new_links = [cl for cl in links if not _is_three_dp_link(cl)]
        if new_links:
            det_entry["categoryLinks"] = new_links
        else:
            det_entry.pop("categoryLinks", None)
        return "removed 3DP Detachment categoryLink"

    # target_dp == 3
    if has_link:
        return ""
    entry_id = str(det_entry.get("id") or det_entry.get("name", "detachment"))
    link_obj = {
        "name": THREE_DP_CATEGORY_NAME,
        "id": _det_id(entry_id, "cat", THREE_DP_CATEGORY_ID),
        "hidden": False,
        "primary": False,
        "targetId": THREE_DP_CATEGORY_ID,
    }
    if not isinstance(links, list):
        det_entry["categoryLinks"] = [link_obj]
    else:
        links.append(link_obj)
    return "added 3DP Detachment categoryLink"


def validate_overlay_targets(
    overlay_entries: list[OverlayEntry],
    catalogue_dir: Path,
    loaded_catalogues: dict[str, dict[str, Any]],
) -> None:
    """Fail fast if any overlay entry points at a missing catalogue or missing target entry."""
    for ov in overlay_entries:
        cat_path = catalogue_dir / ov.catalogue
        if not cat_path.exists():
            raise OverlayConfigError(
                f"Overlay target catalogue does not exist: {ov.catalogue!r} (in {catalogue_dir})"
            )
        if ov.catalogue not in loaded_catalogues:
            try:
                data = json.loads(cat_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise OverlayConfigError(
                    f"Overlay target catalogue {ov.catalogue!r} is invalid JSON: {exc}"
                ) from exc
            if not isinstance(data, dict) or not isinstance(data.get("catalogue"), dict):
                raise OverlayConfigError(
                    f"Overlay target catalogue {ov.catalogue!r} missing top-level 'catalogue' object"
                )
            loaded_catalogues[ov.catalogue] = data

        cat_obj = loaded_catalogues[ov.catalogue]["catalogue"]
        target, _target_type = _find_target_for_entry(cat_obj, ov)
        if target is None:
            raise OverlayConfigError(
                f"Overlay ({ov.kind}) target entry {ov.entry!r} not found in catalogue {ov.catalogue!r}"
            )


def _outcome(
    ov: OverlayEntry,
    status: str,
    detail: str,
    *,
    old_value: Any = None,
    new_value: Any = None,
) -> OverlayOutcome:
    return OverlayOutcome(
        catalogue=ov.catalogue,
        entry=ov.entry,
        field=ov.field_label(),
        status=status,
        kind=ov.kind,
        old_value=old_value,
        new_value=new_value,
        detail=detail,
        source=ov.source,
        date=ov.date,
        note=ov.note,
    )


def _apply_field_set(
    ov: OverlayEntry, target: dict[str, Any], target_type: str
) -> tuple[OverlayOutcome, bool]:
    cost = find_cost_by_name(target, ov.field)
    if cost is None:
        return (
            _outcome(
                ov,
                "error",
                f"Cost field {ov.field!r} is absent on entry {ov.entry!r} (not invented)",
            ),
            False,
        )

    assert isinstance(ov.value, (int, float))
    old_val = cost.get("value")
    cost_changed = old_val != ov.value
    if cost_changed:
        cost["value"] = ov.value

    link_detail = ""
    if target_type == "detachment" and normalize_name(ov.field) == "detachment points":
        link_detail = _sync_three_dp_category_link(target, ov.value)

    if not cost_changed and not link_detail:
        return (
            _outcome(
                ov,
                "noop",
                "already satisfied (retirement candidate)",
                old_value=old_val,
                new_value=ov.value,
            ),
            False,
        )

    details: list[str] = []
    if cost_changed:
        details.append(f"{old_val} -> {ov.value}")
    if link_detail:
        details.append(link_detail)

    return (
        _outcome(
            ov,
            "applied",
            "; ".join(details),
            old_value=old_val,
            new_value=ov.value,
        ),
        True,
    )


def _apply_leader_remove(
    ov: OverlayEntry, target: dict[str, Any]
) -> tuple[OverlayOutcome, bool]:
    assert ov.remove is not None
    remove_norm = normalize_name(ov.remove)
    assoc_removed = 0
    profile_removed = 0

    # 1. Remove matching condition(s) from Leader/Support associations
    associations = target.get("associations")
    if isinstance(associations, list):
        kept_assocs: list[Any] = []
        for assoc in associations:
            if not isinstance(assoc, dict):
                kept_assocs.append(assoc)
                continue
            cgs = assoc.get("conditionGroups")
            if isinstance(cgs, list):
                kept_cgs: list[Any] = []
                for cg in cgs:
                    if not isinstance(cg, dict):
                        kept_cgs.append(cg)
                        continue
                    conds = cg.get("conditions")
                    if isinstance(conds, list):
                        new_conds = [
                            c
                            for c in conds
                            if not (
                                isinstance(c, dict)
                                and normalize_name(str(c.get("childName", ""))) == remove_norm
                            )
                        ]
                        assoc_removed += len(conds) - len(new_conds)
                        cg["conditions"] = new_conds
                    has_conds = bool(cg.get("conditions"))
                    has_nested = bool(cg.get("conditionGroups"))
                    if has_conds or has_nested:
                        kept_cgs.append(cg)
                if kept_cgs:
                    assoc["conditionGroups"] = kept_cgs
                else:
                    assoc.pop("conditionGroups", None)

            direct_conds = assoc.get("conditions")
            if isinstance(direct_conds, list):
                new_direct = [
                    c
                    for c in direct_conds
                    if not (
                        isinstance(c, dict)
                        and normalize_name(str(c.get("childName", ""))) == remove_norm
                    )
                ]
                assoc_removed += len(direct_conds) - len(new_direct)
                if new_direct:
                    assoc["conditions"] = new_direct
                else:
                    assoc.pop("conditions", None)

            if assoc.get("conditionGroups") or assoc.get("conditions"):
                kept_assocs.append(assoc)
        if kept_assocs:
            target["associations"] = kept_assocs
        else:
            target.pop("associations", None)

    # 2. Remove matching bullet line from Leader/Support ability profile
    profiles = target.get("profiles")
    if isinstance(profiles, list):
        for prof in profiles:
            if not isinstance(prof, dict):
                continue
            if prof.get("typeName") != "Abilities":
                continue
            if normalize_name(str(prof.get("name", ""))) not in ("leader", "support"):
                continue
            for ch in prof.get("characteristics", []):
                if (
                    isinstance(ch, dict)
                    and ch.get("name") == "Description"
                    and isinstance(ch.get("$text"), str)
                ):
                    lines = ch["$text"].splitlines()
                    kept_lines: list[str] = []
                    removed_here = 0
                    for line in lines:
                        m = _LEADER_BULLET_RE.match(line)
                        if m and normalize_name(m.group(1)) == remove_norm:
                            removed_here += 1
                            continue
                        kept_lines.append(line)
                    if removed_here:
                        profile_removed += removed_here
                        ch["$text"] = "\n".join(kept_lines)

    if assoc_removed == 0 and profile_removed == 0:
        return (
            _outcome(
                ov,
                "noop",
                f"{ov.remove!r} already absent from leader list (retirement candidate)",
            ),
            False,
        )

    parts: list[str] = []
    if assoc_removed:
        parts.append(f"{assoc_removed} association condition(s)")
    if profile_removed:
        parts.append(f"{profile_removed} Leader profile line(s)")
    return (
        _outcome(
            ov,
            "applied",
            f"removed {ov.remove!r} ({', '.join(parts)})",
        ),
        True,
    )


def _find_description_char(profile: dict[str, Any]) -> dict[str, Any] | None:
    for ch in profile.get("characteristics", []):
        if isinstance(ch, dict) and normalize_name(str(ch.get("name", ""))) in (
            "description",
            "descriptions",
        ):
            return ch
    return None


def _apply_detachment_ability_attach(
    ov: OverlayEntry, cat_obj: dict[str, Any], target: dict[str, Any]
) -> tuple[OverlayOutcome, bool]:
    assert ov.ability_name is not None and ov.ability_description is not None
    want_name_norm = normalize_name(ov.ability_name)
    profiles = target.get("profiles")
    if not isinstance(profiles, list):
        profiles = []
        target["profiles"] = profiles

    for prof in profiles:
        if not isinstance(prof, dict):
            continue
        if normalize_name(str(prof.get("name", ""))) == want_name_norm:
            desc_char = _find_description_char(prof)
            if desc_char is not None and desc_char.get("$text") == ov.ability_description:
                return (
                    _outcome(
                        ov,
                        "noop",
                        f"ability {ov.ability_name!r} already attached with matching text (retirement candidate)",
                    ),
                    False,
                )
            if desc_char is not None:
                desc_char["$text"] = ov.ability_description
            else:
                prof.setdefault("characteristics", []).append(
                    {
                        "name": "Description",
                        "$text": ov.ability_description,
                        "typeId": ABILITIES_DESCRIPTION_CHAR_ID,
                    }
                )
            return (
                _outcome(
                    ov,
                    "applied",
                    f"updated existing detachment ability {ov.ability_name!r} description",
                ),
                True,
            )

    det_id = str(target.get("id") or target.get("name", "detachment"))
    prof_id = _unique_det_id(cat_obj, det_id, "overlay-ab", want_name_norm)
    new_prof = {
        "name": ov.ability_name,
        "id": prof_id,
        "hidden": False,
        "typeId": ABILITIES_PROFILE_TYPE_ID,
        "typeName": "Abilities",
        "characteristics": [
            {
                "name": "Description",
                "$text": ov.ability_description,
                "typeId": ABILITIES_DESCRIPTION_CHAR_ID,
            }
        ],
    }

    # Insert before Stratagem profiles to preserve builder.py ordering
    insert_at = len(profiles)
    for i, prof in enumerate(profiles):
        if isinstance(prof, dict) and str(prof.get("name", "")).startswith("Stratagem:"):
            insert_at = i
            break
    profiles.insert(insert_at, new_prof)

    return (
        _outcome(
            ov,
            "applied",
            f"attached detachment ability {ov.ability_name!r} ({len(ov.ability_description)} chars)",
        ),
        True,
    )


def _apply_enhancement_clear(
    ov: OverlayEntry, cat_obj: dict[str, Any], target: dict[str, Any]
) -> tuple[OverlayOutcome, bool]:
    # Identify the catalogue's shared Enhancements group ID (if present)
    enh_group_ids: set[str] = set()
    for seg in cat_obj.get("sharedSelectionEntryGroups", []):
        if isinstance(seg, dict) and normalize_name(str(seg.get("name", ""))) == "enhancements":
            if isinstance(seg.get("id"), str):
                enh_group_ids.add(seg["id"])

    changes: list[str] = []

    # 1. Remove Enhancements entryLink(s)
    entry_links = target.get("entryLinks")
    if isinstance(entry_links, list):
        kept_links = [
            el
            for el in entry_links
            if not (
                isinstance(el, dict)
                and (
                    normalize_name(str(el.get("name", ""))) == "enhancements"
                    or (isinstance(el.get("targetId"), str) and el["targetId"] in enh_group_ids)
                )
            )
        ]
        removed_count = len(entry_links) - len(kept_links)
        if removed_count > 0:
            if kept_links:
                target["entryLinks"] = kept_links
            else:
                target.pop("entryLinks", None)
            changes.append(f"removed {removed_count} Enhancements entryLink(s)")

    # 2. Remove any inline Enhancements selectionEntryGroup (defensive)
    segs = target.get("selectionEntryGroups")
    if isinstance(segs, list):
        kept_segs = [
            g
            for g in segs
            if not (isinstance(g, dict) and normalize_name(str(g.get("name", ""))) == "enhancements")
        ]
        if len(kept_segs) != len(segs):
            if kept_segs:
                target["selectionEntryGroups"] = kept_segs
            else:
                target.pop("selectionEntryGroups", None)
            changes.append("removed inline Enhancements group")

    # 3. Strip ELIGIBLE_ENH:... line(s) from comment
    comment = target.get("comment")
    if isinstance(comment, str):
        lines = comment.splitlines()
        kept_lines = [ln for ln in lines if not ln.startswith("ELIGIBLE_ENH:")]
        if len(kept_lines) != len(lines):
            if kept_lines:
                target["comment"] = "\n".join(kept_lines)
            else:
                target.pop("comment", None)
            changes.append("stripped ELIGIBLE_ENH tag")

    if not changes:
        return (
            _outcome(
                ov,
                "noop",
                "enhancements already cleared (retirement candidate)",
            ),
            False,
        )

    return _outcome(ov, "applied", "; ".join(changes)), True


def _apply_category_add(
    ov: OverlayEntry,
    cat_obj: dict[str, Any],
    target: dict[str, Any],
    gs_categories: dict[str, tuple[str, str]],
) -> tuple[OverlayOutcome, bool]:
    assert ov.category is not None
    want_norm = normalize_name(ov.category)

    links = target.get("categoryLinks")
    if isinstance(links, list):
        for cl in links:
            if isinstance(cl, dict) and normalize_name(str(cl.get("name", ""))) == want_norm:
                return (
                    _outcome(
                        ov,
                        "noop",
                        f"category {ov.category!r} already present (retirement candidate)",
                    ),
                    False,
                )

    # Resolve category (name, targetId): GameSystem -> catalogue categoryEntries -> create local
    cat_name: str | None = None
    cat_target_id: str | None = None

    if want_norm in gs_categories:
        cat_name, cat_target_id = gs_categories[want_norm]
    else:
        for ce in cat_obj.get("categoryEntries", []):
            if (
                isinstance(ce, dict)
                and isinstance(ce.get("name"), str)
                and isinstance(ce.get("id"), str)
                and normalize_name(ce["name"]) == want_norm
            ):
                cat_name, cat_target_id = ce["name"], ce["id"]
                break

    if cat_name is None or cat_target_id is None:
        cat_id = str(cat_obj.get("id") or ov.catalogue)
        cat_target_id = _unique_det_id(cat_obj, cat_id, "overlay-category", want_norm)
        cat_name = ov.category
        cat_obj.setdefault("categoryEntries", []).append(
            {"name": cat_name, "id": cat_target_id, "hidden": False}
        )

    if isinstance(links, list) and any(
        isinstance(cl, dict) and cl.get("targetId") == cat_target_id for cl in links
    ):
        return (
            _outcome(
                ov,
                "noop",
                f"category {cat_name!r} already present (retirement candidate)",
            ),
            False,
        )

    unit_id = str(target.get("id") or target.get("name", "unit"))
    link_obj = {
        "name": cat_name,
        "id": _unique_det_id(cat_obj, unit_id, "overlay-cat", cat_target_id),
        "primary": False,
        "targetId": cat_target_id,
    }
    if not isinstance(links, list):
        target["categoryLinks"] = [link_obj]
    else:
        links.append(link_obj)

    return (
        _outcome(
            ov,
            "applied",
            f"added category {cat_name!r} (targetId={cat_target_id})",
        ),
        True,
    )


def _count_rule_refs(node: Any, rule_id: str) -> int:
    count = 0
    if isinstance(node, dict):
        if node.get("type") == "rule" and node.get("targetId") == rule_id:
            count += 1
        for v in node.values():
            count += _count_rule_refs(v, rule_id)
    elif isinstance(node, list):
        for item in node:
            count += _count_rule_refs(item, rule_id)
    return count


def _apply_ability_text_replace(
    ov: OverlayEntry, cat_obj: dict[str, Any], target: dict[str, Any]
) -> tuple[OverlayOutcome, bool]:
    assert ov.ability_name is not None and ov.guard is not None and isinstance(ov.value, str)
    want_norm = normalize_name(ov.ability_name)
    replacement = ov.value
    guard = ov.guard

    # Locate ability across: (1) inline profiles, (2) inline rules, (3) infoLinks -> sharedRules
    source_kind: str | None = None
    desc_char: dict[str, Any] | None = None
    inline_rule: dict[str, Any] | None = None
    info_link: dict[str, Any] | None = None
    shared_rule: dict[str, Any] | None = None
    current_text: str | None = None

    for prof in target.get("profiles", []):
        if not isinstance(prof, dict):
            continue
        if normalize_name(str(prof.get("name", ""))) == want_norm:
            ch = _find_description_char(prof)
            if ch is not None and isinstance(ch.get("$text"), str):
                source_kind = "profile"
                desc_char = ch
                current_text = ch["$text"]
                break

    if current_text is None:
        for rule in target.get("rules", []):
            if (
                isinstance(rule, dict)
                and normalize_name(str(rule.get("name", ""))) == want_norm
                and isinstance(rule.get("description"), str)
            ):
                source_kind = "inline-rule"
                inline_rule = rule
                current_text = rule["description"]
                break

    if current_text is None:
        shared_by_id = {
            r["id"]: r
            for r in cat_obj.get("sharedRules", [])
            if isinstance(r, dict) and isinstance(r.get("id"), str)
        }
        for il in target.get("infoLinks", []):
            if not isinstance(il, dict) or il.get("type") != "rule":
                continue
            sr = shared_by_id.get(str(il.get("targetId", "")))
            if sr is None or not isinstance(sr.get("description"), str):
                continue
            if (
                normalize_name(str(il.get("name", ""))) == want_norm
                or normalize_name(str(sr.get("name", ""))) == want_norm
            ):
                source_kind = "shared-rule"
                info_link = il
                shared_rule = sr
                current_text = sr["description"]
                break

    if current_text is None or source_kind is None:
        return (
            _outcome(
                ov,
                "error",
                f"Ability {ov.ability_name!r} not found on entry {ov.entry!r}",
            ),
            False,
        )

    # Check idempotency FIRST (guard may still be a substring of replacement)
    if current_text == replacement:
        return (
            _outcome(
                ov,
                "noop",
                f"ability {ov.ability_name!r} already matches target text (retirement candidate)",
            ),
            False,
        )

    if guard not in current_text:
        return (
            _outcome(
                ov,
                "error",
                f"Ability {ov.ability_name!r} description does not contain guard {guard!r} "
                "and does not equal target text (refusing to blind-overwrite)",
            ),
            False,
        )

    if source_kind == "profile" and desc_char is not None:
        desc_char["$text"] = replacement
        loc = "profile"
    elif source_kind == "inline-rule" and inline_rule is not None:
        inline_rule["description"] = replacement
        loc = "rule"
    elif source_kind == "shared-rule" and shared_rule is not None and info_link is not None:
        ref_count = _count_rule_refs(cat_obj, shared_rule["id"])
        if ref_count <= 1:
            shared_rule["description"] = replacement
            loc = f"sharedRule {shared_rule['id']}"
        else:
            cat_id = str(cat_obj.get("id") or ov.catalogue)
            target_id = str(target.get("id") or ov.entry)
            new_rid = _unique_det_id(cat_obj, cat_id, target_id, "overlay-rule", want_norm)
            cloned_rule = {
                "name": shared_rule.get("name", ov.ability_name),
                "id": new_rid,
                "hidden": bool(shared_rule.get("hidden", False)),
                "description": replacement,
            }
            cat_obj.setdefault("sharedRules", []).append(cloned_rule)
            info_link["targetId"] = new_rid
            loc = f"cloned sharedRule {new_rid}"
    else:  # pragma: no cover - defensive
        return _outcome(ov, "error", f"Failed to resolve ability {ov.ability_name!r}"), False

    return (
        _outcome(
            ov,
            "applied",
            f"replaced {loc} description for {ov.ability_name!r} (guard matched)",
        ),
        True,
    )


def _make_tier_modifier(
    unit_entry: dict[str, Any], copies_before: int, increment: int | float
) -> dict[str, Any]:
    return {
        "field": PTS_COST_TYPE_ID,
        "type": "increment",
        "value": increment,
        "conditionGroups": [
            {
                "type": "and",
                "localConditionGroups": [
                    {
                        "field": "selections",
                        "includeChildForces": True,
                        "includeChildSelections": True,
                        "repeats": 1,
                        "scope": "parent",
                        "type": "atLeast",
                        "value": copies_before,
                        "conditions": [
                            {
                                "childId": "any",
                                "field": "selections",
                                "scope": "self",
                                "shared": True,
                                "type": "before",
                                "value": 1,
                            },
                            {
                                "childId": str(unit_entry.get("id", "")),
                                "childName": str(unit_entry.get("name", "")),
                                "field": "selections",
                                "scope": "self",
                                "shared": True,
                                "type": "instanceOf",
                                "value": 1,
                            },
                        ],
                    }
                ],
            }
        ],
    }


def _apply_points_set(
    ov: OverlayEntry, target: dict[str, Any]
) -> tuple[OverlayOutcome, bool]:
    assert ov.points is not None
    spec = ov.points

    base_cost = pts_cost(target)
    if base_cost is None:
        return (
            _outcome(ov, "error", f"Cost field 'pts' is absent on unit {ov.entry!r}"),
            False,
        )

    children = size_children(target)
    if spec.bands is not None:
        want_sizes = sorted(spec.bands.keys())
        actual_sizes = sorted(children.keys())
        if want_sizes != actual_sizes:
            return (
                _outcome(
                    ov,
                    "error",
                    f"Size bands mismatch on {ov.entry!r}: overlay has {want_sizes}, "
                    f"catalogue has {actual_sizes}",
                ),
                False,
            )
        for sz in want_sizes:
            if pts_cost(children[sz]) is None:
                return (
                    _outcome(
                        ov,
                        "error",
                        f"Size option '{sz} models' on {ov.entry!r} missing 'pts' cost",
                    ),
                    False,
                )
    else:
        if children:
            return (
                _outcome(
                    ov,
                    "error",
                    f"Unit {ov.entry!r} has size bands {sorted(children.keys())}; "
                    "points-set must specify 'bands' for multi-band units",
                ),
                False,
            )

    existing_tiers = tier_modifiers(target)
    if any(t is None for t, _ in existing_tiers):
        return (
            _outcome(
                ov,
                "error",
                f"Unit {ov.entry!r} has a tiered pts modifier without a copy threshold",
            ),
            False,
        )

    # All pre-checks passed; apply mutations atomically
    changes: list[str] = []

    old_base = base_cost.get("value")
    if old_base != spec.base:
        base_cost["value"] = spec.base
        changes.append(f"base {old_base} -> {spec.base}")

    if spec.bands is not None:
        for sz, total_pts in sorted(spec.bands.items()):
            want_delta = total_pts - spec.base
            child_cost = pts_cost(children[sz])
            assert child_cost is not None
            old_delta = child_cost.get("value")
            if old_delta != want_delta:
                child_cost["value"] = want_delta
                changes.append(f"{sz} models delta {old_delta} -> {want_delta} (total {total_pts})")

    desired_surcharges = {s.copies_before: s.increment for s in spec.surcharges}
    existing_by_thresh = {t: m for t, m in existing_tiers if t is not None}

    for cb, inc in sorted(desired_surcharges.items()):
        if cb in existing_by_thresh:
            mod = existing_by_thresh[cb]
            old_inc = mod.get("value")
            if old_inc != inc:
                mod["value"] = inc
                changes.append(f"surcharge copy {cb + 1}+ {old_inc} -> {inc}")
        else:
            target.setdefault("modifiers", []).append(_make_tier_modifier(target, cb, inc))
            changes.append(f"added surcharge copy {cb + 1}+ (+{inc})")

    to_remove = {
        id(m) for t, m in existing_tiers if t is not None and t not in desired_surcharges
    }
    if to_remove:
        for t, m in existing_tiers:
            if t is not None and id(m) in to_remove:
                changes.append(f"removed surcharge copy {t + 1}+ ({m.get('value')})")
        remaining_mods = [m for m in target.get("modifiers", []) if id(m) not in to_remove]
        if remaining_mods:
            target["modifiers"] = remaining_mods
        else:
            target.pop("modifiers", None)

    if not changes:
        return (
            _outcome(
                ov,
                "noop",
                "points already match target cost structure (retirement candidate)",
            ),
            False,
        )

    return _outcome(ov, "applied", "; ".join(changes)), True


def apply_overlay_entry(
    ov: OverlayEntry,
    catalogue_data: dict[str, Any],
    *,
    gs_categories: dict[str, tuple[str, str]] | None = None,
) -> tuple[OverlayOutcome, bool]:
    """Apply one validated overlay entry to `catalogue_data` in memory.

    Returns (OverlayOutcome, changed_bool).
    Never silently skips a missing target or mismatched guard; returns status='error'.
    """
    cat_obj = catalogue_data["catalogue"]
    try:
        target, target_type = _find_target_for_entry(cat_obj, ov)
    except OverlayConfigError as exc:
        return _outcome(ov, "error", str(exc)), False

    if target is None:
        return (
            _outcome(
                ov,
                "error",
                f"Overlay ({ov.kind}) target entry {ov.entry!r} not found in catalogue {ov.catalogue!r}",
            ),
            False,
        )

    if ov.kind == KIND_FIELD_SET:
        return _apply_field_set(ov, target, target_type)
    if ov.kind == KIND_LEADER_REMOVE:
        return _apply_leader_remove(ov, target)
    if ov.kind == KIND_DETACHMENT_ABILITY_ATTACH:
        return _apply_detachment_ability_attach(ov, cat_obj, target)
    if ov.kind == KIND_ENHANCEMENT_CLEAR:
        return _apply_enhancement_clear(ov, cat_obj, target)
    if ov.kind == KIND_CATEGORY_ADD:
        return _apply_category_add(ov, cat_obj, target, gs_categories or {})
    if ov.kind == KIND_ABILITY_TEXT_REPLACE:
        return _apply_ability_text_replace(ov, cat_obj, target)
    if ov.kind == KIND_POINTS_SET:
        return _apply_points_set(ov, target)

    return _outcome(ov, "error", f"Unsupported overlay kind: {ov.kind!r}"), False
