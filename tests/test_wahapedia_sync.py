"""Unit and integration tests for the Wahapedia 11e -> BSData JSON sync pipeline."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tools.wahapedia_sync.builder import DatasetIndex, build_catalogues
from tools.wahapedia_sync.config import GAME_SYSTEM_FILENAME
from tools.wahapedia_sync.fetcher import WahapediaDataset, _http_get_bytes
from tools.wahapedia_sync.ids import GameSystemIndex, det_id
from tools.wahapedia_sync.manifest import build_manifest, build_pages_site, write_manifest
from tools.wahapedia_sync.parsers import (
    parse_default_loadout,
    parse_model_costs,
    parse_unit_composition,
    parse_wargear_options,
)
from tools.wahapedia_sync.text_utils import extract_li_items, html_to_inline, html_to_text
from tools.wahapedia_sync.validator import validate_catalogues
from unittest import mock
import urllib.error

REPO_DIR = Path(__file__).resolve().parents[1]


class TestTextUtils(unittest.TestCase):
    def test_html_to_text_cleans_tags_and_lists(self) -> None:
        raw = (
            'Friendly <span class="kwb">ORKS</span> unit:<br>'
            "<ul><li>+3 <b>A</b>.</li><li>+2 <b>S</b>.</li></ul>"
        )
        cleaned = html_to_text(raw)
        self.assertNotIn("<", cleaned)
        self.assertIn("Friendly ORKS unit:", cleaned)
        self.assertIn("- +3 A.", cleaned)
        self.assertIn("- +2 S.", cleaned)

    def test_extract_li_items(self) -> None:
        raw = 'Replace with:<ul class="dsUlC"><li>1 Kombi-rokkit</li><li>1 Kombi-skorcha</li></ul>'
        self.assertEqual(extract_li_items(raw), ["1 Kombi-rokkit", "1 Kombi-skorcha"])

    def test_html_to_inline_normalizes_quotes(self) -> None:
        self.assertEqual(html_to_inline("Boss\u2019 Ammo Runt"), "Boss' Ammo Runt")


class TestParsers(unittest.TestCase):
    def test_parse_model_costs_tiered_and_wargear(self) -> None:
        rows = [
            {"line": "1", "description": "YOUR 1ST TO 2ND UNITS COST", "cost": ""},
            {"line": "2", "description": "5 models", "cost": "115"},
            {"line": "3", "description": "10 models", "cost": "230"},
            {"line": "4", "description": "YOUR 3RD+ UNIT COSTS", "cost": ""},
            {"line": "5", "description": "5 models", "cost": "145"},
            {"line": "6", "description": "10 models", "cost": "260"},
            {"line": "7", "description": "WARGEAR OPTIONS", "cost": ""},
            {"line": "8", "description": "per Paired Krumpas", "cost": "5"},
        ]
        plan = parse_model_costs(rows)
        self.assertEqual(plan.base_cost, 115)
        self.assertEqual([(t.label, t.cost) for t in plan.size_tiers], [("5 models", 115), ("10 models", 230)])
        self.assertEqual(len(plan.copy_surcharges), 1)
        self.assertEqual(plan.copy_surcharges[0].copies_before, 2)
        self.assertEqual(plan.copy_surcharges[0].uniform_delta, 30)
        self.assertEqual(plan.wargear_costs.get("paired krumpas"), 5)

    def test_parse_model_costs_deduplicates_repeated_rows(self) -> None:
        rows = [
            {"line": "1", "description": "YOUR 1ST TO 2ND UNITS COST", "cost": ""},
            {"line": "1", "description": "YOUR 1ST TO 2ND UNITS COST", "cost": ""},
            {"line": "2", "description": "5 models", "cost": "170"},
            {"line": "2", "description": "5 models", "cost": "170"},
            {"line": "3", "description": "YOUR 3RD+ UNIT COSTS", "cost": ""},
            {"line": "4", "description": "5 models", "cost": "210"},
        ]
        plan = parse_model_costs(rows)
        self.assertEqual(len(plan.size_tiers), 1)
        self.assertEqual(plan.base_cost, 170)
        self.assertEqual(plan.copy_surcharges[0].uniform_delta, 40)

    def test_parse_unit_composition(self) -> None:
        rows = [
            {"line": "1", "description": "1-2 Nob models"},
            {"line": "2", "description": "9-18 Boy models"},
        ]
        slots = parse_unit_composition(rows)
        self.assertEqual(len(slots), 2)
        self.assertEqual((slots[0].min_models, slots[0].max_models, slots[0].model_name), (1, 2, "Nob"))
        self.assertEqual((slots[1].min_models, slots[1].max_models, slots[1].model_name), (9, 18, "Boy"))

    def test_parse_default_loadout(self) -> None:
        raw = "This model is equipped with: 1 Kustom Choppa; 1 Kustom Shoota."
        loadout = parse_default_loadout(raw)
        self.assertEqual(loadout["This model"], ["Kustom Choppa", "Kustom Shoota"])

    def test_parse_wargear_options(self) -> None:
        rows = [
            {"line": "1", "description": "This model\u2019s Kustom Choppa can be replaced with 1 Power Klaw."},
            {
                "line": "2",
                "description": (
                    'This model\u2019s Kustom Shoota can be replaced with one of the following:'
                    '<ul class="dsUlC"><li>1 Kombi-rokkit</li><li>1 Kombi-skorcha</li></ul>'
                ),
            },
            {"line": "3", "description": "For every 10 models in this unit, 1 Boy model can have their Shoota replaced with 1 Big Shoota."},
            {"line": "4", "description": "This model can be equipped with 1 Attack Squig."},
            {"line": "5", "description": "* This model cannot have duplicates of these pieces of wargear."},
        ]
        opts = parse_wargear_options(rows)
        self.assertEqual([o.kind for o in opts], ["replace_single", "replace_choice", "replace_single", "equip_single", "note"])
        self.assertEqual(opts[0].replaced_weapons, ("Kustom Choppa",))
        self.assertEqual(opts[0].choices[0].weapon_names, ("Power Klaw",))
        self.assertEqual(len(opts[1].choices), 2)
        self.assertEqual((opts[2].scope, opts[2].ratio_per, opts[2].max_count), ("ratio", 10, 1))
        self.assertEqual(opts[3].choices[0].weapon_names, ("Attack Squig",))

    def test_parse_wargear_ratio_variants(self) -> None:
        rows = [
            # "in the unit" + digit count (Corsair Skyreavers wording)
            {"line": "1", "description": "For every 5 models in the unit, up to 2 Skyreaver models can each have their shuriken pistol and Corsair blade replaced with one of the following:<ul><li>1 blaster</li><li>1 shredder</li></ul>"},
            # spelled-out count (Tempestus Scions wording)
            {"line": "2", "description": "For every 5 models in this unit, up to two Tempestus Scions can each have their hot-shot lasgun replaced with one of the following:<ul><li>1 flamer</li><li>1 grenade launcher</li></ul>"},
            # spelled-out "one" + possessive (Kroot Carnivores wording)
            {"line": "3", "description": "For every 10 models in this unit, one Kroot Carnivore\u2019s Kroot rifle can be replaced with 1 Tanglebomb launcher."},
            # unit-level subject, count lives in the tail (Dragon Knights wording)
            {"line": "4", "description": "For every 3 models in this unit, this unit can be equipped with 2 Drakolithe."},
            # ratio equip-choice (Reavers wording)
            {"line": "5", "description": "For every 3 models in this unit, 1 model can be equipped with one of the following:<ul><li>1 cluster caltrops</li><li>1 grav-talon</li></ul>"},
            # genuine flat cap: no per-size wording, must NOT become ratio
            {"line": "6", "description": "1 Deathwatch Veteran model can have their Boltgun and Power Weapon replaced with 1 Black Shield Blades."},
        ]
        opts = parse_wargear_options(rows)
        self.assertEqual(
            [o.kind for o in opts],
            ["replace_choice", "replace_choice", "replace_single", "equip_single", "equip_choice", "replace_single"],
        )
        self.assertEqual((opts[0].scope, opts[0].ratio_per, opts[0].max_count), ("ratio", 5, 2))
        self.assertEqual((opts[1].scope, opts[1].ratio_per, opts[1].max_count), ("ratio", 5, 2))
        self.assertEqual((opts[2].scope, opts[2].ratio_per, opts[2].max_count), ("ratio", 10, 1))
        self.assertEqual((opts[3].scope, opts[3].ratio_per, opts[3].max_count), ("ratio", 3, None))
        self.assertEqual((opts[4].scope, opts[4].ratio_per, opts[4].max_count), ("ratio", 3, 1))
        self.assertEqual((opts[5].scope, opts[5].max_count), ("up_to", 1))


class TestBuilderAndValidator(unittest.TestCase):
    def _sample_dataset(self) -> WahapediaDataset:
        return WahapediaDataset(
            last_update="2026-11-22 19:48:33",
            factions=[{"id": "ORK", "name": "Orks", "link": ""}],
            sources=[
                {"id": "S1", "name": "Orks", "type": "App", "edition": "11", "version": "1", "errata_date": "", "errata_link": ""},
                {"id": "S2", "name": "Orks Legends", "type": "Faction Pack", "edition": "11", "version": "1", "errata_date": "", "errata_link": ""},
            ],
            datasheets=[
                {
                    "id": "DS1", "name": "Warboss", "faction_id": "ORK", "source_id": "S1",
                    "legend": "", "role": "Infantry Character",
                    "loadout": "This model is equipped with: 1 Kustom Choppa; 1 Kustom Shoota.",
                    "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "This model can be attached to:", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
                {
                    "id": "DS2", "name": "Boyz", "faction_id": "ORK", "source_id": "S1",
                    "legend": "", "role": "Battleline",
                    "loadout": "Every Boy is equipped with: 1 Choppa; 1 Shoota.",
                    "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
                {
                    "id": "DS3", "name": "Boss Zagstruk", "faction_id": "ORK", "source_id": "S2",
                    "legend": "", "role": "Infantry Epic Hero",
                    "loadout": "", "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
            ],
            datasheets_abilities=[
                {"datasheet_id": "DS1", "line": "1", "ability_id": "AB1", "model": "", "name": "", "description": "", "type": "Core", "parameter": ""},
                {"datasheet_id": "DS1", "line": "2", "ability_id": "", "model": "", "name": "Might Is Right", "description": "<b>+3 A</b> on charge.", "type": "Datasheet", "parameter": ""},
            ],
            datasheets_keywords=[
                {"datasheet_id": "DS1", "keyword": "Infantry", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS1", "keyword": "Character", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS1", "keyword": "Orks", "model": "", "is_faction_keyword": "true"},
                {"datasheet_id": "DS2", "keyword": "Battleline", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS2", "keyword": "Infantry", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS2", "keyword": "Orks", "model": "", "is_faction_keyword": "true"},
                {"datasheet_id": "DS3", "keyword": "Epic Hero", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS3", "keyword": "Character", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS3", "keyword": "Orks", "model": "", "is_faction_keyword": "true"},
            ],
            datasheets_models=[
                {"datasheet_id": "DS1", "line": "1", "name": "Warboss", "M": '6"', "T": "6", "Sv": "4+", "inv_sv": "5", "inv_sv_descr": "", "W": "6", "Ld": "6+", "OC": "1", "base_size": "40mm", "base_size_descr": ""},
                {"datasheet_id": "DS2", "line": "1", "name": "Boy", "M": '6"', "T": "5", "Sv": "5+", "inv_sv": "-", "inv_sv_descr": "", "W": "1", "Ld": "7+", "OC": "2", "base_size": "32mm", "base_size_descr": ""},
                {"datasheet_id": "DS3", "line": "1", "name": "Boss Zagstruk", "M": '12"', "T": "5", "Sv": "4+", "inv_sv": "5", "inv_sv_descr": "", "W": "5", "Ld": "6+", "OC": "1", "base_size": "40mm", "base_size_descr": ""},
            ],
            datasheets_options=[
                {"datasheet_id": "DS1", "line": "1", "button": "", "description": "This model's Kustom Choppa can be replaced with 1 Power Klaw."},
            ],
            datasheets_wargear=[
                {"datasheet_id": "DS1", "line": "1", "line_in_wargear": "1", "dice": "", "name": "Kustom Choppa", "description": "", "range": "Melee", "type": "Melee", "A": "6", "BS_WS": "2", "S": "6", "AP": "-1", "D": "2"},
                {"datasheet_id": "DS1", "line": "2", "line_in_wargear": "1", "dice": "", "name": "Power Klaw", "description": "", "range": "Melee", "type": "Melee", "A": "4", "BS_WS": "3", "S": "10", "AP": "-2", "D": "2"},
                {"datasheet_id": "DS1", "line": "3", "line_in_wargear": "1", "dice": "", "name": "Kustom Shoota", "description": "Rapid Fire 2", "range": "18", "type": "Ranged", "A": "4", "BS_WS": "5", "S": "4", "AP": "0", "D": "1"},
            ],
            datasheets_unit_composition=[
                {"datasheet_id": "DS1", "line": "1", "description": "1 Warboss model"},
                {"datasheet_id": "DS2", "line": "1", "description": "10-20 Boy models"},
                {"datasheet_id": "DS3", "line": "1", "description": "1 Boss Zagstruk model"},
            ],
            datasheets_models_cost=[
                {"datasheet_id": "DS1", "line": "1", "description": "YOUR UNIT COSTS", "cost": ""},
                {"datasheet_id": "DS1", "line": "2", "description": "1 model", "cost": "100"},
                {"datasheet_id": "DS1", "line": "3", "description": "WARGEAR OPTIONS", "cost": ""},
                {"datasheet_id": "DS1", "line": "4", "description": "per Power Klaw", "cost": "10"},
                {"datasheet_id": "DS2", "line": "1", "description": "YOUR 1ST TO 3RD UNITS COST", "cost": ""},
                {"datasheet_id": "DS2", "line": "2", "description": "10 models", "cost": "85"},
                {"datasheet_id": "DS2", "line": "3", "description": "20 models", "cost": "170"},
                {"datasheet_id": "DS2", "line": "4", "description": "YOUR 4TH+ UNIT COSTS", "cost": ""},
                {"datasheet_id": "DS2", "line": "5", "description": "10 models", "cost": "95"},
                {"datasheet_id": "DS2", "line": "6", "description": "20 models", "cost": "180"},
                {"datasheet_id": "DS3", "line": "1", "description": "1 model", "cost": "90"},
            ],
            datasheets_stratagems=[],
            datasheets_enhancements=[],
            datasheets_detachment_abilities=[],
            datasheets_leader=[{"leader_id": "DS1", "attached_id": "DS2"}],
            stratagems=[{"id": "ST1", "faction_id": "ORK", "name": "Unbridled Carnage", "type": "Battle Tactic", "cp_cost": "1", "legend": "", "turn": "Either", "phase": "Fight", "description": "Crit hits on 5+.", "detachment": "War Horde", "detachment_id": "DET1"}],
            abilities=[{"id": "AB1", "name": "Leader", "legend": "", "faction_id": "", "description": "Can lead a unit."}],
            enhancements=[{"id": "ENH1", "faction_id": "ORK", "name": "Follow Me Ladz", "legend": "", "description": "+2\" Move.", "cost": "25", "detachment": "War Horde", "detachment_id": "DET1", "upgrade": "false", "support_leader": ""}],
            enhancements_wargear=[],
            detachment_abilities=[{"id": "DAB1", "faction_id": "ORK", "name": "Get Stuck In", "legend": "", "description": "Sustained Hits 1 in melee.", "detachment": "War Horde", "detachment_id": "DET1"}],
            detachments=[{"id": "DET1", "faction_id": "ORK", "name": "War Horde", "legend": "", "type": "", "dp": "3", "force_disposition": "Take and Hold, Purge the Foe"}],
            detachments_chapter_dp=[],
        )

    def test_build_validate_and_determinism(self) -> None:
        gs = GameSystemIndex.from_file(REPO_DIR / GAME_SYSTEM_FILENAME)
        ds = self._sample_dataset()

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            for tmp in (tmp1, tmp2):
                p = Path(tmp)
                shutil.copy(REPO_DIR / GAME_SYSTEM_FILENAME, p / GAME_SYSTEM_FILENAME)
                shutil.copy(REPO_DIR / "Unaligned Forces.json", p / "Unaligned Forces.json")
                build_catalogues(ds, p, gs, filter_filenames={"Orks.json"}, write=True)

            raw1 = (Path(tmp1) / "Orks.json").read_text(encoding="utf-8")
            raw2 = (Path(tmp2) / "Orks.json").read_text(encoding="utf-8")
            self.assertEqual(raw1, raw2, "Build output must be deterministic")

            results = validate_catalogues(Path(tmp1), gs, filenames=["Orks.json"])
            self.assertEqual(results[0].errors, [])
            self.assertEqual(results[0].unit_count, 3)

            cat = json.loads(raw1)["catalogue"]
            self.assertEqual(cat["id"], "a55f-b7b3-6c65-a05f")
            # Check Warboss paid wargear option & Leader association (min: 0)
            warboss = next(e for e in cat["sharedSelectionEntries"] if e["name"] == "Warboss")
            self.assertEqual(warboss["associations"][0]["label"], "Leader")
            self.assertEqual(warboss["associations"][0]["min"], 0)
            wg_root = next(g for g in warboss["selectionEntryGroups"] if g["name"] == "Wargear")
            swap_grp = wg_root["selectionEntryGroups"][0]
            klaw = next(x for x in swap_grp["selectionEntries"] if x["name"] == "Power Klaw")
            klaw_pts = next(c["value"] for c in klaw["costs"] if c["name"] == "pts")
            self.assertEqual(klaw_pts, 10)

            # Check Boyz Unit Size group & 11e 4th+ unit surcharge
            boyz = next(e for e in cat["sharedSelectionEntries"] if e["name"] == "Boyz")
            size_grp = next(g for g in boyz["selectionEntryGroups"] if g["name"] == "Unit Size")
            self.assertEqual(len(size_grp["selectionEntries"]), 2)
            surcharge_mods = [m for m in boyz["modifiers"] if m["type"] == "increment"]
            self.assertEqual(len(surcharge_mods), 1)
            self.assertEqual(surcharge_mods[0]["value"], 10)

            # Check Legends unit naming & hidden modifier
            zag = next(e for e in cat["sharedSelectionEntries"] if "Zagstruk" in e["name"])
            self.assertIn("[Legends]", zag["name"])
            self.assertTrue(any(m["field"] == "hidden" for m in zag.get("modifiers", [])))

            # Check Detachment DP & Force Disposition
            det_grp = next(g for g in cat["sharedSelectionEntryGroups"] if g["name"] == "Detachment")
            wh = det_grp["selectionEntries"][0]
            dp_cost = next(c["value"] for c in wh["costs"] if c["name"] == "Detachment Points")
            self.assertEqual(dp_cost, 3)
            cat_names = {c["name"] for c in wh["categoryLinks"]}
            self.assertIn("Take and Hold", cat_names)
            self.assertIn("3DP Detachment", cat_names)

    def test_ratio_wargear_options_have_no_flat_max(self) -> None:
        """Ratio ("for every N models") options scale with unit size, so the
        builder must not cap them at the per-N allowance; genuine per-unit
        caps keep their max."""
        gs = GameSystemIndex.from_file(REPO_DIR / GAME_SYSTEM_FILENAME)
        ds = self._sample_dataset()
        ds.datasheets_options.append(
            {"datasheet_id": "DS2", "line": "1", "button": "", "description": "For every 10 models in this unit, 1 Boy model can have their Shoota replaced with 1 Big Shoota."}
        )
        ds.datasheets_options.append(
            {"datasheet_id": "DS2", "line": "2", "button": "", "description": "1 Boy model can have their Shoota replaced with 1 Rokkit Launcha."}
        )
        for line, name, rng, a, bs in [
            ("4", "Shoota", "18", "2", "5"),
            ("5", "Big Shoota", "36", "3", "5"),
            ("6", "Rokkit Launcha", "24", "1", "5"),
        ]:
            ds.datasheets_wargear.append(
                {"datasheet_id": "DS2", "line": line, "line_in_wargear": "1", "dice": "", "name": name, "description": "", "range": rng, "type": "Ranged", "A": a, "BS_WS": bs, "S": "4", "AP": "0", "D": "1"}
            )

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            shutil.copy(REPO_DIR / GAME_SYSTEM_FILENAME, p / GAME_SYSTEM_FILENAME)
            shutil.copy(REPO_DIR / "Unaligned Forces.json", p / "Unaligned Forces.json")
            build_catalogues(ds, p, gs, filter_filenames={"Orks.json"}, write=True)
            cat = json.loads((p / "Orks.json").read_text(encoding="utf-8"))["catalogue"]

        boyz = next(e for e in cat["sharedSelectionEntries"] if e["name"] == "Boyz")

        def find_entry(node, name):
            if isinstance(node, dict):
                if node.get("name") == name and node.get("type") == "upgrade":
                    return node
                for v in node.values():
                    hit = find_entry(v, name)
                    if hit is not None:
                        return hit
            elif isinstance(node, list):
                for v in node:
                    hit = find_entry(v, name)
                    if hit is not None:
                        return hit
            return None

        def max_values(entry):
            return [c["value"] for c in (entry.get("constraints") or []) if c.get("type") == "max"]

        big_shoota = find_entry(boyz, "Big Shoota")
        self.assertIsNotNone(big_shoota)
        self.assertEqual(max_values(big_shoota), [], "ratio option must not carry a flat max")

        rokkit = find_entry(boyz, "Rokkit Launcha")
        self.assertIsNotNone(rokkit)
        self.assertEqual(max_values(rokkit), [1], "genuine 1-per-unit cap must keep its max")

    def test_det_id_format(self) -> None:
        gid = det_id("a", "b", "c")
        self.assertRegex(gid, r"^[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}$")

    def test_manifest_and_pages_bundle(self) -> None:
        gs = GameSystemIndex.from_file(REPO_DIR / GAME_SYSTEM_FILENAME)
        ds = self._sample_dataset()

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            shutil.copy(REPO_DIR / GAME_SYSTEM_FILENAME, p / GAME_SYSTEM_FILENAME)
            shutil.copy(REPO_DIR / "Unaligned Forces.json", p / "Unaligned Forces.json")
            build_catalogues(ds, p, gs, filter_filenames={"Orks.json"}, write=True)

            manifest = write_manifest(p)
            self.assertEqual(manifest["schemaVersion"], 1)
            self.assertEqual(manifest["gameSystem"]["filename"], GAME_SYSTEM_FILENAME)
            self.assertEqual(len(manifest["gameSystem"]["sha256"]), 64)
            orks_m = next(c for c in manifest["catalogues"] if c["filename"] == "Orks.json")
            self.assertEqual(orks_m["unitCount"], 3)
            self.assertEqual(orks_m["detachmentCount"], 1)
            self.assertEqual(orks_m["enhancementCount"], 1)
            self.assertEqual(build_manifest(p), manifest)

            pub = p / "public"
            build_pages_site(p, pub)
            self.assertTrue((pub / "index.json").exists())
            self.assertTrue((pub / "index.html").exists())
            self.assertTrue((pub / "Orks.json").exists())
            self.assertTrue((pub / GAME_SYSTEM_FILENAME).exists())
            self.assertIn("Powered by Wahapedia", (pub / "index.html").read_text(encoding="utf-8"))

    def test_http_get_bytes_retries_transient_errors(self) -> None:
        class _Resp:
            def __enter__(self) -> "_Resp":
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return b"ok"

        calls = {"n": 0}

        def fake_urlopen(req: object, timeout: int = 30) -> _Resp:
            calls["n"] += 1
            if calls["n"] < 2:
                raise urllib.error.URLError("transient")
            return _Resp()

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            data = _http_get_bytes("https://example.invalid/test.csv", retries=3, backoff=0.0)
        self.assertEqual(data, b"ok")
        self.assertEqual(calls["n"], 2)

    def test_build_marks_allied_stub_category_and_stats(self) -> None:
        gs = GameSystemIndex.from_file(REPO_DIR / GAME_SYSTEM_FILENAME)
        ds = WahapediaDataset(
            last_update="2026-11-22 19:48:33",
            factions=[
                {"id": "ORK", "name": "Orks", "link": ""},
                {"id": "CSM", "name": "Chaos Space Marines", "link": ""},
            ],
            sources=[
                {"id": "S1", "name": "Orks", "type": "App", "edition": "11", "version": "1", "errata_date": "", "errata_link": ""},
                {"id": "S2", "name": "Chaos Space Marines", "type": "App", "edition": "11", "version": "1", "errata_date": "", "errata_link": ""},
            ],
            datasheets=[
                {
                    "id": "DS_STUB", "name": "Legionaries", "faction_id": "ORK", "source_id": "S1",
                    "legend": "", "role": "Battleline",
                    "loadout": "Every model is equipped with: 1 Boltgun.",
                    "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
                {
                    "id": "DS_NATIVE", "name": "Boyz", "faction_id": "ORK", "source_id": "S1",
                    "legend": "", "role": "Battleline",
                    "loadout": "Every Boy is equipped with: 1 Choppa; 1 Shoota.",
                    "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
                {
                    "id": "DS_HOME", "name": "Legionaries", "faction_id": "CSM", "source_id": "S2",
                    "legend": "Traitor Astartes veterans of the Long War.", "role": "Battleline",
                    "loadout": "Every model is equipped with: 1 Boltgun.",
                    "transport": "", "virtual": "false", "is_support": "false",
                    "leader_head": "", "leader_footer": "",
                    "damaged_w": "", "damaged_description": "", "link": "",
                },
            ],
            datasheets_abilities=[],
            datasheets_keywords=[
                {"datasheet_id": "DS_STUB", "keyword": "Battleline", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS_STUB", "keyword": "Infantry", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS_STUB", "keyword": "Orks", "model": "", "is_faction_keyword": "true"},
                {"datasheet_id": "DS_NATIVE", "keyword": "Battleline", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS_NATIVE", "keyword": "Infantry", "model": "", "is_faction_keyword": "false"},
                {"datasheet_id": "DS_NATIVE", "keyword": "Orks", "model": "", "is_faction_keyword": "true"},
            ],
            datasheets_models=[
                {"datasheet_id": "DS_STUB", "line": "1", "name": "Legionary", "M": '6"', "T": "4", "Sv": "3+", "inv_sv": "-", "inv_sv_descr": "", "W": "2", "Ld": "6+", "OC": "2", "base_size": "32mm", "base_size_descr": ""},
                {"datasheet_id": "DS_NATIVE", "line": "1", "name": "Boy", "M": '6"', "T": "5", "Sv": "5+", "inv_sv": "-", "inv_sv_descr": "", "W": "1", "Ld": "7+", "OC": "2", "base_size": "32mm", "base_size_descr": ""},
            ],
            datasheets_options=[],
            datasheets_wargear=[],
            datasheets_unit_composition=[
                {"datasheet_id": "DS_STUB", "line": "1", "description": "5 Legionary models"},
                {"datasheet_id": "DS_NATIVE", "line": "1", "description": "10 Boy models"},
            ],
            datasheets_models_cost=[
                {"datasheet_id": "DS_STUB", "line": "1", "description": "5 models", "cost": "90"},
                {"datasheet_id": "DS_NATIVE", "line": "1", "description": "10 models", "cost": "85"},
            ],
            datasheets_stratagems=[],
            datasheets_enhancements=[],
            datasheets_detachment_abilities=[],
            datasheets_leader=[],
            stratagems=[],
            abilities=[],
            enhancements=[],
            enhancements_wargear=[],
            detachment_abilities=[],
            detachments=[],
            detachments_chapter_dp=[],
        )

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            shutil.copy(REPO_DIR / GAME_SYSTEM_FILENAME, p / GAME_SYSTEM_FILENAME)
            shutil.copy(REPO_DIR / "Unaligned Forces.json", p / "Unaligned Forces.json")
            stats = build_catalogues(ds, p, gs, filter_filenames={"Orks.json"}, write=True)

            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0].units, 2)
            self.assertEqual(stats[0].stub_units, 1)

            results = validate_catalogues(p, gs, filenames=["Orks.json"])
            self.assertEqual(results[0].errors, [])

            cat = json.loads((p / "Orks.json").read_text(encoding="utf-8"))["catalogue"]
            cat_entry_names = {ce["name"] for ce in cat.get("categoryEntries", [])}
            self.assertIn("Allied Stub", cat_entry_names)

            stub_entry = next(e for e in cat["sharedSelectionEntries"] if e["name"] == "Legionaries")
            native_entry = next(e for e in cat["sharedSelectionEntries"] if e["name"] == "Boyz")

            stub_links = {cl["name"]: cl for cl in stub_entry["categoryLinks"]}
            self.assertIn("Allied Stub", stub_links)
            self.assertFalse(stub_links["Allied Stub"]["primary"])

            native_link_names = {cl["name"] for cl in native_entry["categoryLinks"]}
            self.assertNotIn("Allied Stub", native_link_names)


class TestStubClassification(unittest.TestCase):
    def _minimal_dataset(self, datasheets: list[dict[str, str]]) -> WahapediaDataset:
        return WahapediaDataset(
            last_update="2026-11-22 19:48:33",
            factions=[],
            sources=[],
            datasheets=datasheets,
            datasheets_abilities=[],
            datasheets_keywords=[],
            datasheets_models=[],
            datasheets_options=[],
            datasheets_wargear=[],
            datasheets_unit_composition=[],
            datasheets_models_cost=[],
            datasheets_stratagems=[],
            datasheets_enhancements=[],
            datasheets_detachment_abilities=[],
            datasheets_leader=[],
            stratagems=[],
            abilities=[],
            enhancements=[],
            enhancements_wargear=[],
            detachment_abilities=[],
            detachments=[],
            detachments_chapter_dp=[],
        )

    def test_stub_detected_for_empty_legend_with_foreign_home(self) -> None:
        stub_row = {"id": "DS_CD", "name": "Legionaries", "faction_id": "CD", "legend": ""}
        home_row = {"id": "DS_CSM", "name": "Legionaries", "faction_id": "CSM", "legend": "Traitor Astartes veterans."}
        stub_quoted = {"id": "DS_CD_Q", "name": "Khorne\u2019s Chosen", "faction_id": "CD", "legend": ""}
        home_quoted = {"id": "DS_CSM_Q", "name": "khorne's chosen", "faction_id": "CSM", "legend": "Champions of Khorne."}
        idx = DatasetIndex(self._minimal_dataset([stub_row, home_row, stub_quoted, home_quoted]))

        self.assertTrue(idx.is_stub(stub_row))
        self.assertFalse(idx.is_stub(home_row))
        self.assertTrue(idx.is_stub(stub_quoted))
        self.assertFalse(idx.is_stub(home_quoted))

    def test_empty_legend_without_home_stays_native(self) -> None:
        anggrath = {"id": "DS_ANG", "name": "An'ggrath the Unbound", "faction_id": "CD", "legend": ""}
        idx = DatasetIndex(self._minimal_dataset([anggrath]))

        self.assertFalse(idx.is_stub(anggrath))

    def test_full_cross_faction_rows_are_not_stubs(self) -> None:
        bl_cd = {"id": "DS_BL_CD", "name": "Bloodletters", "faction_id": "CD", "legend": "Lesser Daemons of Khorne."}
        bl_we = {"id": "DS_BL_WE", "name": "Bloodletters", "faction_id": "WE", "legend": "Lesser Daemons of Khorne."}
        idx = DatasetIndex(self._minimal_dataset([bl_cd, bl_we]))

        self.assertFalse(idx.is_stub(bl_cd))
        self.assertFalse(idx.is_stub(bl_we))

    def test_missing_keys_and_missing_home_do_not_crash(self) -> None:
        orphan = {"id": "DS_ORPHAN", "name": "Unlisted Unit", "faction_id": "CD"}
        missing_id = {"name": "Legionaries", "faction_id": "CD", "legend": ""}
        home_row = {"id": "DS_CSM", "name": "Legionaries", "faction_id": "CSM", "legend": "Traitor Astartes."}
        idx = DatasetIndex(self._minimal_dataset([orphan, missing_id, home_row, {}]))

        self.assertFalse(idx.is_stub(orphan))
        self.assertFalse(idx.is_stub(missing_id))
        self.assertFalse(idx.is_stub({}))
        self.assertFalse(idx.is_stub({"id": "NON_EXISTENT"}))

    def test_distinct_names_not_matched_as_stub(self) -> None:
        firearms = {"id": "DS_CMF", "name": "Cultist Mob with Firearms", "faction_id": "CD", "legend": ""}
        mob = {"id": "DS_CM", "name": "Cultist Mob", "faction_id": "CSM", "legend": "Mortal fanatics."}
        idx = DatasetIndex(self._minimal_dataset([firearms, mob]))

        self.assertFalse(idx.is_stub(firearms))
        self.assertFalse(idx.is_stub(mob))

    def test_whitespace_only_legend_counts_as_empty(self) -> None:
        ws_stub = {"id": "DS_WS", "name": "Legionaries", "faction_id": "CD", "legend": "   \t\n  "}
        home_row = {"id": "DS_CSM", "name": "Legionaries", "faction_id": "CSM", "legend": "Traitor Astartes."}
        idx = DatasetIndex(self._minimal_dataset([ws_stub, home_row]))

        self.assertTrue(idx.is_stub(ws_stub))
        self.assertFalse(idx.is_stub(home_row))

    def test_same_faction_full_row_is_not_stub(self) -> None:
        same_empty = {"id": "DS_E", "name": "Cultist Mob", "faction_id": "CSM", "legend": ""}
        same_full = {"id": "DS_F", "name": "Cultist Mob", "faction_id": "CSM", "legend": "Mortal fanatics."}
        idx = DatasetIndex(self._minimal_dataset([same_empty, same_full]))

        self.assertFalse(idx.is_stub(same_empty))
        self.assertFalse(idx.is_stub(same_full))


if __name__ == "__main__":
    unittest.main()
