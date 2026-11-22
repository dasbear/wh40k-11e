"""Deterministic BSData ID generation and GameSystem ID index."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def det_id(*parts: str) -> str:
    """Return a deterministic BSData-style hex ID (xxxx-xxxx-xxxx-xxxx)."""
    raw = "|".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def normalize_key(name: str) -> str:
    """Case-insensitive, punctuation-normalized lookup key."""
    return (
        name.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .strip()
        .lower()
    )


@dataclass(frozen=True)
class ProfileTypeDef:
    name: str
    id: str
    characteristics: dict[str, str]  # characteristic name -> typeId


@dataclass
class GameSystemIndex:
    game_system_id: str
    game_system_revision: int
    battle_scribe_version: float
    profile_types: dict[str, ProfileTypeDef]
    cost_types: list[dict[str, str]]  # [{"name": ..., "id": ...}]
    cost_type_by_name: dict[str, str]
    category_by_norm: dict[str, tuple[str, str]]  # norm_name -> (canonical_name, id)
    shared_rule_by_norm: dict[str, tuple[str, str]]  # norm_name -> (canonical_name, id)
    shared_se_by_name: dict[str, str]  # exact name -> id
    battle_size_ids: dict[str, str]  # e.g. "incursion" -> id
    force_entry_ids: dict[str, str]  # e.g. "Crusade Force" -> id
    all_ids: set[str]

    @classmethod
    def from_file(cls, path: Path) -> "GameSystemIndex":
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        gs: dict[str, Any] = data["gameSystem"]

        profile_types: dict[str, ProfileTypeDef] = {}
        for pt in gs.get("profileTypes", []):
            chars = {c["name"]: c["id"] for c in pt.get("characteristicTypes", [])}
            profile_types[pt["name"]] = ProfileTypeDef(
                name=pt["name"], id=pt["id"], characteristics=chars
            )

        cost_types = [{"name": ct["name"], "id": ct["id"]} for ct in gs.get("costTypes", [])]
        cost_type_by_name = {ct["name"]: ct["id"] for ct in cost_types}

        category_by_norm: dict[str, tuple[str, str]] = {}
        for ce in gs.get("categoryEntries", []):
            category_by_norm[normalize_key(ce["name"])] = (ce["name"], ce["id"])

        shared_rule_by_norm: dict[str, tuple[str, str]] = {}
        for sr in gs.get("sharedRules", []):
            shared_rule_by_norm[normalize_key(sr["name"])] = (sr["name"], sr["id"])

        shared_se_by_name = {
            se["name"]: se["id"] for se in gs.get("sharedSelectionEntries", [])
        }

        battle_size_ids: dict[str, str] = {}
        for se in gs.get("sharedSelectionEntries", []):
            if se["name"] == "Battle Size":
                for grp in se.get("selectionEntryGroups", []):
                    for opt in grp.get("selectionEntries", []):
                        low = opt["name"].lower()
                        if "incursion" in low:
                            battle_size_ids["incursion"] = opt["id"]
                        elif "strike force" in low:
                            battle_size_ids["strike_force"] = opt["id"]
                        elif "onslaught" in low:
                            battle_size_ids["onslaught"] = opt["id"]

        force_entry_ids = {fe["name"]: fe["id"] for fe in gs.get("forceEntries", [])}

        all_ids: set[str] = set()
        _collect_ids(gs, all_ids)

        return cls(
            game_system_id=gs["id"],
            game_system_revision=int(gs.get("revision", 1)),
            battle_scribe_version=float(gs.get("battleScribeVersion", 2.03)),
            profile_types=profile_types,
            cost_types=cost_types,
            cost_type_by_name=cost_type_by_name,
            category_by_norm=category_by_norm,
            shared_rule_by_norm=shared_rule_by_norm,
            shared_se_by_name=shared_se_by_name,
            battle_size_ids=battle_size_ids,
            force_entry_ids=force_entry_ids,
            all_ids=all_ids,
        )

    def make_costs(
        self,
        pts: int | float = 0,
        dp: int = 0,
        enhancements: int = 0,
    ) -> list[dict[str, Any]]:
        """Build a full BSData cost list matching GameSystem costTypes."""
        overrides = {
            "pts": pts,
            "Detachment Points": dp,
            "Enhancements": enhancements,
        }
        return [
            {
                "name": ct["name"],
                "typeId": ct["id"],
                "value": overrides.get(ct["name"], 0),
            }
            for ct in self.cost_types
        ]


def _collect_ids(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        node_id = node.get("id")
        if isinstance(node_id, str):
            out.add(node_id)
        for v in node.values():
            _collect_ids(v, out)
    elif isinstance(node, list):
        for item in node:
            _collect_ids(item, out)
