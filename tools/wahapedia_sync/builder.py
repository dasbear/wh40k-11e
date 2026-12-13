"""Build BSData JSON catalogues from Wahapedia 11th Edition CSV datasets."""

from __future__ import annotations

import collections
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import (
    CATALOGUE_SPECS,
    DETACHMENT_UNIT_GATES,
    SM_CHAPTER_KEYWORDS,
    SM_DETACHMENT_CHAPTER_MAP,
    SPACE_MARINES_ID,
    CatalogueSpec,
    DetachmentUnitGate,
)
from .fetcher import WahapediaDataset
from .ids import GameSystemIndex, det_id, normalize_key
from .parsers import (
    ParsedWargearOption,
    UnitCostPlan,
    parse_default_loadout,
    parse_model_costs,
    parse_unit_composition,
    parse_wargear_options,
)
from .text_utils import html_to_inline, html_to_text, normalize_quotes

# Primary category priority matching Warhammer 40,000.json Army Roster forceEntry
PRIMARY_CATEGORY_PRIORITY: tuple[str, ...] = (
    "Epic Hero",
    "Character",
    "Battleline",
    "Dedicated Transport",
    "Fortification",
    "Infantry",
    "Mounted",
    "Beast",
    "Swarm",
    "Monster",
    "Vehicle",
    "Drone",
)

FORCE_DISPOSITION_NAMES: tuple[str, ...] = (
    "Take and Hold",
    "Disruption",
    "Purge the Foe",
    "Priority Assets",
    "Reconnaissance",
)

# Map Wahapedia faction keywords -> GameSystem Faction: category names where they differ
FACTION_KW_ALIAS: dict[str, str] = {
    "aeldari": "Faction: Asuryani",
    "asuryani": "Faction: Asuryani",
    "chaos space marines": "Faction: Heretic Astartes",
    "heretic astartes": "Faction: Heretic Astartes",
    "chaos daemons": "Faction: Legiones Daemonica",
    "legiones daemonica": "Faction: Legiones Daemonica",
    "imperial agents": "Faction: Agents of the Imperium",
    "agents of the imperium": "Faction: Agents of the Imperium",
    "t'au empire": "Faction: T'au Empire",
    "tau empire": "Faction: T'au Empire",
}


@dataclass
class BuildStats:
    filename: str
    catalogue_name: str
    units: int = 0
    legends_units: int = 0
    detachments: int = 0
    enhancements: int = 0
    wargear_groups: int = 0
    wargear_notes: int = 0
    tiered_cost_units: int = 0
    multi_size_units: int = 0
    stub_units: int = 0


class DatasetIndex:
    """Pre-indexed lookup tables over WahapediaDataset for fast catalogue generation."""

    def __init__(self, ds: WahapediaDataset) -> None:
        self.ds = ds
        self.sources_by_id = {r["id"]: r for r in ds.sources}
        self.abilities_by_id = {r["id"]: r for r in ds.abilities}
        self.datasheets_by_id = {r["id"]: r for r in ds.datasheets if r.get("id")}

        full_factions_by_name: dict[str, set[str]] = collections.defaultdict(set)
        for r in ds.datasheets:
            norm_name = normalize_key(normalize_quotes(r.get("name") or "").strip())
            if not norm_name:
                continue
            if (r.get("legend") or "").strip():
                fid = (r.get("faction_id") or "").strip()
                if fid:
                    full_factions_by_name[norm_name].add(fid)

        self.stub_datasheet_ids: set[str] = set()
        for r in ds.datasheets:
            ds_id = r.get("id")
            if not ds_id:
                continue
            if (r.get("legend") or "").strip():
                continue
            norm_name = normalize_key(normalize_quotes(r.get("name") or "").strip())
            if not norm_name:
                continue
            own_faction = (r.get("faction_id") or "").strip()
            full_factions = full_factions_by_name.get(norm_name)
            if full_factions and any(fid != own_faction for fid in full_factions):
                self.stub_datasheet_ids.add(ds_id)

        self.models_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_models:
            self.models_by_ds[r["datasheet_id"]].append(r)

        self.keywords_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_keywords:
            self.keywords_by_ds[r["datasheet_id"]].append(r)

        self.abilities_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_abilities:
            self.abilities_by_ds[r["datasheet_id"]].append(r)

        self.wargear_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_wargear:
            self.wargear_by_ds[r["datasheet_id"]].append(r)

        self.options_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_options:
            self.options_by_ds[r["datasheet_id"]].append(r)

        self.comp_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_unit_composition:
            self.comp_by_ds[r["datasheet_id"]].append(r)

        self.costs_by_ds: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.datasheets_models_cost:
            self.costs_by_ds[r["datasheet_id"]].append(r)

        self.leaders_by_leader: dict[str, list[str]] = collections.defaultdict(list)
        for r in ds.datasheets_leader:
            lid = r.get("leader_id", "")
            aid = r.get("attached_id", "")
            if lid and aid:
                self.leaders_by_leader[lid].append(aid)

        self.detachments_by_faction: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.detachments:
            self.detachments_by_faction[r["faction_id"]].append(r)

        self.det_abilities_by_det: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.detachment_abilities:
            self.det_abilities_by_det[r["detachment_id"]].append(r)

        self.stratagems_by_det: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.stratagems:
            self.stratagems_by_det[r["detachment_id"]].append(r)

        self.enhancements_by_det: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.enhancements:
            self.enhancements_by_det[r["detachment_id"]].append(r)

        self.enh_wargear_by_enh: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for r in ds.enhancements_wargear:
            self.enh_wargear_by_enh[r["enhancement_id"]].append(r)

        self.enh_datasheets_by_enh: dict[str, set[str]] = collections.defaultdict(set)
        self.enh_ids_by_ds: dict[str, set[str]] = collections.defaultdict(set)
        for r in ds.datasheets_enhancements:
            self.enh_datasheets_by_enh[r["enhancement_id"]].add(r["datasheet_id"])
            self.enh_ids_by_ds[r["datasheet_id"]].add(r["enhancement_id"])

        self.chapter_dp_by_det: dict[str, dict[str, int]] = collections.defaultdict(dict)
        for r in ds.detachments_chapter_dp:
            dp_str = r.get("dp", "").strip()
            if dp_str.isdigit():
                self.chapter_dp_by_det[r["detachment_id"]][normalize_key(r["keyword"])] = int(
                    dp_str
                )

    def is_legends(self, datasheet: dict[str, str]) -> bool:
        src = self.sources_by_id.get(datasheet.get("source_id", ""), {})
        blob = f"{src.get('name', '')} {src.get('type', '')}".lower()
        return "legend" in blob

    def is_stub(self, datasheet: dict[str, str]) -> bool:
        ds_id = datasheet.get("id")
        return bool(ds_id) and ds_id in self.stub_datasheet_ids

    def sm_chapter_of_datasheet(self, datasheet_id: str) -> str | None:
        chapter_norms = {normalize_key(c): c for c in SM_CHAPTER_KEYWORDS}
        for kw in self.keywords_by_ds.get(datasheet_id, []):
            if kw.get("is_faction_keyword") == "true":
                norm = normalize_key(kw.get("keyword", ""))
                if norm in chapter_norms:
                    return chapter_norms[norm]
        return None

    def sm_chapter_of_detachment(self, det: dict[str, str]) -> str | None:
        name = normalize_quotes(det.get("name", "")).strip()
        if name in SM_DETACHMENT_CHAPTER_MAP:
            return SM_DETACHMENT_CHAPTER_MAP[name]
        # Fallback: scan detachment ability & enhancement descriptions for a unique chapter match
        blob_parts = [name, det.get("legend", "")]
        for a in self.det_abilities_by_det.get(det["id"], []):
            blob_parts.append(a.get("description", ""))
        for e in self.enhancements_by_det.get(det["id"], []):
            blob_parts.append(e.get("description", ""))
        blob = " ".join(blob_parts).lower()
        hits = [ch for ch in SM_CHAPTER_KEYWORDS if ch.lower() in blob]
        return hits[0] if len(hits) == 1 else None


