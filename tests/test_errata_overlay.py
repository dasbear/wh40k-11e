"""Unit and integration tests for the generalized errata overlay in tools.gw_reconcile."""

from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from tools.gw_reconcile.__main__ import main as cli_main
from tools.gw_reconcile.config import (
    ABILITIES_DESCRIPTION_CHAR_ID,
    ABILITIES_PROFILE_TYPE_ID,
    DEFAULT_OVERLAY_PATH,
    DP_COST_TYPE_ID,
    PTS_COST_TYPE_ID,
)
from tools.gw_reconcile.fetcher import GWFetchError
from tools.gw_reconcile.matcher import collect_catalogue_detachments, pts_cost, size_children, tier_modifiers
from tools.gw_reconcile.overlay import (
    KIND_ABILITY_TEXT_REPLACE,
    KIND_CATEGORY_ADD,
    KIND_DETACHMENT_ABILITY_ATTACH,
    KIND_ENHANCEMENT_CLEAR,
    KIND_FIELD_SET,
    KIND_LEADER_REMOVE,
    KIND_POINTS_SET,
    OverlayConfigError,
    apply_overlay_entry,
    load_gs_categories,
    load_overlay,
    overlay_entry_key,
    validate_overlay_targets,
)
from tools.gw_reconcile.reconciler import run_reconcile
from tools.gw_reconcile.reporter import render_markdown_report, report_to_dict
from tools.gw_reconcile.verdicts import (
    SOURCE_VERDICTS_SCHEMA_VERSION,
    SourceVerdictsError,
    evaluate_overlay_verdicts,
    load_source_verdicts,
    write_source_verdicts,
)


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _make_costs(pts: int = 0, dp: int = 0) -> list[dict[str, Any]]:
    return [
        {"name": "pts", "typeId": PTS_COST_TYPE_ID, "value": pts},
        {"name": "Detachment Points", "typeId": DP_COST_TYPE_ID, "value": dp},
    ]


def _make_ability_profile(name: str, desc: str, pid: str = "prof-1") -> dict[str, Any]:
    return {
        "name": name,
        "id": pid,
        "hidden": False,
        "typeId": ABILITIES_PROFILE_TYPE_ID,
        "typeName": "Abilities",
        "characteristics": [
            {
                "name": "Description",
                "$text": desc,
                "typeId": ABILITIES_DESCRIPTION_CHAR_ID,
            }
        ],
    }


