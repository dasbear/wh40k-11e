"""Validate generated BSData JSON catalogues for schema & referential integrity."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import CATALOGUE_SPECS
from .ids import GameSystemIndex


@dataclass
class ValidationResult:
    filename: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unit_count: int = 0


def _collect_local_ids(node: Any, id_counts: dict[str, int]) -> None:
    if isinstance(node, dict):
        nid = node.get("id")
        if isinstance(nid, str):
            id_counts[nid] = id_counts.get(nid, 0) + 1
        for v in node.values():
            _collect_local_ids(v, id_counts)
    elif isinstance(node, list):
        for item in node:
            _collect_local_ids(item, id_counts)


def _check_refs(
    node: Any,
    valid_ids: set[str],
    valid_profile_types: set[str],
    valid_cost_types: set[str],
    errors: list[str],
    path: str = "",
) -> None:
    if isinstance(node, dict):
        if "targetId" in node and isinstance(node["targetId"], str):
            tid = node["targetId"]
            if tid not in valid_ids:
                errors.append(f"Unresolved targetId {tid!r} at {path} ({node.get('name', '')})")

        if "typeName" in node and "typeId" in node and "characteristics" in node:
            if node["typeId"] not in valid_profile_types:
                errors.append(f"Unknown profile typeId {node['typeId']!r} at {path}")

        if "costs" in node and isinstance(node["costs"], list):
            for c in node["costs"]:
                if isinstance(c, dict) and c.get("typeId") not in valid_cost_types:
                    errors.append(f"Unknown cost typeId {c.get('typeId')!r} at {path}")

        for k, v in node.items():
            _check_refs(
                v,
                valid_ids,
                valid_profile_types,
                valid_cost_types,
                errors,
                f"{path}.{k}" if path else k,
            )
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _check_refs(
                item,
                valid_ids,
                valid_profile_types,
                valid_cost_types,
                errors,
                f"{path}[{i}]",
            )


def validate_catalogues(
    repo_dir: Path,
    gs: GameSystemIndex,
    filenames: list[str] | None = None,
) -> list[ValidationResult]:
    """Validate selected (or all managed) catalogues in repo_dir."""
    target_files = filenames or [s.filename for s in CATALOGUE_SPECS]

    # Collect known catalogue IDs and per-catalogue defined IDs across the repo
    # so cross-catalogue links (e.g. SM chapter -> Imperium - Space Marines) validate cleanly.
    repo_cat_ids: set[str] = set()
    cat_defined_ids: dict[str, set[str]] = {}
    for p in repo_dir.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if "catalogue" in d and "id" in d["catalogue"]:
                cid = d["catalogue"]["id"]
                repo_cat_ids.add(cid)
                tmp_counts: dict[str, int] = {}
                _collect_local_ids(d["catalogue"], tmp_counts)
                cat_defined_ids[cid] = set(tmp_counts.keys())
        except Exception:
            continue

    valid_profile_types = {pt.id for pt in gs.profile_types.values()}
    valid_cost_types = set(gs.cost_type_by_name.values())

    results: list[ValidationResult] = []
    for fn in target_files:
        res = ValidationResult(filename=fn)
        p = repo_dir / fn
        if not p.exists():
            res.errors.append(f"File missing: {fn}")
            results.append(res)
            continue

        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            res.errors.append(f"Invalid JSON: {exc}")
            results.append(res)
            continue

        cat = data.get("catalogue")
        if not isinstance(cat, dict):
            res.errors.append("Missing top-level 'catalogue' object")
            results.append(res)
            continue

        for req in ("name", "id", "gameSystemId", "type", "xmlns"):
            if req not in cat:
                res.errors.append(f"Missing required catalogue field: {req}")

        if cat.get("gameSystemId") != gs.game_system_id:
            res.errors.append(
                f"gameSystemId mismatch: {cat.get('gameSystemId')} != {gs.game_system_id}"
            )

        id_counts: dict[str, int] = {}
        _collect_local_ids(cat, id_counts)
        dups = [k for k, c in id_counts.items() if c > 1]
        if dups:
            res.errors.append(f"Duplicate IDs ({len(dups)}): {dups[:5]}")

        linked_ids: set[str] = set()
        for cl in cat.get("catalogueLinks", []):
            tid = cl.get("targetId")
            if isinstance(tid, str) and tid in cat_defined_ids:
                linked_ids |= cat_defined_ids[tid]

        valid_ids = set(id_counts.keys()) | gs.all_ids | repo_cat_ids | linked_ids
        _check_refs(cat, valid_ids, valid_profile_types, valid_cost_types, res.errors)

        # Unit-level sanity checks
        for se in cat.get("sharedSelectionEntries", []):
            if se.get("type") in ("unit", "model"):
                res.unit_count += 1
                cat_links = se.get("categoryLinks", [])
                if not any(cl.get("primary") for cl in cat_links):
                    res.errors.append(f"Unit {se.get('name')!r} missing primary categoryLink")
                has_unit_prof = any(
                    pr.get("typeName") == "Unit" for pr in se.get("profiles", [])
                )
                if not has_unit_prof:
                    res.warnings.append(f"Unit {se.get('name')!r} missing Unit stat profile")
                for c in se.get("costs", []):
                    if c.get("name") == "pts" and c.get("value", 0) < 0:
                        res.errors.append(f"Unit {se.get('name')!r} has negative pts cost")

        results.append(res)

    return results
