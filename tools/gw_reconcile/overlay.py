"""Overlay loading, validation, and application (with 3DP Detachment categoryLink rule)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import THREE_DP_CATEGORY_ID, THREE_DP_CATEGORY_NAME
from .matcher import (
    collect_catalogue_detachments,
    collect_catalogue_enhancements,
    collect_catalogue_units,
    find_cost_by_name,
    normalize_name,
)


class OverlayConfigError(ValueError):
    """Raised on malformed overlay JSON or missing overlay target catalogue/entry."""


@dataclass(frozen=True)
class OverlayEntry:
    catalogue: str
    entry: str
    field: str
    value: int | float
    source: str
    date: str
    note: str


@dataclass(frozen=True)
class OverlayOutcome:
    catalogue: str
    entry: str
    field: str
    status: str  # "applied" | "noop" | "error"
    old_value: int | float | None = None
    new_value: int | float | None = None
    detail: str = ""
    source: str = ""
    date: str = ""
    note: str = ""


_REQUIRED_KEYS = ("catalogue", "entry", "field", "value", "source", "date", "note")


def _det_id(*parts: str) -> str:
    raw = "|".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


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
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise OverlayConfigError(
                f"Overlay entry #{idx} must be an object, got {type(item).__name__}"
            )
        missing = [k for k in _REQUIRED_KEYS if k not in item]
        if missing:
            raise OverlayConfigError(
                f"Overlay entry #{idx} missing required key(s): {', '.join(missing)}"
            )
        for str_key in ("catalogue", "entry", "field"):
            val = item[str_key]
            if not isinstance(val, str) or not val.strip():
                raise OverlayConfigError(
                    f"Overlay entry #{idx} field {str_key!r} must be a non-empty string"
                )
        for meta_key in ("source", "date", "note"):
            if not isinstance(item[meta_key], str):
                raise OverlayConfigError(
                    f"Overlay entry #{idx} field {meta_key!r} must be a string"
                )
        num_val = item["value"]
        if isinstance(num_val, bool) or not isinstance(num_val, (int, float)):
            raise OverlayConfigError(
                f"Overlay entry #{idx} field 'value' must be a number, got {type(num_val).__name__}"
            )
        entries.append(
            OverlayEntry(
                catalogue=item["catalogue"],
                entry=item["entry"],
                field=item["field"],
                value=num_val,
                source=item["source"],
                date=item["date"],
                note=item["note"],
            )
        )

    return entries


def _find_overlay_target(catalogue: dict[str, Any], entry_name: str) -> tuple[dict[str, Any] | None, str]:
    """Locate an overlay target entry across detachments, units, and enhancements."""
    target = normalize_name(entry_name)

    # Search detachments first (most common overlay target, e.g. Detachment Points)
    det_hits = [
        d
        for d in collect_catalogue_detachments(catalogue)
        if normalize_name(str(d.get("name", ""))) == target
    ]
    if len(det_hits) == 1:
        return det_hits[0], "detachment"
    if len(det_hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target detachment {entry_name!r} ({len(det_hits)} matches)"
        )

    # Search units
    unit_hits = [
        u
        for u in collect_catalogue_units(catalogue)
        if normalize_name(str(u.get("name", ""))) == target
    ]
    if len(unit_hits) == 1:
        return unit_hits[0], "unit"
    if len(unit_hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target unit {entry_name!r} ({len(unit_hits)} matches)"
        )

    # Search enhancements
    enh_hits = [
        e
        for _, e in collect_catalogue_enhancements(catalogue)
        if normalize_name(str(e.get("name", ""))) == target
    ]
    if len(enh_hits) == 1:
        return enh_hits[0], "enhancement"
    if len(enh_hits) > 1:
        raise OverlayConfigError(
            f"Ambiguous overlay target enhancement {entry_name!r} ({len(enh_hits)} matches)"
        )

    return None, ""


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
    """Fail fast if any overlay entry points at a missing catalogue or missing entry."""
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
        target, _kind = _find_overlay_target(cat_obj, ov.entry)
        if target is None:
            raise OverlayConfigError(
                f"Overlay target entry {ov.entry!r} not found in catalogue {ov.catalogue!r}"
            )


def apply_overlay_entry(
    ov: OverlayEntry,
    catalogue_data: dict[str, Any],
) -> tuple[OverlayOutcome, bool]:
    """Apply one validated overlay entry to `catalogue_data` in memory.

    Returns (OverlayOutcome, changed_bool).
    If the target entry exists but `ov.field` is absent, returns status='error' without
    inventing the field and without raising.
    """
    cat_obj = catalogue_data["catalogue"]
    target, kind = _find_overlay_target(cat_obj, ov.entry)
    if target is None:
        raise OverlayConfigError(
            f"Overlay target entry {ov.entry!r} not found in catalogue {ov.catalogue!r}"
        )

    cost = find_cost_by_name(target, ov.field)
    if cost is None:
        return (
            OverlayOutcome(
                catalogue=ov.catalogue,
                entry=ov.entry,
                field=ov.field,
                status="error",
                detail=f"Cost field {ov.field!r} is absent on entry {ov.entry!r} (not invented)",
                source=ov.source,
                date=ov.date,
                note=ov.note,
            ),
            False,
        )

    old_val = cost.get("value")
    cost_changed = old_val != ov.value
    if cost_changed:
        cost["value"] = ov.value

    link_detail = ""
    if kind == "detachment" and normalize_name(ov.field) == "detachment points":
        link_detail = _sync_three_dp_category_link(target, ov.value)

    if not cost_changed and not link_detail:
        return (
            OverlayOutcome(
                catalogue=ov.catalogue,
                entry=ov.entry,
                field=ov.field,
                status="noop",
                old_value=old_val,
                new_value=ov.value,
                detail="already satisfied (retirement candidate)",
                source=ov.source,
                date=ov.date,
                note=ov.note,
            ),
            False,
        )

    details: list[str] = []
    if cost_changed:
        details.append(f"{old_val} -> {ov.value}")
    if link_detail:
        details.append(link_detail)

    return (
        OverlayOutcome(
            catalogue=ov.catalogue,
            entry=ov.entry,
            field=ov.field,
            status="applied",
            old_value=old_val,
            new_value=ov.value,
            detail="; ".join(details),
            source=ov.source,
            date=ov.date,
            note=ov.note,
        ),
        True,
    )