def _make_unit(
    name: str,
    uid: str,
    base_pts: int = 100,
    *,
    size_options: dict[int, int] | None = None,
    tier_increments: dict[int, int] | None = None,
    profiles: list[dict[str, Any]] | None = None,
    associations: list[dict[str, Any]] | None = None,
    entry_links: list[dict[str, Any]] | None = None,
    category_links: list[dict[str, Any]] | None = None,
    info_links: list[dict[str, Any]] | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    u: dict[str, Any] = {
        "name": name,
        "id": uid,
        "type": "unit",
        "costs": _make_costs(pts=base_pts),
    }
    if size_options:
        u["selectionEntryGroups"] = [
            {
                "name": "Unit Size",
                "id": f"{uid}-sizes",
                "selectionEntries": [
                    {
                        "name": f"{sz} {'model' if sz == 1 else 'models'}",
                        "id": f"{uid}-sz-{sz}",
                        "type": "upgrade",
                        "costs": _make_costs(pts=delta),
                    }
                    for sz, delta in sorted(size_options.items())
                ],
            }
        ]
    if tier_increments:
        u["modifiers"] = [
            {
                "field": PTS_COST_TYPE_ID,
                "type": "increment",
                "value": inc,
                "conditionGroups": [
                    {
                        "type": "and",
                        "localConditionGroups": [
                            {
                                "field": "selections",
                                "type": "atLeast",
                                "value": thresh,
                            }
                        ],
                    }
                ],
            }
            for thresh, inc in sorted(tier_increments.items())
        ]
    if profiles is not None:
        u["profiles"] = profiles
    if associations is not None:
        u["associations"] = associations
    if entry_links is not None:
        u["entryLinks"] = entry_links
    if category_links is not None:
        u["categoryLinks"] = category_links
    if info_links is not None:
        u["infoLinks"] = info_links
    if comment is not None:
        u["comment"] = comment
    return u


def _make_catalogue(
    name: str,
    cid: str,
    *,
    units: list[dict[str, Any]] | None = None,
    detachments: list[dict[str, Any]] | None = None,
    shared_rules: list[dict[str, Any]] | None = None,
    category_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    shared_segs: list[dict[str, Any]] = []
    if detachments is not None:
        shared_segs.append(
            {
                "name": "Detachment",
                "id": f"{cid}-det-grp",
                "selectionEntries": detachments,
            }
        )
    cat: dict[str, Any] = {
        "name": name,
        "id": cid,
        "revision": 1,
        "library": False,
        "type": "catalogue",
        "sharedSelectionEntries": units or [],
        "sharedSelectionEntryGroups": shared_segs,
    }
    if shared_rules is not None:
        cat["sharedRules"] = shared_rules
    if category_entries is not None:
        cat["categoryEntries"] = category_entries
    return {"catalogue": cat}


class TestErrataOverlayKinds(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _load_one(self, entry_dict: dict[str, Any]):
        p = self.root / "ov.json"
        _write_json(p, [entry_dict])
        return load_overlay(p)[0]

    # --- 1. leader-remove ---

    def test_leader_remove_apply_noop_sole_cleanup_and_missing_target(self) -> None:
        leader_unit = _make_unit(
            "Inquisitor Draxus",
            "u-draxus",
            95,
            associations=[
                {
                    "name": "Leading",
                    "id": "assoc-1",
                    "label": "Leader",
                    "conditionGroups": [
                        {
                            "type": "or",
                            "conditions": [
                                {"childId": "c-1", "childName": "Deathwatch Kill Team", "type": "instanceOf"},
                                {"childId": "c-2", "childName": "Inquisitorial Agents", "type": "instanceOf"},
                            ],
                        }
                    ],
                }
            ],
            profiles=[
                _make_ability_profile(
                    "Leader",
                    "- Deathwatch Kill Team\n- Inquisitorial Agents",
                    pid="p-leader",
                )
            ],
        )
        cat = _make_catalogue("Agents", "cid-ia", units=[leader_unit])
        ov = self._load_one(
            {
                "kind": KIND_LEADER_REMOVE,
                "catalogue": "Agents.json",
                "entry": "Inquisitor Draxus",
                "remove": "Deathwatch Kill Team",
                "source": "GW Errata",
                "date": "2026-12-14",
                "note": "Remove DWKT",
            }
        )

        # Apply
        out1, changed1 = apply_overlay_entry(ov, cat)
        self.assertEqual(out1.status, "applied")
        self.assertEqual(out1.kind, KIND_LEADER_REMOVE)
        self.assertTrue(changed1)
        conds = leader_unit["associations"][0]["conditionGroups"][0]["conditions"]
        self.assertEqual([c["childName"] for c in conds], ["Inquisitorial Agents"])
        self.assertEqual(leader_unit["profiles"][0]["characteristics"][0]["$text"], "- Inquisitorial Agents")

        # Noop on re-apply
        out2, changed2 = apply_overlay_entry(ov, cat)
        self.assertEqual(out2.status, "noop")
        self.assertFalse(changed2)

        # Removing the last remaining bodyguard cleans up empty associations and is idempotent
        ov_last = self._load_one(
            {
                "kind": KIND_LEADER_REMOVE,
                "catalogue": "Agents.json",
                "entry": "Inquisitor Draxus",
                "remove": "Inquisitorial Agents",
                "source": "GW Errata",
                "date": "2026-12-14",
                "note": "Remove last",
            }
        )
        out3, changed3 = apply_overlay_entry(ov_last, cat)
        self.assertEqual(out3.status, "applied")
        self.assertTrue(changed3)
        self.assertNotIn("associations", leader_unit)
        out4, changed4 = apply_overlay_entry(ov_last, cat)
        self.assertEqual(out4.status, "noop")
        self.assertFalse(changed4)

        # Missing target -> error on apply, OverlayConfigError on validate_overlay_targets
        ov_missing = self._load_one(
            {
                "kind": KIND_LEADER_REMOVE,
                "catalogue": "Agents.json",
                "entry": "Missing Leader",
                "remove": "Deathwatch Kill Team",
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out_err, changed_err = apply_overlay_entry(ov_missing, cat)
        self.assertEqual(out_err.status, "error")
        self.assertFalse(changed_err)

        _write_json(self.root / "Agents.json", cat)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_missing], self.root, {})

    # --- 2. detachment-ability-attach ---

    def test_detachment_ability_attach_apply_noop_update_and_missing_target(self) -> None:
        det = {
            "name": "Black Spear Task Force",
            "id": "det-bstf",
            "type": "upgrade",
            "costs": _make_costs(dp=3),
            "profiles": [
                _make_ability_profile("Stratagem: ADAPTIVE TACTICS (1CP)", "Stratagem text", pid="p-strat")
            ],
        }
        cat = _make_catalogue(
            "Space Marines",
            "cid-sm",
            units=[_make_unit("Intercessor Squad", "u-int", 80)],
            detachments=[det],
        )
        ov = self._load_one(
            {
                "kind": KIND_DETACHMENT_ABILITY_ATTACH,
                "catalogue": "SM.json",
                "entry": "Black Spear Task Force",
                "ability": {
                    "name": "Mission Tactics",
                    "description": "Friendly KILL TEAM units gain tactics.",
                },
                "source": "Deathwatch Support",
                "date": "2026-12-14",
                "note": "Attach Mission Tactics",
            }
        )

        # Apply -> inserted before Stratagem profiles
        out1, changed1 = apply_overlay_entry(ov, cat)
        self.assertEqual(out1.status, "applied")
        self.assertTrue(changed1)
        self.assertEqual([p["name"] for p in det["profiles"]], ["Mission Tactics", "Stratagem: ADAPTIVE TACTICS (1CP)"])
        attached = det["profiles"][0]
        self.assertEqual(attached["typeId"], ABILITIES_PROFILE_TYPE_ID)
        self.assertEqual(attached["characteristics"][0]["typeId"], ABILITIES_DESCRIPTION_CHAR_ID)
        self.assertEqual(attached["characteristics"][0]["$text"], "Friendly KILL TEAM units gain tactics.")

        # Noop on re-apply
        out2, changed2 = apply_overlay_entry(ov, cat)
        self.assertEqual(out2.status, "noop")
        self.assertFalse(changed2)

        # Targeting a non-detachment (unit name) or missing detachment -> error / OverlayConfigError
        ov_wrong = self._load_one(
            {
                "kind": KIND_DETACHMENT_ABILITY_ATTACH,
                "catalogue": "SM.json",
                "entry": "Intercessor Squad",
                "ability": {"name": "Mission Tactics", "description": "text"},
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out_err, changed_err = apply_overlay_entry(ov_wrong, cat)
        self.assertEqual(out_err.status, "error")
        self.assertFalse(changed_err)

        _write_json(self.root / "SM.json", cat)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_wrong], self.root, {})

    # --- 3. enhancement-clear ---

    def test_enhancement_clear_apply_noop_and_missing_target(self) -> None:
        knight = _make_unit(
            "Chaos Acastus Knight Asterius",
            "u-ast",
            785,
            entry_links=[
                {"name": "Warlord", "id": "el-w", "targetId": "warlord-id", "type": "selectionEntry"},
                {"name": "Enhancements", "id": "el-e", "targetId": "enh-grp-id", "type": "selectionEntryGroup"},
            ],
            comment="Composition: 1 model\nELIGIBLE_ENH:id1,id2",
        )
        damned = _make_unit(
            "Damned Legionnaires",
            "u-dl",
            165,
            entry_links=[
                {"name": "Enhancements", "id": "el-e2", "targetId": "enh-grp-id", "type": "selectionEntryGroup"},
            ],
            comment="ELIGIBLE_ENH:id3",
        )
        cat = _make_catalogue("Knights", "cid-ck", units=[knight, damned])

        ov1 = self._load_one(
            {
                "kind": KIND_ENHANCEMENT_CLEAR,
                "catalogue": "CK.json",
                "entry": "Chaos Acastus Knight Asterius",
                "source": "GW CK updates",
                "date": "2026-12-09",
                "note": "No enhancements",
            }
        )
        out1, changed1 = apply_overlay_entry(ov1, cat)
        self.assertEqual(out1.status, "applied")
        self.assertTrue(changed1)
        self.assertEqual([el["name"] for el in knight["entryLinks"]], ["Warlord"])
        self.assertEqual(knight["comment"], "Composition: 1 model")

        # Noop on second run
        out2, changed2 = apply_overlay_entry(ov1, cat)
        self.assertEqual(out2.status, "noop")
        self.assertFalse(changed2)

        # Unit where Enhancements is the only entryLink and ELIGIBLE_ENH is the only comment line
        ov2 = self._load_one(
            {
                "kind": KIND_ENHANCEMENT_CLEAR,
                "catalogue": "CK.json",
                "entry": "Damned Legionnaires",
                "source": "Aid Unlooked For",
                "date": "2026-12-15",
                "note": "No enhancements",
            }
        )
        out3, changed3 = apply_overlay_entry(ov2, cat)
        self.assertEqual(out3.status, "applied")
        self.assertTrue(changed3)
        self.assertNotIn("entryLinks", damned)
        self.assertNotIn("comment", damned)

        # Missing target
        ov_missing = self._load_one(
            {
                "kind": KIND_ENHANCEMENT_CLEAR,
                "catalogue": "CK.json",
                "entry": "Ghost Knight",
                "source": "s",
                "date": "2026-12-09",
                "note": "n",
            }
        )
        out_err, changed_err = apply_overlay_entry(ov_missing, cat)
        self.assertEqual(out_err.status, "error")
        self.assertFalse(changed_err)

        _write_json(self.root / "CK.json", cat)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_missing], self.root, {})

    # --- 4. category-add ---

    def test_category_add_gs_and_local_noop_and_missing_target(self) -> None:
        screamers = _make_unit(
            "Screamers",
            "u-scr",
            80,
            category_links=[
                {"name": "Beast", "id": "cl-1", "primary": True, "targetId": "cat-beast"}
            ],
        )
        cat = _make_catalogue("Daemons", "cid-cd", units=[screamers])
        ov_frame = self._load_one(
            {
                "kind": KIND_CATEGORY_ADD,
                "catalogue": "CD.json",
                "entry": "Screamers",
                "category": "Frame",
                "source": "GW CD updates",
                "date": "2026-12-14",
                "note": "Add Frame",
            }
        )

        gs_cats = {"frame": ("Frame", "b927-8eeb-7cc3-8dec")}
        out1, changed1 = apply_overlay_entry(ov_frame, cat, gs_categories=gs_cats)
        self.assertEqual(out1.status, "applied")
        self.assertTrue(changed1)
        frame_links = [cl for cl in screamers["categoryLinks"] if cl["name"] == "Frame"]
        self.assertEqual(len(frame_links), 1)
        self.assertEqual(frame_links[0]["targetId"], "b927-8eeb-7cc3-8dec")
        self.assertFalse(frame_links[0]["primary"])

        # Noop on re-apply
        out2, changed2 = apply_overlay_entry(ov_frame, cat, gs_categories=gs_cats)
        self.assertEqual(out2.status, "noop")
        self.assertFalse(changed2)

        # Category absent from GameSystem -> creates catalogue-local categoryEntry
        ov_custom = self._load_one(
            {
                "kind": KIND_CATEGORY_ADD,
                "catalogue": "CD.json",
                "entry": "Screamers",
                "category": "Custom Keyword",
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out3, changed3 = apply_overlay_entry(ov_custom, cat, gs_categories=gs_cats)
        self.assertEqual(out3.status, "applied")
        self.assertTrue(changed3)
        local_entries = {ce["name"]: ce["id"] for ce in cat["catalogue"]["categoryEntries"]}
        self.assertIn("Custom Keyword", local_entries)
        custom_link = next(cl for cl in screamers["categoryLinks"] if cl["name"] == "Custom Keyword")
        self.assertEqual(custom_link["targetId"], local_entries["Custom Keyword"])

        # Missing target
        ov_missing = self._load_one(
            {
                "kind": KIND_CATEGORY_ADD,
                "catalogue": "CD.json",
                "entry": "Missing Unit",
                "category": "Frame",
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out_err, changed_err = apply_overlay_entry(ov_missing, cat, gs_categories=gs_cats)
        self.assertEqual(out_err.status, "error")
        self.assertFalse(changed_err)

        _write_json(self.root / "CD.json", cat)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_missing], self.root, {})

    # --- 5. ability-text-replace ---

    def test_ability_text_replace_guard_noop_unexpected_and_shared_rule(self) -> None:
        orig_king = (
            'While a friendly NECRONS unit (excluding Monster units) is within 6" '
            "of this unit's Szarekh model, add 2\" to the Move characteristic of models in that unit."
        )
        want_king = (
            'While a friendly NECRONS unit is within 6" '
            "of this unit's Szarekh model, add 2\" to the Move characteristic of models in that unit."
        )
        king = _make_unit(
            "The Silent King",
            "u-tsk",
            420,
            profiles=[_make_ability_profile("Relentless March (Aura)", orig_king, pid="p-rm")],
        )
        cat_nec = _make_catalogue("Necrons", "cid-nec", units=[king])

        ov_king = self._load_one(
            {
                "kind": KIND_ABILITY_TEXT_REPLACE,
                "catalogue": "Necrons.json",
                "entry": "The Silent King",
                "ability": "Relentless March (Aura)",
                "guard": "(excluding Monster units)",
                "value": want_king,
                "source": "Necrons v1.4",
                "date": "2026-12-09",
                "note": "Remove Monster exclusion",
            }
        )

        # Guard present -> applies
        out1, changed1 = apply_overlay_entry(ov_king, cat_nec)
        self.assertEqual(out1.status, "applied")
        self.assertTrue(changed1)
        self.assertEqual(king["profiles"][0]["characteristics"][0]["$text"], want_king)

        # Already replaced -> noop
        out2, changed2 = apply_overlay_entry(ov_king, cat_nec)
        self.assertEqual(out2.status, "noop")
        self.assertFalse(changed2)

        # Text changed unexpectedly (neither guard nor value) -> error, never blind-overwrite
        king["profiles"][0]["characteristics"][0]["$text"] = "Completely rewritten by GW in 12e."
        out3, changed3 = apply_overlay_entry(ov_king, cat_nec)
        self.assertEqual(out3.status, "error")
        self.assertFalse(changed3)
        self.assertEqual(
            king["profiles"][0]["characteristics"][0]["$text"],
            "Completely rewritten by GW in 12e.",
        )

        # Guard STILL present inside replacement value (like Defiler's "Declare a charge"):
        # must still noop on second run! Also tests sharedRule cloning when shared by 2 units.
        orig_def = "At end of movement:\n- Shoot.\n- Declare a charge. End engaged with the enemy unit you selected."
        want_def = (
            "At end of movement:\n- Shoot.\n"
            "- Declare a charge. End engaged with the enemy unit you selected "
            "(note that even if this charge is successful, this unit does not receive any Charge bonus this turn)."
        )
        defiler = _make_unit(
            "Defiler",
            "u-def",
            190,
            info_links=[{"name": "Unleash Wrath", "id": "il-1", "targetId": "sr-uw", "type": "rule"}],
        )
        other_unit = _make_unit(
            "Other Walker",
            "u-oth",
            180,
            info_links=[{"name": "Unleash Wrath", "id": "il-2", "targetId": "sr-uw", "type": "rule"}],
        )
        cat_we = _make_catalogue(
            "WE",
            "cid-we",
            units=[defiler, other_unit],
            shared_rules=[{"name": "Unleash Wrath", "id": "sr-uw", "hidden": False, "description": orig_def}],
        )
        ov_def = self._load_one(
            {
                "kind": KIND_ABILITY_TEXT_REPLACE,
                "catalogue": "WE.json",
                "entry": "Defiler",
                "ability": "Unleash Wrath",
                "guard": "Declare a charge",
                "value": want_def,
                "source": "GW WE updates",
                "date": "2026-12-14",
                "note": "Clarify no Charge bonus",
            }
        )

        out_d1, ch_d1 = apply_overlay_entry(ov_def, cat_we)
        self.assertEqual(out_d1.status, "applied")
        self.assertTrue(ch_d1)
        # Cloned sharedRule for Defiler while preserving original rule for Other Walker
        self.assertNotEqual(defiler["infoLinks"][0]["targetId"], "sr-uw")
        self.assertEqual(other_unit["infoLinks"][0]["targetId"], "sr-uw")
        rules_by_id = {r["id"]: r["description"] for r in cat_we["catalogue"]["sharedRules"]}
        self.assertEqual(rules_by_id["sr-uw"], orig_def)
        self.assertEqual(rules_by_id[defiler["infoLinks"][0]["targetId"]], want_def)

        # Second run -> noop even though guard ("Declare a charge") is inside want_def!
        out_d2, ch_d2 = apply_overlay_entry(ov_def, cat_we)
        self.assertEqual(out_d2.status, "noop")
        self.assertFalse(ch_d2)

        # Missing ability on existing entry -> error
        ov_no_ab = self._load_one(
            {
                "kind": KIND_ABILITY_TEXT_REPLACE,
                "catalogue": "Necrons.json",
                "entry": "The Silent King",
                "ability": "Nonexistent Ability",
                "guard": "foo",
                "value": "bar",
                "source": "s",
                "date": "2026-12-09",
                "note": "n",
            }
        )
        out_na, ch_na = apply_overlay_entry(ov_no_ab, cat_nec)
        self.assertEqual(out_na.status, "error")
        self.assertFalse(ch_na)

        # Missing target entry -> error on apply, OverlayConfigError on validate
        ov_missing = self._load_one(
            {
                "kind": KIND_ABILITY_TEXT_REPLACE,
                "catalogue": "Necrons.json",
                "entry": "Missing King",
                "ability": "Relentless March (Aura)",
                "guard": "x",
                "value": "y",
                "source": "s",
                "date": "2026-12-09",
                "note": "n",
            }
        )
        out_m, ch_m = apply_overlay_entry(ov_missing, cat_nec)
        self.assertEqual(out_m.status, "error")
        self.assertFalse(ch_m)
        _write_json(self.root / "Necrons.json", cat_nec)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_missing], self.root, {})

    # --- 6. points-set ---

    def test_points_set_single_multi_surcharge_noop_and_errors(self) -> None:
        bloodletters = _make_unit("Bloodletters", "u-bl", 90)
        bloodcrushers = _make_unit(
            "Bloodcrushers",
            "u-bc",
            95,
            size_options={3: 0, 6: 95},
            tier_increments={2: 20},
        )
        flesh_hounds = _make_unit(
            "Flesh Hounds",
            "u-fh",
            75,
            size_options={5: 0, 10: 75},
            tier_increments={2: 15},  # stale surcharge that should be removed when omitted
        )
        cat = _make_catalogue("WE", "cid-we", units=[bloodletters, bloodcrushers, flesh_hounds])

        # Single band
        ov_bl = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Bloodletters",
                "points": {"base": 100},
                "source": "MFM v1.7",
                "date": "2026-12-14",
                "note": "100 pts",
            }
        )
        out_bl1, ch_bl1 = apply_overlay_entry(ov_bl, cat)
        self.assertEqual(out_bl1.status, "applied")
        self.assertTrue(ch_bl1)
        self.assertEqual(pts_cost(bloodletters)["value"], 100)
        out_bl2, ch_bl2 = apply_overlay_entry(ov_bl, cat)
        self.assertEqual(out_bl2.status, "noop")
        self.assertFalse(ch_bl2)

        # Multi-band + surcharge update
        ov_bc = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Bloodcrushers",
                "points": {
                    "base": 95,
                    "bands": {"3": 95, "6": 210},
                    "surcharges": [{"copiesBefore": 2, "increment": 40}],
                },
                "source": "MFM v1.7",
                "date": "2026-12-14",
                "note": "95/210 +40",
            }
        )
        out_bc1, ch_bc1 = apply_overlay_entry(ov_bc, cat)
        self.assertEqual(out_bc1.status, "applied")
        self.assertTrue(ch_bc1)
        self.assertEqual(pts_cost(bloodcrushers)["value"], 95)
        sc = size_children(bloodcrushers)
        self.assertEqual(pts_cost(sc[3])["value"], 0)
        self.assertEqual(pts_cost(sc[6])["value"], 115)
        self.assertEqual([(t, m["value"]) for t, m in tier_modifiers(bloodcrushers)], [(2, 40)])

        # Idempotent noop
        out_bc2, ch_bc2 = apply_overlay_entry(ov_bc, cat)
        self.assertEqual(out_bc2.status, "noop")
        self.assertFalse(ch_bc2)

        # Multi-band removing stale surcharge when omitted
        ov_fh = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Flesh Hounds",
                "points": {"base": 80, "bands": {"5": 80, "10": 150}},
                "source": "MFM v1.7",
                "date": "2026-12-14",
                "note": "80/150",
            }
        )
        out_fh1, ch_fh1 = apply_overlay_entry(ov_fh, cat)
        self.assertEqual(out_fh1.status, "applied")
        self.assertTrue(ch_fh1)
        self.assertEqual(pts_cost(flesh_hounds)["value"], 80)
        self.assertEqual(pts_cost(size_children(flesh_hounds)[10])["value"], 70)
        self.assertEqual(tier_modifiers(flesh_hounds), [])
        out_fh2, ch_fh2 = apply_overlay_entry(ov_fh, cat)
        self.assertEqual(out_fh2.status, "noop")
        self.assertFalse(ch_fh2)

        # Adding a brand-new surcharge to a unit that previously had none
        ov_fh_add_sc = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Flesh Hounds",
                "points": {
                    "base": 80,
                    "bands": {"5": 80, "10": 150},
                    "surcharges": [{"copiesBefore": 1, "increment": 25}],
                },
                "source": "Test",
                "date": "2026-12-14",
                "note": "Add surcharge",
            }
        )
        out_add, ch_add = apply_overlay_entry(ov_fh_add_sc, cat)
        self.assertEqual(out_add.status, "applied")
        self.assertTrue(ch_add)
        self.assertEqual([(t, m["value"]) for t, m in tier_modifiers(flesh_hounds)], [(1, 25)])

        # Error: mismatched bands leaves unit untouched (atomic)
        before_bc = copy.deepcopy(bloodcrushers)
        ov_bad_bands = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Bloodcrushers",
                "points": {"base": 100, "bands": {"3": 100, "9": 300}},
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out_bad, ch_bad = apply_overlay_entry(ov_bad_bands, cat)
        self.assertEqual(out_bad.status, "error")
        self.assertFalse(ch_bad)
        self.assertEqual(bloodcrushers, before_bc)

        # Missing target
        ov_missing = self._load_one(
            {
                "kind": KIND_POINTS_SET,
                "catalogue": "WE.json",
                "entry": "Skarbrand",
                "points": {"base": 330},
                "source": "s",
                "date": "2026-12-14",
                "note": "n",
            }
        )
        out_m, ch_m = apply_overlay_entry(ov_missing, cat)
        self.assertEqual(out_m.status, "error")
        self.assertFalse(ch_m)
        _write_json(self.root / "WE.json", cat)
        with self.assertRaises(OverlayConfigError):
            validate_overlay_targets([ov_missing], self.root, {})