class CatalogueBuilder:
    """Builds a single BSData JSON catalogue from Wahapedia data."""

    def __init__(
        self,
        spec: CatalogueSpec,
        data: DatasetIndex,
        gs: GameSystemIndex,
        existing_revision: int = 1,
    ) -> None:
        self.spec = spec
        self.data = data
        self.gs = gs
        self.revision = existing_revision
        self.stats = BuildStats(filename=spec.filename, catalogue_name=spec.name)

        self.local_categories: dict[str, dict[str, Any]] = {}  # norm -> categoryEntry
        self.shared_rules: dict[str, dict[str, Any]] = {}  # rule_id -> rule dict
        self.shared_rules_by_sig: dict[tuple[str, str], str] = {}  # (norm_name, norm_desc) -> id

        # Stable per-catalogue IDs for Warlord, Detachment, Enhancements.
        # Space Marine chapter catalogues inherit Detachment/Warlord/Enhancements
        # from Imperium - Space Marines to avoid duplicate root entries.
        owner_cat_id = SPACE_MARINES_ID if spec.sm_chapter else spec.catalogue_id
        self.owner_cat_id = owner_cat_id
        self.warlord_se_id = det_id(owner_cat_id, "sharedSE", "Warlord")
        self.detachment_se_id = det_id(owner_cat_id, "sharedSE", "Detachment")
        self.detachment_grp_id = det_id(owner_cat_id, "sharedSEG", "Detachment")
        self.enhancements_grp_id = det_id(owner_cat_id, "sharedSEG", "Enhancements")
        self.sm_chapter_cat_ids = {
            normalize_key(s.sm_chapter): s.catalogue_id
            for s in CATALOGUE_SPECS
            if s.sm_chapter
        }
        # Map normalized detachment name -> BSData detachment ID for gating units
        self.detachment_bs_id_by_norm: dict[str, str] = {}
        self.active_gates: list[DetachmentUnitGate] = [
            g for g in DETACHMENT_UNIT_GATES if g.faction_id in spec.faction_ids
        ]

    # ------------------------------------------------------------------
    # Helpers: Categories, Rules, Profiles
    # ------------------------------------------------------------------

    def _ensure_category(self, raw_name: str, is_faction: bool = False) -> tuple[str, str]:
        """Resolve category (name, id) from GameSystem or create a catalogue-local entry."""
        clean = normalize_quotes(raw_name).strip()
        if not clean:
            clean = "Unit"

        if is_faction:
            norm_base = normalize_key(clean)
            if norm_base in FACTION_KW_ALIAS:
                target_name = FACTION_KW_ALIAS[norm_base]
            elif clean.lower().startswith("faction:"):
                target_name = clean
            else:
                target_name = f"Faction: {clean}"
            norm = normalize_key(target_name)
            if norm in self.gs.category_by_norm:
                return self.gs.category_by_norm[norm]
            if norm not in self.local_categories:
                cid = det_id(self.spec.catalogue_id, "category", norm)
                self.local_categories[norm] = {
                    "name": target_name,
                    "id": cid,
                    "hidden": False,
                }
            ce = self.local_categories[norm]
            return ce["name"], ce["id"]

        # Non-faction category
        norm = normalize_key(clean)
        # Normalize plural Wahapedia roles/keywords to GameSystem singular categories
        singular_map = {
            "dedicated transports": "dedicated transport",
            "fortifications": "fortification",
        }
        norm = singular_map.get(norm, norm)
        if norm in self.gs.category_by_norm:
            return self.gs.category_by_norm[norm]
        if norm not in self.local_categories:
            cid = det_id(self.spec.catalogue_id, "category", norm)
            self.local_categories[norm] = {
                "name": clean,
                "id": cid,
                "hidden": False,
            }
        ce = self.local_categories[norm]
        return ce["name"], ce["id"]

    def _ensure_shared_rule(
        self, name: str, description: str, prefer_gs: bool = False
    ) -> tuple[str, str]:
        """Resolve a Core rule in GameSystem or register a deduplicated catalogue sharedRule."""
        clean_name = normalize_quotes(name).strip()
        clean_desc = html_to_text(description)

        if prefer_gs:
            norm = normalize_key(clean_name)
            if norm in self.gs.shared_rule_by_norm:
                return self.gs.shared_rule_by_norm[norm]
            # Try base name before parameter, e.g. "Deadly Demise D3" -> "Deadly Demise"
            base = re.sub(r"\s+(?:\d+\+?\*?|D\d+(?:\+\d+)?|\d+\"|\[.*\])$", "", clean_name).strip()
            base_norm = normalize_key(base)
            if base_norm in self.gs.shared_rule_by_norm:
                gs_name, gs_id = self.gs.shared_rule_by_norm[base_norm]
                return clean_name or gs_name, gs_id

        sig = (normalize_key(clean_name), clean_desc)
        if sig in self.shared_rules_by_sig:
            rid = self.shared_rules_by_sig[sig]
            return self.shared_rules[rid]["name"], rid

        rid = det_id(self.spec.catalogue_id, "rule", sig[0], clean_desc[:200])
        # Handle unlikely hash collision with distinct text
        suffix = 1
        while rid in self.shared_rules and self.shared_rules[rid]["description"] != clean_desc:
            suffix += 1
            rid = det_id(self.spec.catalogue_id, "rule", sig[0], clean_desc[:200], str(suffix))

        self.shared_rules_by_sig[sig] = rid
        self.shared_rules[rid] = {
            "name": clean_name,
            "id": rid,
            "hidden": False,
            "description": clean_desc,
        }
        return clean_name, rid

    def _make_profile(
        self,
        profile_type_name: str,
        name: str,
        prof_id: str,
        values: dict[str, str],
    ) -> dict[str, Any]:
        pt = self.gs.profile_types[profile_type_name]
        chars = []
        for cname, ctype_id in pt.characteristics.items():
            chars.append(
                {
                    "name": cname,
                    "$text": values.get(cname, "-"),
                    "typeId": ctype_id,
                }
            )
        return {
            "name": normalize_quotes(name).strip(),
            "id": prof_id,
            "hidden": False,
            "typeId": pt.id,
            "typeName": pt.name,
            "characteristics": chars,
        }

    def _make_weapon_profile(
        self, scope_key: str, wg: dict[str, str], idx: int
    ) -> dict[str, Any]:
        wtype = wg.get("type", "").strip().lower()
        is_melee = wtype == "melee" or wg.get("range", "").strip().lower() == "melee"
        wname = normalize_quotes(wg.get("name", "Weapon")).strip()
        dice = wg.get("dice", "").strip()
        if dice:
            wname = f"{wname} ({dice})"
        desc_kw = html_to_inline(wg.get("description", "")) or "-"
        rng = wg.get("range", "").strip()
        if not is_melee and rng and rng.isdigit():
            rng = f'{rng}"'
        elif is_melee:
            rng = "Melee"
        bs_ws = wg.get("BS_WS", "").strip()
        if bs_ws and bs_ws.isdigit():
            bs_ws = f"{bs_ws}+"
        elif not bs_ws:
            bs_ws = "N/A"
        ap = wg.get("AP", "").strip() or "0"
        prof_id = det_id(self.spec.catalogue_id, "wprof", scope_key, wname, str(idx))

        if is_melee:
            return self._make_profile(
                "Melee Weapons",
                wname,
                prof_id,
                {
                    "Range": rng,
                    "A": wg.get("A", "-") or "-",
                    "WS": bs_ws,
                    "S": wg.get("S", "-") or "-",
                    "AP": ap,
                    "D": wg.get("D", "-") or "-",
                    "Keywords": desc_kw,
                },
            )
        return self._make_profile(
            "Ranged Weapons",
            wname,
            prof_id,
            {
                "Range": rng or "-",
                "A": wg.get("A", "-") or "-",
                "BS": bs_ws,
                "S": wg.get("S", "-") or "-",
                "AP": ap,
                "D": wg.get("D", "-") or "-",
                "Keywords": desc_kw,
            },
        )

    # ------------------------------------------------------------------
    # Selecting Datasheets & Detachments for this CatalogueSpec
    # ------------------------------------------------------------------

    def _select_datasheets(self) -> list[dict[str, str]]:
        selected: list[dict[str, str]] = []
        fids = set(self.spec.faction_ids)
        for ds in self.data.ds.datasheets:
            if ds.get("faction_id") not in fids:
                continue
            if ds.get("virtual", "").lower() == "true":
                continue
            if self.spec.is_sm_base:
                # Exclude chapter-specific units from base Space Marines
                if self.data.sm_chapter_of_datasheet(ds["id"]) is not None:
                    continue
            elif self.spec.sm_chapter is not None:
                if self.data.sm_chapter_of_datasheet(ds["id"]) != self.spec.sm_chapter:
                    continue
            selected.append(ds)

        selected.sort(key=lambda r: (normalize_key(r.get("name", "")), r["id"]))
        return selected

    def _select_detachments(self) -> list[dict[str, str]]:
        # Library catalogues and SM chapter catalogues inherit detachments from
        # their parent (Imperium - Space Marines holds all 35 SM detachments
        # with chapter visibility & DP modifiers).
        if self.spec.library or self.spec.sm_chapter is not None:
            return []
        selected: list[dict[str, str]] = []
        for fid in self.spec.faction_ids:
            for det in self.data.detachments_by_faction.get(fid, []):
                if det.get("type", "").strip().lower() == "boarding actions":
                    continue
                selected.append(det)
        selected.sort(key=lambda r: (normalize_key(r.get("name", "")), r["id"]))
        return selected

    # ------------------------------------------------------------------
    # Building Detachments & Enhancements
    # ------------------------------------------------------------------

    def _build_detachment_structures(
        self, detachments: list[dict[str, str]]
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Build Detachment sharedSE, Detachment sharedSEG, and Enhancements sharedSEG."""
        crusade_id = self.gs.force_entry_ids.get("Crusade Force", "cac3-71d1-ea4b-795d")
        incursion_id = self.gs.battle_size_ids.get("incursion", "d62d-db22-4893-4bc0")
        three_dp_cat_name, three_dp_cat_id = self._ensure_category("3DP Detachment")
        config_cat_name, config_cat_id = self._ensure_category("Configuration")

        det_se: dict[str, Any] = {
            "name": "Detachment",
            "id": self.detachment_se_id,
            "hidden": False,
            "import": False,
            "type": "upgrade",
            "categoryLinks": [
                {
                    "name": config_cat_name,
                    "id": det_id(self.detachment_se_id, "cat", config_cat_id),
                    "primary": True,
                    "targetId": config_cat_id,
                }
            ],
            "constraints": [
                {
                    "id": det_id(self.detachment_se_id, "c-min"),
                    "field": "selections",
                    "includeChildForces": True,
                    "includeChildSelections": True,
                    "scope": "roster",
                    "shared": True,
                    "type": "min",
                    "value": 1,
                },
                {
                    "id": det_id(self.detachment_se_id, "c-max"),
                    "field": "selections",
                    "includeChildForces": True,
                    "includeChildSelections": True,
                    "scope": "roster",
                    "shared": True,
                    "type": "max",
                    "value": 1,
                },
            ],
            "entryLinks": [
                {
                    "name": "Detachment",
                    "id": det_id(self.detachment_se_id, "link-grp"),
                    "hidden": False,
                    "import": True,
                    "targetId": self.detachment_grp_id,
                    "type": "selectionEntryGroup",
                }
            ],
            "modifiers": [
                {
                    "field": "hidden",
                    "type": "set",
                    "value": True,
                    "conditions": [
                        {
                            "childId": crusade_id,
                            "field": "selections",
                            "includeChildForces": False,
                            "includeChildSelections": False,
                            "scope": "force",
                            "shared": True,
                            "type": "instanceOf",
                            "value": 1,
                        }
                    ],
                }
            ],
        }

        det_entries: list[dict[str, Any]] = []
        enh_subgroups: list[dict[str, Any]] = []

        for det in detachments:
            det_id_waha = det["id"]
            det_name = normalize_quotes(det["name"]).strip()
            det_bs_id = det_id(self.spec.catalogue_id, "detachment", det_id_waha)
            self.detachment_bs_id_by_norm[normalize_key(det_name)] = det_bs_id

            # Detachment Points (plus Space Marine chapter visibility & DP override modifiers)
            dp_val = int(det["dp"]) if det.get("dp", "").isdigit() else 0
            det_modifiers: list[dict[str, Any]] = []
            dp_cost_id = self.gs.cost_type_by_name.get("Detachment Points")

            if self.spec.is_sm_base:
                chapter_owner = self.data.sm_chapter_of_detachment(det)
                if chapter_owner:
                    ch_cat_id = self.sm_chapter_cat_ids.get(normalize_key(chapter_owner))
                    if ch_cat_id:
                        det_modifiers.append(
                            {
                                "field": "hidden",
                                "type": "set",
                                "value": True,
                                "conditions": [
                                    {
                                        "childId": ch_cat_id,
                                        "childName": f"Imperium - Adeptus Astartes - {chapter_owner}",
                                        "field": "selections",
                                        "includeChildSelections": False,
                                        "scope": "primary-catalogue",
                                        "shared": True,
                                        "type": "notInstanceOf",
                                        "value": 1,
                                    }
                                ],
                            }
                        )
                overrides = self.data.chapter_dp_by_det.get(det_id_waha, {})
                if dp_cost_id and overrides:
                    for ch_norm, ch_dp in sorted(overrides.items()):
                        ch_cat_id = self.sm_chapter_cat_ids.get(ch_norm)
                        if ch_cat_id:
                            det_modifiers.append(
                                {
                                    "field": dp_cost_id,
                                    "type": "set",
                                    "value": ch_dp,
                                    "conditions": [
                                        {
                                            "childId": ch_cat_id,
                                            "field": "selections",
                                            "includeChildSelections": False,
                                            "scope": "primary-catalogue",
                                            "shared": True,
                                            "type": "instanceOf",
                                            "value": 1,
                                        }
                                    ],
                                }
                            )

            cat_links: list[dict[str, Any]] = []
            fd_raw = det.get("force_disposition", "")
            for fd in [x.strip() for x in fd_raw.split(",") if x.strip()]:
                if fd in FORCE_DISPOSITION_NAMES:
                    cname, cid = self._ensure_category(fd)
                    cat_links.append(
                        {
                            "name": cname,
                            "id": det_id(det_bs_id, "cat", cid),
                            "hidden": False,
                            "primary": False,
                            "targetId": cid,
                        }
                    )
            if dp_val >= 3:
                cat_links.append(
                    {
                        "name": three_dp_cat_name,
                        "id": det_id(det_bs_id, "cat", three_dp_cat_id),
                        "hidden": False,
                        "primary": False,
                        "targetId": three_dp_cat_id,
                    }
                )

            # Detachment rules & stratagems as Ability profiles
            det_profiles: list[dict[str, Any]] = []
            for idx, ab in enumerate(self.data.det_abilities_by_det.get(det_id_waha, [])):
                ab_name = normalize_quotes(ab.get("name", "Detachment Rule")).strip()
                ab_desc = html_to_text(ab.get("description", ""))
                det_profiles.append(
                    self._make_profile(
                        "Abilities",
                        ab_name,
                        det_id(det_bs_id, "ab", ab.get("id", str(idx))),
                        {"Description": ab_desc or "-"},
                    )
                )

            for idx, st in enumerate(self.data.stratagems_by_det.get(det_id_waha, [])):
                st_name = normalize_quotes(st.get("name", "Stratagem")).strip()
                cp = st.get("cp_cost", "").strip()
                cp_tag = f" ({cp}CP)" if cp else ""
                st_type = html_to_inline(st.get("type", ""))
                st_turn = html_to_inline(st.get("turn", ""))
                st_phase = html_to_inline(st.get("phase", ""))
                meta = " | ".join(x for x in (st_type, st_turn, st_phase) if x)
                st_desc = html_to_text(st.get("description", ""))
                full_desc = f"[{meta}]\n{st_desc}" if meta else st_desc
                det_profiles.append(
                    self._make_profile(
                        "Abilities",
                        f"Stratagem: {st_name}{cp_tag}",
                        det_id(det_bs_id, "strat", st.get("id", str(idx))),
                        {"Description": full_desc or "-"},
                    )
                )

            det_entry: dict[str, Any] = {
                "name": det_name,
                "id": det_bs_id,
                "hidden": False,
                "import": True,
                "type": "upgrade",
                "constraints": [
                    {
                        "id": det_id(det_bs_id, "c-max"),
                        "field": "selections",
                        "includeChildSelections": False,
                        "scope": "parent",
                        "shared": True,
                        "type": "max",
                        "value": 1,
                    }
                ],
                "costs": self.gs.make_costs(pts=0, dp=dp_val),
            }
            if cat_links:
                det_entry["categoryLinks"] = cat_links
            if det_modifiers:
                det_entry["modifiers"] = det_modifiers
            if det_profiles:
                det_entry["profiles"] = det_profiles
            # Attach structured ally points-cap metadata in comment if this detachment unlocks gated units
            gate_caps = [
                g
                for g in self.active_gates
                if normalize_key(g.detachment_name) == normalize_key(det_name)
                and g.pts_caps is not None
            ]
            if gate_caps:
                det_entry["comment"] = "; ".join(
                    f"ALLY_CAP:{g.faction_keyword}:{g.pts_caps[0]}/{g.pts_caps[1]}/{g.pts_caps[2]}"
                    for g in gate_caps
                    if g.pts_caps
                )
            det_entries.append(det_entry)
            self.stats.detachments += 1

            # Build Enhancements subgroup for this Detachment
            det_enhs = self.data.enhancements_by_det.get(det_id_waha, [])
            if det_enhs:
                enh_entries: list[dict[str, Any]] = []
                for enh in sorted(det_enhs, key=lambda r: (normalize_key(r.get("name", "")), r["id"])):
                    enh_id_waha = enh["id"]
                    enh_name = normalize_quotes(enh.get("name", "Enhancement")).strip()
                    enh_bs_id = det_id(self.spec.catalogue_id, "enh", enh_id_waha)
                    enh_cost = int(enh["cost"]) if enh.get("cost", "").strip().isdigit() else 0
                    enh_desc = html_to_text(enh.get("description", ""))
                    sup_txt = html_to_text(enh.get("support_leader", ""))
                    if sup_txt:
                        enh_desc = f"{enh_desc}\n\n{sup_txt}".strip()

                    enh_profiles = [
                        self._make_profile(
                            "Abilities",
                            enh_name,
                            det_id(enh_bs_id, "prof"),
                            {"Description": enh_desc or "-"},
                        )
                    ]
                    for widx, ew in enumerate(self.data.enh_wargear_by_enh.get(enh_id_waha, [])):
                        enh_profiles.append(self._make_weapon_profile(enh_bs_id, ew, widx))

                    enh_entry: dict[str, Any] = {
                        "name": enh_name,
                        "id": enh_bs_id,
                        "hidden": False,
                        "import": True,
                        "type": "upgrade",
                        "constraints": [
                            {
                                "id": det_id(enh_bs_id, "c-max"),
                                "field": "selections",
                                "includeChildForces": False,
                                "includeChildSelections": True,
                                "scope": "roster",
                                "shared": True,
                                "type": "max",
                                "value": 1,
                            }
                        ],
                        "costs": self.gs.make_costs(pts=enh_cost, enhancements=1),
                        "profiles": enh_profiles,
                    }
                    if enh.get("upgrade", "").strip().lower() == "true":
                        enh_entry["comment"] = "UNIT_UPGRADE"
                    enh_entries.append(enh_entry)
                    self.stats.enhancements += 1

                sub_id = det_id(self.spec.catalogue_id, "enh-grp", det_id_waha)
                enh_subgroups.append(
                    {
                        "name": f"{det_name} Enhancements",
                        "id": sub_id,
                        "hidden": False,
                        "constraints": [
                            {
                                "id": det_id(sub_id, "c-max"),
                                "field": "selections",
                                "includeChildForces": False,
                                "includeChildSelections": False,
                                "scope": "parent",
                                "shared": True,
                                "type": "max",
                                "value": 1,
                            }
                        ],
                        "modifiers": [
                            {
                                "field": "hidden",
                                "type": "set",
                                "value": True,
                                "conditionGroups": [
                                    {
                                        "type": "and",
                                        "conditions": [
                                            {
                                                "childId": crusade_id,
                                                "field": "forces",
                                                "includeChildForces": True,
                                                "includeChildSelections": True,
                                                "scope": "roster",
                                                "shared": True,
                                                "type": "lessThan",
                                                "value": 1,
                                            },
                                            {
                                                "childId": det_bs_id,
                                                "field": "selections",
                                                "includeChildForces": True,
                                                "includeChildSelections": True,
                                                "scope": "roster",
                                                "shared": True,
                                                "type": "lessThan",
                                                "value": 1,
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                        "selectionEntries": enh_entries,
                    }
                )

        det_grp_max_id = det_id(self.detachment_grp_id, "c-max")
        det_grp: dict[str, Any] = {
            "name": "Detachment",
            "id": self.detachment_grp_id,
            "defaultSelectionEntryId": "none",
            "hidden": False,
            "constraints": [
                {
                    "id": det_id(self.detachment_grp_id, "c-min"),
                    "field": "selections",
                    "scope": "parent",
                    "shared": True,
                    "type": "min",
                    "value": 1,
                },
                {
                    "id": det_grp_max_id,
                    "field": "selections",
                    "includeChildSelections": False,
                    "scope": "parent",
                    "shared": True,
                    "type": "max",
                    "value": -1,
                },
            ],
            "modifiers": [
                {
                    "field": det_grp_max_id,
                    "type": "set",
                    "value": 1,
                    "conditionGroups": [
                        {
                            "type": "and",
                            "conditions": [
                                {
                                    "childId": incursion_id,
                                    "childName": "1. Incursion (1000 Point limit)",
                                    "field": "selections",
                                    "includeChildSelections": True,
                                    "scope": "force",
                                    "shared": True,
                                    "type": "atLeast",
                                    "value": 1,
                                },
                                {
                                    "childId": three_dp_cat_id,
                                    "childName": "3DP Detachment",
                                    "field": "selections",
                                    "includeChildSelections": True,
                                    "scope": "parent",
                                    "shared": True,
                                    "type": "atLeast",
                                    "value": 1,
                                },
                            ],
                        }
                    ],
                }
            ],
            "selectionEntries": det_entries,
        }

        enh_grp: dict[str, Any] = {
            "name": "Enhancements",
            "id": self.enhancements_grp_id,
            "collapsible": True,
            "hidden": False,
            "constraints": [
                {
                    "id": det_id(self.enhancements_grp_id, "c-max"),
                    "field": "selections",
                    "includeChildSelections": True,
                    "scope": "self",
                    "shared": True,
                    "type": "max",
                    "value": 1,
                }
            ],
            "selectionEntryGroups": enh_subgroups,
        }

        return det_se, det_grp, enh_grp

    def _build_warlord_se(self) -> dict[str, Any]:
        warlord_name, warlord_cat_id = self._ensure_category("Warlord")
        char_name, char_cat_id = self._ensure_category("Character")
        return {
            "name": "Warlord",
            "id": self.warlord_se_id,
            "hidden": False,
            "import": True,
            "type": "upgrade",
            "categoryLinks": [
                {
                    "name": warlord_name,
                    "id": det_id(self.warlord_se_id, "cat", warlord_cat_id),
                    "primary": False,
                    "targetId": warlord_cat_id,
                }
            ],
            "constraints": [
                {
                    "id": det_id(self.warlord_se_id, "c-max"),
                    "field": "selections",
                    "scope": "parent",
                    "shared": True,
                    "type": "max",
                    "value": 1,
                }
            ],
            "modifiers": [
                {
                    "field": "hidden",
                    "type": "set",
                    "value": True,
                    "conditions": [
                        {
                            "childId": char_cat_id,
                            "childName": char_name,
                            "field": "selections",
                            "scope": "root-entry",
                            "shared": True,
                            "type": "notInstanceOf",
                            "value": 1,
                        }
                    ],
                }
            ],
        }

    # ------------------------------------------------------------------
    # Building a Datasheet SelectionEntry
    # ------------------------------------------------------------------

    def _match_wargear_rows(
        self, weapon_name: str, wg_rows: list[dict[str, str]]
    ) -> list[dict[str, str]]:
        """Find all weapon profile rows matching a weapon name (including multi-profile 'X - Y')."""
        wn = normalize_key(weapon_name)
        if not wn:
            return []
        exact = [r for r in wg_rows if normalize_key(r.get("name", "")) == wn]
        if exact:
            return exact
        # Multi-profile weapons like "Kombi-rokkit - Busta Rokkit" or "Plasma pistol - standard"
        prefix_matches = [
            r
            for r in wg_rows
            if normalize_key(r.get("name", "")).startswith(f"{wn} -")
            or normalize_key(r.get("name", "")).startswith(f"{wn} –")
            or normalize_key(r.get("name", "")).startswith(f"{wn}:")
        ]
        if prefix_matches:
            return prefix_matches
        # Singular/plural fuzzy match
        wn_sing = wn.rstrip("s")
        if len(wn_sing) >= 4:
            sing_matches = [
                r
                for r in wg_rows
                if normalize_key(r.get("name", "")).rstrip("s") == wn_sing
                or normalize_key(r.get("name", "")).startswith(f"{wn_sing} -")
            ]
            if sing_matches:
                return sing_matches
        return []

    def _weapon_cost(self, weapon_names: tuple[str, ...], cost_plan: UnitCostPlan) -> int:
        total = 0
        for w in weapon_names:
            wn = normalize_key(w)
            if wn in cost_plan.wargear_costs:
                total += cost_plan.wargear_costs[wn]
            else:
                # Singular/plural fallback
                wn_s = wn.rstrip("s")
                for k, v in cost_plan.wargear_costs.items():
                    if k.rstrip("s") == wn_s:
                        total += v
                        break
        return total

    def _build_wargear_groups(
        self,
        unit_bs_id: str,
        options: list[ParsedWargearOption],
        wg_rows: list[dict[str, str]],
        cost_plan: UnitCostPlan,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[int], list[str]]:
        """Convert parsed wargear options into BSData selectionEntryGroups/selectionEntries.

        Returns (groups, standalone_entries, claimed_wargear_indices, fallback_notes).
        """
        groups: list[dict[str, Any]] = []
        entries: list[dict[str, Any]] = []
        claimed_indices: set[int] = set()
        notes: list[str] = []

        # Index wg_rows with their list indices so we can track which weapons belong to swaps
        indexed_wg = list(enumerate(wg_rows))

        def profiles_for_weapons(scope_key: str, names: tuple[str, ...]) -> list[dict[str, Any]]:
            profs: list[dict[str, Any]] = []
            seen_idx: set[int] = set()
            for wn in names:
                matched = self._match_wargear_rows(wn, wg_rows)
                for mrow in matched:
                    for orig_i, r in indexed_wg:
                        if r is mrow and orig_i not in seen_idx:
                            seen_idx.add(orig_i)
                            claimed_indices.add(orig_i)
                            profs.append(self._make_weapon_profile(scope_key, r, orig_i))
                            break
            return profs

        for opt_idx, opt in enumerate(options):
            if opt.kind == "note":
                notes.append(opt.raw_text)
                self.stats.wargear_notes += 1
                continue

            opt_key = f"{unit_bs_id}|opt|{opt_idx}"

            # Single-model exclusive replacement: radio group (min 1, max 1, default = original)
            if opt.kind in ("replace_choice", "replace_single") and opt.scope == "single" and opt.replaced_weapons:
                grp_id = det_id(opt_key, "grp")
                orig_label = " & ".join(opt.replaced_weapons)
                orig_id = det_id(opt_key, "orig", orig_label)
                orig_profs = profiles_for_weapons(orig_id, opt.replaced_weapons)
                orig_cost = self._weapon_cost(opt.replaced_weapons, cost_plan)

                sub_entries: list[dict[str, Any]] = []
                default_se: dict[str, Any] = {
                    "name": orig_label,
                    "id": orig_id,
                    "hidden": False,
                    "import": True,
                    "type": "upgrade",
                    "costs": self.gs.make_costs(pts=orig_cost),
                }
                if orig_profs:
                    default_se["profiles"] = orig_profs
                sub_entries.append(default_se)

                for c_idx, ch in enumerate(opt.choices):
                    ch_label = " & ".join(ch.weapon_names) or ch.raw
                    ch_id = det_id(opt_key, "ch", str(c_idx), ch_label)
                    ch_profs = profiles_for_weapons(ch_id, ch.weapon_names)
                    ch_cost = self._weapon_cost(ch.weapon_names, cost_plan)
                    ch_se: dict[str, Any] = {
                        "name": ch_label,
                        "id": ch_id,
                        "hidden": False,
                        "import": True,
                        "type": "upgrade",
                        "costs": self.gs.make_costs(pts=ch_cost),
                    }
                    if ch_profs:
                        ch_se["profiles"] = ch_profs
                    sub_entries.append(ch_se)

                groups.append(
                    {
                        "name": f"{opt.target_model}: {orig_label}",
                        "id": grp_id,
                        "defaultSelectionEntryId": orig_id,
                        "hidden": False,
                        "comment": opt.raw_text,
                        "constraints": [
                            {
                                "id": det_id(grp_id, "c-min"),
                                "field": "selections",
                                "scope": "parent",
                                "shared": True,
                                "type": "min",
                                "value": 1,
                            },
                            {
                                "id": det_id(grp_id, "c-max"),
                                "field": "selections",
                                "scope": "parent",
                                "shared": True,
                                "type": "max",
                                "value": 1,
                            },
                        ],
                        "selectionEntries": sub_entries,
                    }
                )
                self.stats.wargear_groups += 1
                continue

            # Equip choice (min 0, max 1 or max_count)
            if opt.kind == "equip_choice":
                grp_id = det_id(opt_key, "eqgrp")
                sub_entries = []
                for c_idx, ch in enumerate(opt.choices):
                    ch_label = " & ".join(ch.weapon_names) or ch.raw
                    ch_id = det_id(opt_key, "eqch", str(c_idx), ch_label)
                    ch_profs = profiles_for_weapons(ch_id, ch.weapon_names)
                    ch_cost = self._weapon_cost(ch.weapon_names, cost_plan)
                    ch_se = {
                        "name": ch_label,
                        "id": ch_id,
                        "hidden": False,
                        "import": True,
                        "type": "upgrade",
                        "costs": self.gs.make_costs(pts=ch_cost),
                    }
                    if ch_profs:
                        ch_se["profiles"] = ch_profs
                    sub_entries.append(ch_se)

                grp_dict: dict[str, Any] = {
                    "name": f"Optional Wargear ({opt.target_model})",
                    "id": grp_id,
                    "hidden": False,
                    "comment": opt.raw_text,
                    "selectionEntries": sub_entries,
                }
                if opt.max_count is not None and opt.scope != "ratio":
                    grp_dict["constraints"] = [
                        {
                            "id": det_id(grp_id, "c-max"),
                            "field": "selections",
                            "scope": "parent",
                            "shared": True,
                            "type": "max",
                            "value": opt.max_count,
                        }
                    ]
                groups.append(grp_dict)
                self.stats.wargear_groups += 1
                continue

            # Single optional equip OR multi-model replacement (ratio / any / up_to / all)
            # Represent as optional selectable upgrades with accurate per-weapon costs & profiles
            if len(opt.choices) == 1:
                ch = opt.choices[0]
                ch_label = " & ".join(ch.weapon_names) or ch.raw
                se_id = det_id(opt_key, "optse", ch_label)
                ch_profs = profiles_for_weapons(se_id, ch.weapon_names)
                ch_cost = self._weapon_cost(ch.weapon_names, cost_plan)
                se_dict: dict[str, Any] = {
                    "name": ch_label,
                    "id": se_id,
                    "hidden": False,
                    "import": True,
                    "type": "upgrade",
                    "comment": opt.raw_text,
                    "costs": self.gs.make_costs(pts=ch_cost),
                }
                # Ratio options scale with unit size: their max_count is the
                # per-N-models allowance, not an absolute cap, so they get no
                # flat max constraint (same as ratio multi-choice groups).
                if opt.scope == "single" or (opt.max_count == 1 and opt.scope != "ratio"):
                    se_dict["constraints"] = [
                        {
                            "id": det_id(se_id, "c-max"),
                            "field": "selections",
                            "scope": "parent",
                            "shared": True,
                            "type": "max",
                            "value": 1,
                        }
                    ]
                elif opt.scope == "up_to" and opt.max_count is not None:
                    se_dict["constraints"] = [
                        {
                            "id": det_id(se_id, "c-max"),
                            "field": "selections",
                            "scope": "parent",
                            "shared": True,
                            "type": "max",
                            "value": opt.max_count,
                        }
                    ]
                if ch_profs:
                    se_dict["profiles"] = ch_profs
                entries.append(se_dict)
                self.stats.wargear_groups += 1
            else:
                grp_id = det_id(opt_key, "multigrp")
                sub_entries = []
                for c_idx, ch in enumerate(opt.choices):
                    ch_label = " & ".join(ch.weapon_names) or ch.raw
                    ch_id = det_id(opt_key, "mch", str(c_idx), ch_label)
                    ch_profs = profiles_for_weapons(ch_id, ch.weapon_names)
                    ch_cost = self._weapon_cost(ch.weapon_names, cost_plan)
                    ch_se = {
                        "name": ch_label,
                        "id": ch_id,
                        "hidden": False,
                        "import": True,
                        "type": "upgrade",
                        "costs": self.gs.make_costs(pts=ch_cost),
                    }
                    if ch_profs:
                        ch_se["profiles"] = ch_profs
                    sub_entries.append(ch_se)
                orig_label = " & ".join(opt.replaced_weapons) or "Wargear"
                groups.append(
                    {
                        "name": f"{opt.target_model}: {orig_label} Options",
                        "id": grp_id,
                        "hidden": False,
                        "comment": opt.raw_text,
                        "selectionEntries": sub_entries,
                    }
                )
                self.stats.wargear_groups += 1

        return groups, entries, claimed_indices, notes

    def _build_datasheet_entry(
        self, ds: dict[str, str], unit_id_by_ds: dict[str, str]
    ) -> dict[str, Any]:
        ds_id = ds["id"]
        is_legends = self.data.is_legends(ds)
        is_stub = self.data.is_stub(ds)
        raw_name = normalize_quotes(ds["name"]).strip()
        unit_name = f"{raw_name} [Legends]" if is_legends and "[Legends]" not in raw_name else raw_name
        unit_bs_id = unit_id_by_ds[ds_id]

        if is_legends:
            self.stats.legends_units += 1
        if is_stub:
            self.stats.stub_units += 1

        # 1. Costs & Unit Composition
        cost_rows = self.data.costs_by_ds.get(ds_id, [])
        cost_plan = parse_model_costs(cost_rows)
        comp_slots = parse_unit_composition(self.data.comp_by_ds.get(ds_id, []))
        total_max_models = sum(s.max_models for s in comp_slots) if comp_slots else 1
        entry_type = "model" if total_max_models == 1 and len(cost_plan.size_tiers) <= 1 else "unit"

        # 2. Keywords -> CategoryLinks + Unit-specific category (for Leader associations)
        kw_rows = self.data.keywords_by_ds.get(ds_id, [])
        non_faction_cats: list[tuple[str, str]] = []
        faction_cats: list[tuple[str, str]] = []
        seen_cat_ids: set[str] = set()

        # Add role-derived keywords if missing
        role = ds.get("role", "").strip()
        role_tokens = []
        if role:
            if "Epic Hero" in role:
                role_tokens.append("Epic Hero")
            if "Character" in role:
                role_tokens.append("Character")
            if "Battleline" in role:
                role_tokens.append("Battleline")
            if "Dedicated Transport" in role:
                role_tokens.append("Dedicated Transport")
            if "Fortification" in role:
                role_tokens.append("Fortification")

        for tok in role_tokens:
            cname, cid = self._ensure_category(tok, is_faction=False)
            if cid not in seen_cat_ids:
                seen_cat_ids.add(cid)
                non_faction_cats.append((cname, cid))

        for kr in kw_rows:
            kval = kr.get("keyword", "").strip()
            if not kval:
                continue
            is_fac = kr.get("is_faction_keyword", "").lower() == "true"
            cname, cid = self._ensure_category(kval, is_faction=is_fac)
            if cid not in seen_cat_ids:
                seen_cat_ids.add(cid)
                if is_fac:
                    faction_cats.append((cname, cid))
                else:
                    non_faction_cats.append((cname, cid))

        if ds.get("is_support", "").lower() == "true":
            cname, cid = self._ensure_category("Support", is_faction=False)
            if cid not in seen_cat_ids:
                seen_cat_ids.add(cid)
                non_faction_cats.append((cname, cid))

        if is_stub:
            cname, cid = self._ensure_category("Allied Stub", is_faction=False)
            if cid not in seen_cat_ids:
                seen_cat_ids.add(cid)
                non_faction_cats.append((cname, cid))

        if not faction_cats and self.spec.default_faction_keyword:
            cname, cid = self._ensure_category(self.spec.default_faction_keyword, is_faction=True)
            if cid not in seen_cat_ids:
                seen_cat_ids.add(cid)
                faction_cats.append((cname, cid))

        # Ensure unit has its own keyword category so Leaders can target it via associations
        unit_cat_name, unit_cat_id = self._ensure_category(raw_name, is_faction=False)
        if unit_cat_id not in seen_cat_ids:
            seen_cat_ids.add(unit_cat_id)
            non_faction_cats.append((unit_cat_name, unit_cat_id))

        # Choose Primary category according to Army Roster priority
        non_fac_by_norm = {normalize_key(n): (n, cid) for n, cid in non_faction_cats}
        primary_cat_id: str | None = None
        for prio in PRIMARY_CATEGORY_PRIORITY:
            if normalize_key(prio) in non_fac_by_norm:
                primary_cat_id = non_fac_by_norm[normalize_key(prio)][1]
                break
        if primary_cat_id is None:
            uname, uid = self._ensure_category("Unit", is_faction=False)
            if uid not in seen_cat_ids:
                seen_cat_ids.add(uid)
                non_faction_cats.append((uname, uid))
            primary_cat_id = uid

        cat_links: list[dict[str, Any]] = []
        for cname, cid in non_faction_cats + faction_cats:
            cat_links.append(
                {
                    "name": cname,
                    "id": det_id(unit_bs_id, "cat", cid),
                    "primary": cid == primary_cat_id,
                    "targetId": cid,
                }
            )

        is_epic_hero = normalize_key("Epic Hero") in non_fac_by_norm
        is_character = normalize_key("Character") in non_fac_by_norm
        is_battleline = normalize_key("Battleline") in non_fac_by_norm
        is_ded_transport = normalize_key("Dedicated Transport") in non_fac_by_norm

        # 3. Constraints & Modifiers (Rule of 3 / Battleline 6 / Epic Hero 1 + 11e Tiered Costs + Legends)
        constraints: list[dict[str, Any]] = []
        modifiers: list[dict[str, Any]] = []

        max_copies_id = det_id(unit_bs_id, "c-max-copies")
        if is_epic_hero:
            max_copies = 1
        elif is_battleline or is_ded_transport:
            max_copies = 6
        else:
            max_copies = 3

        constraints.append(
            {
                "id": max_copies_id,
                "field": "selections",
                "includeChildSelections": True,
                "scope": "force",
                "shared": True,
                "type": "max",
                "value": max_copies,
            }
        )

        # Incursion limit (1000 pts): max 2 standard / max 4 battleline or dedicated transport
        incursion_id = self.gs.battle_size_ids.get("incursion")
        if incursion_id and not is_epic_hero:
            incursion_max = 4 if (is_battleline or is_ded_transport) else 2
            modifiers.append(
                {
                    "field": max_copies_id,
                    "type": "set",
                    "value": incursion_max,
                    "conditions": [
                        {
                            "childId": incursion_id,
                            "childName": "1. Incursion (1000 Point limit)",
                            "field": "selections",
                            "includeChildSelections": True,
                            "scope": "roster",
                            "shared": True,
                            "type": "atLeast",
                            "value": 1,
                        }
                    ],
                }
            )

        # Max 1 Enhancement per attached unit
        enh_cost_id = self.gs.cost_type_by_name.get("Enhancements")
        if enh_cost_id:
            constraints.append(
                {
                    "id": det_id(unit_bs_id, "c-max-enh"),
                    "childId": "any",
                    "field": enh_cost_id,
                    "includeChildForces": False,
                    "includeChildSelections": True,
                    "message": "An Attached Unit can only take 1 Enhancement.",
                    "scope": "root-entry",
                    "shared": True,
                    "traverseAssociationGroup": True,
                    "type": "max",
                    "value": 1,
                }
            )

        # 11e Tiered Copy Surcharges (e.g. 2nd+, 3rd+, 4th+ unit costs more pts)
        pts_cost_id = self.gs.cost_type_by_name["pts"]
        if cost_plan.copy_surcharges:
            self.stats.tiered_cost_units += 1
        for surcharge in cost_plan.copy_surcharges:
            if surcharge.uniform_delta is not None:
                modifiers.append(
                    {
                        "field": pts_cost_id,
                        "type": "increment",
                        "value": surcharge.uniform_delta,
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
                                        "value": surcharge.copies_before,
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
                                                "childId": unit_bs_id,
                                                "childName": unit_name,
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
                )

        # Legends hiding unless "Show Legends" is enabled
        if is_legends:
            show_legends_id = self.gs.shared_se_by_name.get("Show Legends")
            if show_legends_id:
                modifiers.append(
                    {
                        "field": "hidden",
                        "type": "set",
                        "value": True,
                        "conditions": [
                            {
                                "childId": show_legends_id,
                                "childName": "Show Legends",
                                "field": "selections",
                                "includeChildSelections": True,
                                "scope": "roster",
                                "shared": True,
                                "type": "lessThan",
                                "value": 1,
                            }
                        ],
                    }
                )

        # Detachment-gated units (e.g. Death Guard Plague Legions -> Tallyband Summoners)
        raw_fkw_norms = {
            normalize_key(kr.get("keyword", ""))
            for kr in kw_rows
            if kr.get("is_faction_keyword", "").lower() == "true" and kr.get("keyword", "").strip()
        }
        matched_gates: list[DetachmentUnitGate] = []
        if not self.spec.library:
            for gate in self.active_gates:
                if normalize_key(gate.faction_keyword) not in raw_fkw_norms:
                    continue
                if (
                    gate.exclude_faction_keyword
                    and normalize_key(gate.exclude_faction_keyword) in raw_fkw_norms
                ):
                    continue
                det_bs_id = self.detachment_bs_id_by_norm.get(
                    normalize_key(gate.detachment_name)
                )
                if not det_bs_id:
                    continue
                matched_gates.append(gate)
                modifiers.append(
                    {
                        "field": "hidden",
                        "type": "set",
                        "value": True,
                        "conditions": [
                            {
                                "childId": det_bs_id,
                                "childName": gate.detachment_name,
                                "field": "selections",
                                "includeChildSelections": True,
                                "scope": "roster",
                                "shared": True,
                                "type": "lessThan",
                                "value": 1,
                            }
                        ],
                    }
                )

        # 4. Profiles (Unit statlines, Transport, Damaged, Psychic, Abilities)
        profiles: list[dict[str, Any]] = []
        model_rows = sorted(
            self.data.models_by_ds.get(ds_id, []),
            key=lambda r: int(r["line"]) if r.get("line", "").isdigit() else 999,
        )
        for m_idx, mr in enumerate(model_rows):
            mname = normalize_quotes(mr.get("name", raw_name)).strip() or raw_name
            inv_sv = mr.get("inv_sv", "").strip()
            if inv_sv and inv_sv != "-":
                inv_sv = f"{inv_sv}+" if inv_sv.isdigit() else inv_sv
            else:
                inv_sv = "-"
            profiles.append(
                self._make_profile(
                    "Unit",
                    mname,
                    det_id(unit_bs_id, "uprof", str(m_idx), mname),
                    {
                        "M": mr.get("M", "-") or "-",
                        "T": mr.get("T", "-") or "-",
                        "Sv": mr.get("Sv", "-") or "-",
                        "W": mr.get("W", "-") or "-",
                        "LD": mr.get("Ld", "-") or "-",
                        "OC": mr.get("OC", "-") or "-",
                        "InSv": inv_sv,
                    },
                )
            )
            inv_descr = html_to_text(mr.get("inv_sv_descr", ""))
            if inv_descr:
                profiles.append(
                    self._make_profile(
                        "Abilities",
                        f"Invulnerable Save ({mname})",
                        det_id(unit_bs_id, "invdescr", str(m_idx)),
                        {"Description": inv_descr},
                    )
                )

        # Transport capacity profile
        transport_txt = html_to_text(ds.get("transport", ""))
        if transport_txt:
            profiles.append(
                self._make_profile(
                    "Transport",
                    f"{raw_name} Transport",
                    det_id(unit_bs_id, "transport"),
                    {"Capacity": transport_txt},
                )
            )

        # Damaged profile
        dmg_w = ds.get("damaged_w", "").strip()
        dmg_desc = html_to_text(ds.get("damaged_description", ""))
        if dmg_w or dmg_desc:
            dmg_title = f"Damaged: {dmg_w} wounds remaining" if dmg_w else "Damaged"
            profiles.append(
                self._make_profile(
                    "Abilities",
                    dmg_title,
                    det_id(unit_bs_id, "damaged"),
                    {"Description": dmg_desc or "-"},
                )
            )

        # 5. Abilities -> infoLinks (Core / Faction / Datasheet) & inline Profiles (Psychic / Wargear / Primarch / Special)
        info_links: list[dict[str, Any]] = []
        seen_info_targets: set[tuple[str, str]] = set()
        ab_rows = sorted(
            self.data.abilities_by_ds.get(ds_id, []),
            key=lambda r: int(r["line"]) if r.get("line", "").isdigit() else 999,
        )
        for ab_idx, ar in enumerate(ab_rows):
            ab_type = ar.get("type", "").strip()
            ab_ref = self.data.abilities_by_id.get(ar.get("ability_id", ""), {})
            ab_name = ar.get("name") or ab_ref.get("name", "")
            ab_desc = ar.get("description") or ab_ref.get("description", "")
            param = ar.get("parameter", "").strip()
            full_name = f"{ab_name} {param}".strip() if param and param not in ab_name else ab_name
            full_name = normalize_quotes(full_name).strip()
            if not full_name:
                continue

            if ab_type == "Psychic":
                profiles.append(
                    self._make_profile(
                        "Psychic Abilities",
                        full_name,
                        det_id(unit_bs_id, "psy", str(ab_idx), full_name),
                        {"Descriptions": html_to_text(ab_desc) or "-"},
                    )
                )
            elif ab_type in ("Wargear", "Wargear profile", "Primarch") or ab_type.startswith(
                ("Special", "Fortification")
            ):
                profiles.append(
                    self._make_profile(
                        "Abilities",
                        full_name,
                        det_id(unit_bs_id, "abprof", str(ab_idx), full_name),
                        {"Description": html_to_text(ab_desc) or "-"},
                    )
                )
            else:
                prefer_gs = ab_type == "Core"
                rname, rid = self._ensure_shared_rule(full_name, ab_desc, prefer_gs=prefer_gs)
                sig_il = (rname, rid)
                if sig_il not in seen_info_targets:
                    seen_info_targets.add(sig_il)
                    info_links.append(
                        {
                            "name": rname,
                            "id": det_id(unit_bs_id, "il", str(ab_idx), rid),
                            "hidden": False,
                            "targetId": rid,
                            "type": "rule",
                        }
                    )

        # 6. Leader / Support Associations
        associations: list[dict[str, Any]] = []
        attached_ids = self.data.leaders_by_leader.get(ds_id, [])
        is_sup = ds.get("is_support", "").lower() == "true"

        # Detect special mandatory-join abilities (e.g. LOYAL PROTECTOR / ATTACHÉS:
        # "this model/unit must join one Command Squad unit from your army")
        must_join_keywords: list[str] = []
        cannot_be_warlord = any(g.cannot_be_warlord for g in matched_gates)
        cannot_take_enhancements = False
        for ar in ab_rows:
            desc_plain = html_to_inline(
                ar.get("description") or self.data.abilities_by_id.get(ar.get("ability_id", ""), {}).get("description", "")
            )
            low_desc = desc_plain.lower()
            if "cannot be your warlord" in low_desc:
                cannot_be_warlord = True
            if "cannot be given enhancements" in low_desc or "cannot take enhancements" in low_desc:
                cannot_take_enhancements = True
            mj = re.search(
                r"must\s+join\s+one\s+([A-Za-z0-9' -]+?)\s+unit\s+from\s+your\s+army",
                desc_plain,
                re.IGNORECASE,
            )
            if mj:
                must_join_keywords.append(mj.group(1).strip())

        if attached_ids:
            assoc_label = "Support" if is_sup else "Leader"
            assoc_conditions: list[dict[str, Any]] = []
            bodyguard_names: list[str] = []
            for aid in attached_ids:
                bg = self.data.datasheets_by_id.get(aid)
                if not bg:
                    continue
                bg_name = normalize_quotes(bg["name"]).strip()
                bodyguard_names.append(bg_name)
                bg_cat_name, bg_cat_id = self._ensure_category(bg_name, is_faction=False)
                assoc_conditions.append(
                    {
                        "childId": bg_cat_id,
                        "childName": bg_cat_name,
                        "field": "selections",
                        "scope": "self",
                        "shared": True,
                        "type": "instanceOf",
                        "value": 1,
                    }
                )
            if assoc_conditions:
                associations.append(
                    {
                        "name": "Supporting" if is_sup else "Leading",
                        "id": det_id(unit_bs_id, "assoc", assoc_label),
                        "action": "group",
                        "childId": "unit",
                        "childName": "unit",
                        "includeChildSelections": True,
                        "label": assoc_label,
                        "max": 1,
                        "min": 1 if is_sup else 0,
                        "scope": "force",
                        "conditionGroups": [
                            {"type": "or", "conditions": assoc_conditions}
                        ],
                    }
                )
            # Also add a readable Leader/Support profile listing eligible bodyguards
            leader_text_parts = []
            if ds.get("leader_head"):
                leader_text_parts.append(html_to_text(ds["leader_head"]))
            if bodyguard_names:
                leader_text_parts.append("\n".join(f"- {n}" for n in sorted(set(bodyguard_names))))
            if ds.get("leader_footer"):
                leader_text_parts.append(html_to_text(ds["leader_footer"]))
            if leader_text_parts:
                profiles.append(
                    self._make_profile(
                        "Abilities",
                        assoc_label,
                        det_id(unit_bs_id, "leader-prof"),
                        {"Description": "\n".join(leader_text_parts)},
                    )
                )
        elif must_join_keywords:
            assoc_conditions = []
            for kw_name in sorted(set(must_join_keywords)):
                cat_name, cat_id = self._ensure_category(kw_name, is_faction=False)
                assoc_conditions.append(
                    {
                        "childId": cat_id,
                        "childName": cat_name,
                        "field": "selections",
                        "scope": "self",
                        "shared": True,
                        "type": "instanceOf",
                        "value": 1,
                    }
                )
            if assoc_conditions:
                associations.append(
                    {
                        "name": "Supporting",
                        "id": det_id(unit_bs_id, "assoc", "Support"),
                        "action": "group",
                        "childId": "unit",
                        "childName": "unit",
                        "includeChildSelections": True,
                        "label": "Support",
                        "max": 1,
                        "min": 1,
                        "scope": "force",
                        "conditionGroups": [
                            {"type": "or", "conditions": assoc_conditions}
                        ],
                    }
                )

        # 7. Unit Size Group (for multi-size datasheets) & Wargear Options
        sel_groups: list[dict[str, Any]] = []
        sel_entries: list[dict[str, Any]] = []

        if len(cost_plan.size_tiers) > 1:
            self.stats.multi_size_units += 1
            size_grp_id = det_id(unit_bs_id, "size-grp")
            size_entries: list[dict[str, Any]] = []
            default_size_id: str | None = None
            for s_idx, tier in enumerate(cost_plan.size_tiers):
                s_id = det_id(size_grp_id, "tier", str(s_idx), tier.label)
                if s_idx == 0:
                    default_size_id = s_id
                delta_pts = tier.cost - cost_plan.base_cost
                size_se: dict[str, Any] = {
                    "name": tier.label,
                    "id": s_id,
                    "hidden": False,
                    "import": True,
                    "type": "upgrade",
                    "costs": self.gs.make_costs(pts=delta_pts),
                }
                # Handle non-uniform tiered surcharges per size
                size_mods: list[dict[str, Any]] = []
                for surcharge in cost_plan.copy_surcharges:
                    if surcharge.uniform_delta is None and tier.label in surcharge.delta_by_size:
                        size_mods.append(
                            {
                                "field": pts_cost_id,
                                "type": "increment",
                                "value": surcharge.delta_by_size[tier.label],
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
                                                "value": surcharge.copies_before,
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
                                                        "childId": unit_bs_id,
                                                        "childName": unit_name,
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
                        )
                if size_mods:
                    size_se["modifiers"] = size_mods
                size_entries.append(size_se)

            sel_groups.append(
                {
                    "name": "Unit Size",
                    "id": size_grp_id,
                    "defaultSelectionEntryId": default_size_id or "none",
                    "hidden": False,
                    "sortIndex": 1,
                    "constraints": [
                        {
                            "id": det_id(size_grp_id, "c-min"),
                            "field": "selections",
                            "scope": "parent",
                            "shared": True,
                            "type": "min",
                            "value": 1,
                        },
                        {
                            "id": det_id(size_grp_id, "c-max"),
                            "field": "selections",
                            "scope": "parent",
                            "shared": True,
                            "type": "max",
                            "value": 1,
                        },
                    ],
                    "selectionEntries": size_entries,
                }
            )

        # Wargear profiles & parsed options
        wg_rows = sorted(
            self.data.wargear_by_ds.get(ds_id, []),
            key=lambda r: (
                int(r["line"]) if r.get("line", "").isdigit() else 999,
                int(r["line_in_wargear"]) if r.get("line_in_wargear", "").isdigit() else 999,
            ),
        )
        parsed_opts = parse_wargear_options(self.data.options_by_ds.get(ds_id, []))
        wg_groups, wg_entries, claimed_wg, fallback_notes = self._build_wargear_groups(
            unit_bs_id, parsed_opts, wg_rows, cost_plan
        )

        # Attach unclaimed (fixed/default) weapon profiles directly onto the unit
        for w_idx, wrow in enumerate(wg_rows):
            if w_idx not in claimed_wg:
                profiles.append(self._make_weapon_profile(unit_bs_id, wrow, w_idx))

        if wg_groups or wg_entries:
            wg_wrapper: dict[str, Any] = {
                "name": "Wargear",
                "id": det_id(unit_bs_id, "wargear-root"),
                "hidden": False,
                "sortIndex": 5,
            }
            if wg_groups:
                wg_wrapper["selectionEntryGroups"] = wg_groups
            if wg_entries:
                wg_wrapper["selectionEntries"] = wg_entries
            sel_groups.append(wg_wrapper)

        if fallback_notes:
            profiles.append(
                self._make_profile(
                    "Abilities",
                    "Wargear Notes",
                    det_id(unit_bs_id, "wargear-notes"),
                    {"Description": "\n".join(fallback_notes)},
                )
            )

        # 8. EntryLinks (Warlord + Enhancements — including 11e non-Character Unit Upgrades
        # and detachment-granted Character/Warlord units like Houndpack Lance War Dogs)
        eligible_waha_enhs = sorted(self.data.enh_ids_by_ds.get(ds_id, set()))
        eligible_enh_bs_ids = [
            det_id(self.owner_cat_id, "enh", eid) for eid in eligible_waha_enhs
        ]

        # Detachments that explicitly promote specific non-Character units to Character + Warlord
        warlord_det_ids: list[str] = []
        if not is_character and not cannot_be_warlord:
            norm_kw_set = {normalize_key(cl["name"]) for cl in cat_links}
            det_warlord_rules = (
                ("houndpack lance", "war dog"),
                ("subterranean assault", "trygon"),
            )
            for det_norm, req_kw in det_warlord_rules:
                det_bs_id = self.detachment_bs_id_by_norm.get(det_norm)
                if det_bs_id and req_kw in norm_kw_set:
                    warlord_det_ids.append(det_bs_id)

        unit_entry_links: list[dict[str, Any]] = []
        if not self.spec.library:
            if is_character and not cannot_be_warlord:
                unit_entry_links.append(
                    {
                        "name": "Warlord",
                        "id": det_id(unit_bs_id, "el-warlord"),
                        "hidden": False,
                        "import": True,
                        "sortIndex": 2,
                        "targetId": self.warlord_se_id,
                        "type": "selectionEntry",
                    }
                )
            if (
                not is_epic_hero
                and not cannot_take_enhancements
                and (is_character or bool(eligible_enh_bs_ids))
            ):
                unit_entry_links.append(
                    {
                        "name": "Enhancements",
                        "id": det_id(unit_bs_id, "el-enh"),
                        "hidden": False,
                        "import": True,
                        "sortIndex": 3,
                        "targetId": self.enhancements_grp_id,
                        "type": "selectionEntryGroup",
                    }
                )

        # Build concise unit composition / loadout comment + structured eligibility tags
        comment_parts: list[str] = []
        if comp_slots:
            comment_parts.append("Composition: " + "; ".join(s.raw for s in comp_slots))
        loadout_clean = html_to_inline(ds.get("loadout", ""))
        if loadout_clean:
            comment_parts.append("Loadout: " + loadout_clean)
        if cost_plan.raw_summary:
            comment_parts.append("Costs: " + cost_plan.raw_summary)
        if eligible_enh_bs_ids and not is_epic_hero and not cannot_take_enhancements:
            comment_parts.append("ELIGIBLE_ENH:" + ",".join(eligible_enh_bs_ids))
        if warlord_det_ids:
            comment_parts.append("WARLORD_DETS:" + ",".join(warlord_det_ids))

        entry: dict[str, Any] = {
            "name": unit_name,
            "id": unit_bs_id,
            "hidden": False,
            "import": True,
            "type": entry_type,
            "categoryLinks": cat_links,
            "costs": self.gs.make_costs(pts=cost_plan.base_cost),
            "constraints": constraints,
            "profiles": profiles,
        }
        if associations:
            entry["associations"] = associations
        if modifiers:
            entry["modifiers"] = modifiers
        if info_links:
            entry["infoLinks"] = info_links
        if unit_entry_links:
            entry["entryLinks"] = unit_entry_links
        if sel_entries:
            entry["selectionEntries"] = sel_entries
        if sel_groups:
            entry["selectionEntryGroups"] = sel_groups
        if comment_parts:
            entry["comment"] = "\n".join(comment_parts)

        self.stats.units += 1
        return entry

    # ------------------------------------------------------------------
    # Top-level Catalogue Assembly
    # ------------------------------------------------------------------

    def build(self) -> tuple[dict[str, Any], BuildStats]:
        datasheets = self._select_datasheets()
        detachments = self._select_detachments()

        unit_id_by_ds = {
            ds["id"]: det_id(self.spec.catalogue_id, "unit", ds["id"]) for ds in datasheets
        }

        shared_se: list[dict[str, Any]] = []
        shared_seg: list[dict[str, Any]] = []
        root_entry_links: list[dict[str, Any]] = []

        if not self.spec.library and self.spec.sm_chapter is None:
            det_se, det_grp, enh_grp = self._build_detachment_structures(detachments)
            warlord_se = self._build_warlord_se()
            shared_se.append(det_se)
            shared_se.append(warlord_se)
            shared_seg.append(det_grp)
            shared_seg.append(enh_grp)

            # Root Configuration entries
            root_entry_links.append(
                {
                    "name": "Detachment",
                    "id": det_id(self.spec.catalogue_id, "root-el", "Detachment"),
                    "hidden": False,
                    "import": True,
                    "targetId": self.detachment_se_id,
                    "type": "selectionEntry",
                }
            )
            show_hide_id = self.gs.shared_se_by_name.get("Show/Hide Options")
            if show_hide_id:
                root_entry_links.append(
                    {
                        "name": "Show/Hide Options",
                        "id": det_id(self.spec.catalogue_id, "root-el", "Show/Hide Options"),
                        "hidden": False,
                        "import": True,
                        "targetId": show_hide_id,
                        "type": "selectionEntry",
                    }
                )

        # Build all unit sharedSelectionEntries + root entryLinks
        for ds in datasheets:
            unit_entry = self._build_datasheet_entry(ds, unit_id_by_ds)
            shared_se.append(unit_entry)
            if not self.spec.library:
                root_entry_links.append(
                    {
                        "name": unit_entry["name"],
                        "id": det_id(self.spec.catalogue_id, "root-el", ds["id"]),
                        "hidden": False,
                        "import": True,
                        "targetId": unit_entry["id"],
                        "type": "selectionEntry",
                    }
                )

        catalogue_links = [
            {
                "name": cl.name,
                "id": det_id(self.spec.catalogue_id, "catlink", cl.target_id),
                "importRootEntries": cl.import_root_entries,
                "targetId": cl.target_id,
                "type": "catalogue",
            }
            for cl in self.spec.catalogue_links
        ]

        cat_entries = sorted(
            self.local_categories.values(), key=lambda c: normalize_key(c["name"])
        )
        shared_rules = sorted(
            self.shared_rules.values(), key=lambda r: (normalize_key(r["name"]), r["id"])
        )

        catalogue: dict[str, Any] = {
            "name": self.spec.name,
            "id": self.spec.catalogue_id,
            "authorName": "Wahapedia Sync (Powered by Wahapedia)",
            "authorUrl": "https://wahapedia.ru/wh40k11ed/",
            "battleScribeVersion": self.gs.battle_scribe_version,
            "gameSystemId": self.gs.game_system_id,
            "gameSystemRevision": self.gs.game_system_revision,
            "library": self.spec.library,
            "revision": self.revision,
            "type": "catalogue",
            "xmlns": "http://www.battlescribe.net/schema/catalogueSchema",
        }
        if catalogue_links:
            catalogue["catalogueLinks"] = catalogue_links
        if cat_entries:
            catalogue["categoryEntries"] = cat_entries
        if root_entry_links:
            catalogue["entryLinks"] = root_entry_links
        if shared_rules:
            catalogue["sharedRules"] = shared_rules
        if shared_se:
            catalogue["sharedSelectionEntries"] = shared_se
        if shared_seg:
            catalogue["sharedSelectionEntryGroups"] = shared_seg

        return {"catalogue": catalogue}, self.stats


def build_catalogues(
    dataset: WahapediaDataset,
    repo_dir: Path,
    gs: GameSystemIndex,
    filter_filenames: set[str] | None = None,
    filter_factions: set[str] | None = None,
    write: bool = True,
) -> list[BuildStats]:
    """Build and optionally write selected (or all) BSData JSON catalogues."""
    index = DatasetIndex(dataset)
    results: list[BuildStats] = []

    for spec in CATALOGUE_SPECS:
        if filter_filenames and spec.filename not in filter_filenames:
            continue
        if filter_factions and not (set(spec.faction_ids) & filter_factions):
            continue

        out_path = repo_dir / spec.filename
        existing_rev = 1
        existing_payload_no_rev: dict[str, Any] | None = None
        if out_path.exists():
            try:
                old = json.loads(out_path.read_text(encoding="utf-8"))
                old_cat = old.get("catalogue", {})
                existing_rev = int(old_cat.get("revision", 1))
                existing_payload_no_rev = {
                    **old_cat,
                    "revision": 0,
                }
            except (json.JSONDecodeError, ValueError, TypeError):
                existing_rev = 1

        builder = CatalogueBuilder(spec, index, gs, existing_revision=existing_rev)
        payload, stats = builder.build()

        # Bump revision only if content actually changed
        if existing_payload_no_rev is not None:
            new_no_rev = {**payload["catalogue"], "revision": 0}
            if new_no_rev != existing_payload_no_rev:
                payload["catalogue"]["revision"] = existing_rev + 1

        if write:
            out_path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        results.append(stats)

    return results