class TestOverlayValidationAndReporting(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_invalid(self, payload: Any, msg_substr: str = "") -> None:
        p = self.root / "bad-overlay.json"
        _write_json(p, payload)
        with self.assertRaises(OverlayConfigError) as ctx:
            load_overlay(p)
        if msg_substr:
            self.assertIn(msg_substr, str(ctx.exception))

    def test_duplicate_entry_validation_across_all_kinds(self) -> None:
        base_meta = {"catalogue": "Cat.json", "entry": "Unit A", "source": "s", "date": "2026-12-14", "note": "n"}

        # Legacy absent kind collides with explicit field-set
        self._assert_invalid(
            [
                {**base_meta, "field": "Detachment Points", "value": 2},
                {**base_meta, "kind": KIND_FIELD_SET, "field": "detachment points", "value": 3},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate leader-remove (case-insensitive)
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_LEADER_REMOVE, "remove": "Deathwatch Kill Team"},
                {**base_meta, "kind": KIND_LEADER_REMOVE, "remove": "deathwatch kill team"},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate detachment-ability-attach
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_DETACHMENT_ABILITY_ATTACH, "ability": {"name": "Mission Tactics", "description": "a"}},
                {**base_meta, "kind": KIND_DETACHMENT_ABILITY_ATTACH, "ability": {"name": "mission tactics", "description": "b"}},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate enhancement-clear
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_ENHANCEMENT_CLEAR},
                {**base_meta, "kind": KIND_ENHANCEMENT_CLEAR, "entry": "unit a"},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate category-add
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_CATEGORY_ADD, "category": "Frame"},
                {**base_meta, "kind": KIND_CATEGORY_ADD, "category": "frame"},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate ability-text-replace
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_ABILITY_TEXT_REPLACE, "ability": "Unleash Wrath", "guard": "g", "value": "v1"},
                {**base_meta, "kind": KIND_ABILITY_TEXT_REPLACE, "ability": "unleash wrath", "guard": "g", "value": "v2"},
            ],
            "Duplicate overlay entry",
        )
        # Duplicate points-set
        self._assert_invalid(
            [
                {**base_meta, "kind": KIND_POINTS_SET, "points": {"base": 100}},
                {**base_meta, "kind": KIND_POINTS_SET, "points": {"base": 110}},
            ],
            "Duplicate overlay entry",
        )

        # Distinct discriminators on same entry are ALLOWED
        ok_path = self.root / "ok-overlay.json"
        _write_json(
            ok_path,
            [
                {**base_meta, "kind": KIND_LEADER_REMOVE, "remove": "Squad A"},
                {**base_meta, "kind": KIND_LEADER_REMOVE, "remove": "Squad B"},
                {**base_meta, "kind": KIND_CATEGORY_ADD, "category": "Frame"},
                {**base_meta, "kind": KIND_CATEGORY_ADD, "category": "Fly"},
                {**base_meta, "kind": KIND_ENHANCEMENT_CLEAR},
            ],
        )
        loaded = load_overlay(ok_path)
        self.assertEqual(len(loaded), 5)

    def test_strict_schema_validation_errors(self) -> None:
        base_meta = {"catalogue": "Cat.json", "entry": "Unit A", "source": "s", "date": "2026-12-14", "note": "n"}

        # Unknown kind
        self._assert_invalid([{**base_meta, "kind": "unknown-kind"}], "invalid 'kind'")
        # Unexpected extra key
        self._assert_invalid([{**base_meta, "kind": KIND_ENHANCEMENT_CLEAR, "extra": 1}], "unexpected key")
        # Missing guard on ability-text-replace
        self._assert_invalid(
            [{**base_meta, "kind": KIND_ABILITY_TEXT_REPLACE, "ability": "A", "value": "v"}],
            "missing required key",
        )
        # Empty guard string
        self._assert_invalid(
            [{**base_meta, "kind": KIND_ABILITY_TEXT_REPLACE, "ability": "A", "guard": "   ", "value": "v"}],
            "non-empty string",
        )
        # points.base disagrees with smallest band
        self._assert_invalid(
            [{**base_meta, "kind": KIND_POINTS_SET, "points": {"base": 90, "bands": {"3": 95, "6": 210}}}],
            "must equal smallest band",
        )
        # Duplicate copiesBefore in surcharges
        self._assert_invalid(
            [
                {
                    **base_meta,
                    "kind": KIND_POINTS_SET,
                    "points": {
                        "base": 95,
                        "surcharges": [
                            {"copiesBefore": 2, "increment": 20},
                            {"copiesBefore": 2, "increment": 40},
                        ],
                    },
                }
            ],
            "duplicate copiesBefore",
        )
        # Bool rejected as number
        self._assert_invalid([{**base_meta, "field": "pts", "value": True}], "must be a number")

    def test_pipeline_reporting_surfaces_applied_noop_and_error_for_new_kinds(self) -> None:
        cat_path = self.root / "Necrons.json"
        king = _make_unit(
            "The Silent King",
            "u-tsk",
            420,
            profiles=[
                _make_ability_profile("Relentless March (Aura)", "Old (excluding Monster units) text.", pid="p-1"),
                _make_ability_profile("Other Aura", "Unexpected text.", pid="p-2"),
            ],
            category_links=[{"name": "Frame", "id": "cl-1", "primary": False, "targetId": "b927-8eeb-7cc3-8dec"}],
        )
        _write_json(cat_path, _make_catalogue("Necrons", "cid-nec", units=[king]))

        ov_path = self.root / "overlay.json"
        _write_json(
            ov_path,
            [
                {
                    "kind": KIND_ABILITY_TEXT_REPLACE,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "ability": "Relentless March (Aura)",
                    "guard": "(excluding Monster units)",
                    "value": "Old text.",
                    "source": "Necrons v1.4",
                    "date": "2026-12-09",
                    "note": "Applied case",
                },
                {
                    "kind": KIND_CATEGORY_ADD,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "category": "Frame",
                    "source": "Test",
                    "date": "2026-12-14",
                    "note": "Noop case",
                },
                {
                    "kind": KIND_ABILITY_TEXT_REPLACE,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "ability": "Other Aura",
                    "guard": "missing guard",
                    "value": "Replacement",
                    "source": "Test",
                    "date": "2026-12-14",
                    "note": "Error case",
                },
            ],
        )

        def fail_fetch(slug: str) -> str:
            raise GWFetchError("offline")

        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=ov_path,
            fetch_fn=fail_fetch,
            max_workers=1,
        )
        counts = report.counts()
        self.assertEqual(counts["overlay_applied"], 1)
        self.assertEqual(counts["overlay_noops"], 1)
        self.assertEqual(counts["overlay_errors"], 1)

        md = render_markdown_report(report)
        self.assertIn("[ability-text-replace]", md)
        self.assertIn("[category-add]", md)
        self.assertIn("Retirement Candidates", md)
        self.assertIn("Overlay Errors", md)

        as_json = report_to_dict(report)
        self.assertEqual(as_json["summary"]["overlay_applied"], 1)
        self.assertEqual(as_json["summary"]["overlay_noops"], 1)
        self.assertEqual(as_json["summary"]["overlay_errors"], 1)


class TestRepoOverlayBacklog(unittest.TestCase):
    """Verify the repository's real tools/gw_reconcile/overlay.json against live repo catalogues."""

    def test_repo_overlay_validates_applies_cleanly_and_mission_tactics_is_verbatim(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        entries = load_overlay(DEFAULT_OVERLAY_PATH)

        # 13 Brief 6 backlog entries + 6 Brief 8 backlog entries (3 legacy CSM DP entries retired)
        self.assertEqual(len(entries), 19)

        # Retired legacy CSM Detachment Points entries must NOT be present
        retired_csm_dp = {"Huron's Marauders", "Renegade Raiders", "Creations of Bile"}
        self.assertFalse(
            any(
                e.kind == KIND_FIELD_SET
                and e.catalogue == "Chaos - Chaos Space Marines.json"
                and e.entry in retired_csm_dp
                and e.field == "Detachment Points"
                for e in entries
            ),
            "Retired legacy CSM Detachment Points entries must not be present in overlay.json",
        )

        # Inquisitor Coteaz must deliberately NOT be an entry
        self.assertFalse(
            any("coteaz" in e.entry.lower() for e in entries),
            "Inquisitor Coteaz must not be included in overlay.json",
        )

        # Validate every target against the real repo catalogues
        loaded: dict[str, dict[str, Any]] = {}
        validate_overlay_targets(entries, repo_root, loaded)

        # Assert Black Spear Task Force Mission Tactics matches Deathwatch Support verbatim
        sm_cat = loaded["Imperium - Space Marines.json"]["catalogue"]
        dets = {d["name"]: d for d in collect_catalogue_detachments(sm_cat)}
        dws_mt = next(p for p in dets["Deathwatch Support"]["profiles"] if p["name"] == "Mission Tactics")
        dws_mt_text = next(c["$text"] for c in dws_mt["characteristics"] if c["name"] == "Description")

        bstf_ov = next(
            e
            for e in entries
            if e.kind == KIND_DETACHMENT_ABILITY_ATTACH and e.entry == "Black Spear Task Force"
        )
        self.assertEqual(bstf_ov.ability_name, dws_mt["name"])
        self.assertEqual(bstf_ov.ability_description, dws_mt_text)

        # Apply in memory on deep-copied catalogues: 0 errors, and second pass is 100% noop
        gs_cats = load_gs_categories(repo_root)
        working = {k: copy.deepcopy(v) for k, v in loaded.items()}
        for ov in entries:
            out1, _ = apply_overlay_entry(ov, working[ov.catalogue], gs_categories=gs_cats)
            self.assertIn(out1.status, ("applied", "noop"), f"Unexpected error on {ov}: {out1.detail}")

        # Verify attached text on Black Spear Task Force equals Deathwatch Support's profile verbatim
        bstf_after = next(
            d
            for d in collect_catalogue_detachments(working["Imperium - Space Marines.json"]["catalogue"])
            if d["name"] == "Black Spear Task Force"
        )
        bstf_mt = next(p for p in bstf_after["profiles"] if p["name"] == "Mission Tactics")
        bstf_mt_text = next(c["$text"] for c in bstf_mt["characteristics"] if c["name"] == "Description")
        self.assertEqual(bstf_mt_text, dws_mt_text)

        # Second pass: every single entry must now be noop
        for ov in entries:
            out2, changed2 = apply_overlay_entry(ov, working[ov.catalogue], gs_categories=gs_cats)
            self.assertEqual(out2.status, "noop", f"Expected noop on pass 2 for {ov}, got {out2}")
            self.assertFalse(changed2)

    def test_backlog2_entries_clear_ik_acastus_and_sync_daemon_allies(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        entries = load_overlay(DEFAULT_OVERLAY_PATH)

        expected_keys = {
            (KIND_ENHANCEMENT_CLEAR, "Imperium - Imperial Knights.json", "Acastus Knight Asterius"),
            (KIND_ENHANCEMENT_CLEAR, "Imperium - Imperial Knights.json", "Acastus Knight Porphyrion"),
            (KIND_POINTS_SET, "Chaos - Death Guard.json", "Beasts of Nurgle"),
            (KIND_POINTS_SET, "Chaos - Emperor's Children.json", "Fiends"),
            (KIND_POINTS_SET, "Chaos - Thousand Sons.json", "Blue Horrors"),
            (KIND_POINTS_SET, "Chaos - Thousand Sons.json", "Pink Horrors"),
        }
        present = {(e.kind, e.catalogue, e.entry): e for e in entries}
        self.assertTrue(expected_keys.issubset(present.keys()))

        target_entries = [present[k] for k in sorted(expected_keys)]
        loaded: dict[str, dict[str, Any]] = {}
        validate_overlay_targets(target_entries, repo_root, loaded)

        working = {k: copy.deepcopy(v) for k, v in loaded.items()}
        for ov in target_entries:
            out, _ = apply_overlay_entry(ov, working[ov.catalogue])
            self.assertIn(out.status, ("applied", "noop"), f"Unexpected error on {ov}: {out.detail}")

        # Verify Imperial Knights Acastus entries have no Enhancements link or ELIGIBLE_ENH tag
        ik_units = {
            e["name"]: e
            for e in working["Imperium - Imperial Knights.json"]["catalogue"].get("sharedSelectionEntries", [])
        }
        for name in ("Acastus Knight Asterius", "Acastus Knight Porphyrion"):
            unit = ik_units[name]
            enh_links = [
                el for el in unit.get("entryLinks", []) if el.get("name", "").lower() == "enhancements"
            ]
            self.assertEqual(enh_links, [], f"{name} still has Enhancements entryLink")
            self.assertNotIn("ELIGIBLE_ENH:", unit.get("comment", ""))

        # Verify the 4 cult-legion Daemon ally entries match their overlay points specs
        def _find_unit(cat_name: str, unit_name: str) -> dict[str, Any]:
            return next(
                e
                for e in working[cat_name]["catalogue"].get("sharedSelectionEntries", [])
                if e.get("name") == unit_name
            )

        for cat_name, unit_name in (
            ("Chaos - Death Guard.json", "Beasts of Nurgle"),
            ("Chaos - Emperor's Children.json", "Fiends"),
            ("Chaos - Thousand Sons.json", "Blue Horrors"),
            ("Chaos - Thousand Sons.json", "Pink Horrors"),
        ):
            ov = present[(KIND_POINTS_SET, cat_name, unit_name)]
            assert ov.points is not None
            unit = _find_unit(cat_name, unit_name)
            base_cost = pts_cost(unit)
            assert base_cost is not None
            self.assertEqual(base_cost["value"], ov.points.base)
            if ov.points.bands:
                sc = size_children(unit)
                actual_bands = {sz: base_cost["value"] + pts_cost(child)["value"] for sz, child in sc.items()}
                self.assertEqual(actual_bands, ov.points.bands)
            actual_surcharges = tuple(sorted((cb, m["value"]) for cb, m in tier_modifiers(unit)))
            expected_surcharges = tuple((s.copies_before, s.increment) for s in ov.points.surcharges)
            self.assertEqual(actual_surcharges, expected_surcharges)


class TestOverlaySourceVerdictsMode(unittest.TestCase):
    """Tests for read-only overlay verdict evaluation, CLI, and state file schema."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_verdicts_mode_is_read_only_records_applied_noop_error_and_cli_exits_zero(self) -> None:
        cat_dir = self.root / "raw"
        cat_dir.mkdir()
        _write_json(
            cat_dir / ".wahapedia-state.json",
            {"wahapedia_last_update": "2026-12-15 11:53:37"},
        )
        king = _make_unit(
            "The Silent King",
            "u-tsk",
            420,
            profiles=[
                _make_ability_profile("Relentless March (Aura)", "Old (excluding Monster units) text.", pid="p-1"),
                _make_ability_profile("Other Aura", "Rewritten text without guard.", pid="p-2"),
            ],
            category_links=[{"name": "Frame", "id": "cl-1", "primary": False, "targetId": "b927-8eeb-7cc3-8dec"}],
        )
        nec_path = cat_dir / "Necrons.json"
        _write_json(nec_path, _make_catalogue("Necrons", "cid-nec", units=[king]))
        raw_bytes_before = nec_path.read_bytes()

        ov_path = self.root / "overlay.json"
        _write_json(
            ov_path,
            [
                {
                    "kind": KIND_ABILITY_TEXT_REPLACE,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "ability": "Relentless March (Aura)",
                    "guard": "(excluding Monster units)",
                    "value": "Old text.",
                    "source": "Necrons v1.4",
                    "date": "2026-12-09",
                    "note": "Applies cleanly",
                },
                {
                    "kind": KIND_CATEGORY_ADD,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "category": "Frame",
                    "source": "Test",
                    "date": "2026-12-14",
                    "note": "Already present -> noop",
                },
                {
                    "kind": KIND_ABILITY_TEXT_REPLACE,
                    "catalogue": "Necrons.json",
                    "entry": "The Silent King",
                    "ability": "Other Aura",
                    "guard": "missing guard",
                    "value": "Replacement",
                    "source": "Test",
                    "date": "2026-12-14",
                    "note": "Guard mismatch -> error",
                },
                {
                    "kind": KIND_POINTS_SET,
                    "catalogue": "Missing Catalogue.json",
                    "entry": "Ghost Unit",
                    "points": {"base": 100},
                    "source": "Test",
                    "date": "2026-12-14",
                    "note": "Missing catalogue -> error without aborting",
                },
            ],
        )

        out_path = self.root / "source_verdicts.json"
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            rc = cli_main(
                [
                    "verdicts",
                    "--catalogue-dir",
                    str(cat_dir),
                    "--overlay",
                    str(ov_path),
                    "--output",
                    str(out_path),
                ]
            )

        # Even with per-entry errors, CLI MUST exit 0 so sync does not abort.
        self.assertEqual(rc, 0, stderr_buf.getvalue())
        self.assertEqual(nec_path.read_bytes(), raw_bytes_before, "Verdict mode must never mutate catalogues")
        self.assertTrue(out_path.exists())

        loaded = load_source_verdicts(out_path)
        self.assertEqual(loaded.schema_version, SOURCE_VERDICTS_SCHEMA_VERSION)
        self.assertEqual(loaded.wahapedia_last_update, "2026-12-15 11:53:37")
        self.assertEqual(loaded.counts(), {"total": 4, "applied": 1, "noop": 1, "error": 2})

        k_applied = overlay_entry_key("Necrons.json", KIND_ABILITY_TEXT_REPLACE, "The Silent King", "ability (Relentless March (Aura))")
        k_noop = overlay_entry_key("Necrons.json", KIND_CATEGORY_ADD, "The Silent King", "category (Frame)")
        k_guard_err = overlay_entry_key("Necrons.json", KIND_ABILITY_TEXT_REPLACE, "The Silent King", "ability (Other Aura)")
        k_cat_err = overlay_entry_key("Missing Catalogue.json", KIND_POINTS_SET, "Ghost Unit", "points")

        self.assertEqual(loaded.verdicts[k_applied].status, "applied")
        self.assertEqual(loaded.verdicts[k_noop].status, "noop")
        self.assertEqual(loaded.verdicts[k_guard_err].status, "error")
        self.assertEqual(loaded.verdicts[k_cat_err].status, "error")

    def test_verdicts_cli_stdout_and_malformed_schema_rejection(self) -> None:
        cat_dir = self.root / "cats"
        cat_dir.mkdir()
        _write_json(cat_dir / "Necrons.json", _make_catalogue("Necrons", "cid-nec", units=[_make_unit("Warriors", "u-w", 90)]))
        ov_path = self.root / "overlay.json"
        _write_json(
            ov_path,
            [
                {
                    "kind": KIND_POINTS_SET,
                    "catalogue": "Necrons.json",
                    "entry": "Warriors",
                    "points": {"base": 100},
                    "source": "MFM",
                    "date": "2026-12-15",
                    "note": "90 -> 100",
                }
            ],
        )

        # CLI without --output emits JSON to stdout and honors --wahapedia-last-update
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc = cli_main(
                [
                    "verdicts",
                    "--catalogue-dir",
                    str(cat_dir),
                    "--overlay",
                    str(ov_path),
                    "--wahapedia-last-update",
                    "2026-12-16 00:00:00",
                ]
            )
        self.assertEqual(rc, 0)
        parsed = json.loads(out_buf.getvalue())
        self.assertEqual(parsed["schemaVersion"], 1)
        self.assertEqual(parsed["wahapedia_last_update"], "2026-12-16 00:00:00")
        self.assertEqual(parsed["summary"], {"total": 1, "applied": 1, "noop": 0, "error": 0})

        # Malformed overlay JSON returns non-zero
        bad_ov = self.root / "bad-overlay.json"
        bad_ov.write_text("{not valid json", encoding="utf-8")
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_bad = cli_main(["verdicts", "--catalogue-dir", str(cat_dir), "--overlay", str(bad_ov)])
        self.assertEqual(rc_bad, 1)

        # load_source_verdicts rejects wrong schemaVersion and invalid status
        bad_v1 = self.root / "bad-schema.json"
        _write_json(bad_v1, {"schemaVersion": 99, "wahapedia_last_update": "", "verdicts": {}})
        with self.assertRaises(SourceVerdictsError):
            load_source_verdicts(bad_v1)

        bad_v2 = self.root / "bad-status.json"
        _write_json(
            bad_v2,
            {
                "schemaVersion": 1,
                "wahapedia_last_update": "",
                "verdicts": {"k": {"status": "unknown"}},
            },
        )
        with self.assertRaises(SourceVerdictsError):
            load_source_verdicts(bad_v2)

        # Round-trip determinism
        rep = evaluate_overlay_verdicts(catalogue_dir=cat_dir, overlay_path=ov_path, wahapedia_last_update="2026-12-16 00:00:00")
        p1 = write_source_verdicts(rep, self.root / "v1.json")
        p2 = write_source_verdicts(rep, self.root / "v2.json")
        self.assertEqual(p1.read_bytes(), p2.read_bytes())


if __name__ == "__main__":
    unittest.main()
