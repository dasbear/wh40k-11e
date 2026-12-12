"""Unit tests for tools.gw_reconcile using real HTML excerpts from reference/gw-dec10/."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tools.gw_reconcile.__main__ import main as cli_main
from tools.gw_reconcile.config import (
    DP_COST_TYPE_ID,
    PTS_COST_TYPE_ID,
    THREE_DP_CATEGORY_ID,
    THREE_DP_CATEGORY_NAME,
    TOTAL_FAILURE_BANNER,
    CatalogueMapping,
)
from tools.gw_reconcile.fetcher import GWFetchError, fetch_faction_page
from tools.gw_reconcile.overlay import OverlayConfigError
from tools.gw_reconcile.parser import GWParseError, parse_gw_page, parse_points_text, parse_size_label
from tools.gw_reconcile.reconciler import run_reconcile
from tools.gw_reconcile.reporter import (
    JSON_REPORT_FILENAME,
    MD_REPORT_FILENAME,
    format_stdout_summary,
    render_markdown_report,
    write_reports,
)

# ---------------------------------------------------------------------------
# Real HTML card excerpts extracted verbatim from reference/gw-dec10/*.html
# ---------------------------------------------------------------------------

CD_DET_BLOOD_LEGION = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="flex flex-row justify-between bg-slate-500 px-1 py-0.5 font-bold text-white dark:bg-slate-800">'
    '<span class="text-xl break-all">BLOOD LEGION</span>'
    '<span class="self-end pl-2 text-sm">2DP</span></div>'
    '<div class="m-0 px-1 py-0.5 font-bold text-white" style="background-color:#8B1B1B">PURGE THE FOE</div>'
    '<div class="space-y-1">'
    '<div class="text-foreground bg-slate-200 px-1 py-0.5 font-bold dark:bg-slate-600">ENHANCEMENTS</div>'
    '<ul class="leaders">'
    '<li><div class="flex flex-row justify-between"><span>Brazenmaw</span><span>15 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Fury’s Cage</span><span>20 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Gateway Unto Damnation</span><span>10 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Slaughterthirst</span><span>25 pts</span></div></li>'
    '</ul></div></div>'
)

CD_UNIT_BEASTS = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="bg-slate-500 px-1 py-0.5 text-xl font-bold text-white dark:bg-slate-800">BEASTS OF NURGLE</div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR UNIT COSTS</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>1 model</span><span>80 pts</span></li>'
    '<li><span>2 models</span><span>150 pts</span></li>'
    '</ul></div></div>'
)

CD_UNIT_BLOODCRUSHERS = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="bg-slate-500 px-1 py-0.5 text-xl font-bold text-white dark:bg-slate-800">BLOODCRUSHERS</div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 1ST TO 2ND UNITS COST</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>3 models</span><span>95 pts</span></li>'
    '<li><span>6 models</span><span>210 pts</span></li>'
    '</ul></div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 3RD + UNIT COSTS</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>3 models</span><span>135 pts</span></li>'
    '<li><span>6 models</span><span>250 pts</span></li>'
    '</ul></div></div>'
)

CD_UNIT_BLOODLETTERS = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="flex flex-row justify-between bg-emerald-600 px-1 py-0.5 font-bold text-white">'
    '<span class="keep-all text-xl">BLOODLETTERS</span>'
    '<span class="self-end pl-2 text-sm text-nowrap">▼</span></div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR UNIT COSTS</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>10 models</span><span class="text-emerald-600 dark:text-emerald-400">▼ (-10) 100 pts</span></li>'
    '</ul></div></div>'
)

CK_DET_INFERNAL = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="flex flex-row justify-between bg-slate-500 px-1 py-0.5 font-bold text-white dark:bg-slate-800">'
    '<span class="text-xl break-all">INFERNAL LANCE</span>'
    '<span class="self-end pl-2 text-sm">3DP</span></div>'
    '<div class="m-0 px-1 py-0.5 font-bold text-white" style="background-color:#B8860A">PRIORITY ASSETS</div>'
    '<div class="m-0 px-1 py-0.5 font-bold text-white" style="background-color:#8B1B1B">PURGE THE FOE</div>'
    '<div class="space-y-1">'
    '<div class="text-foreground bg-slate-200 px-1 py-0.5 font-bold dark:bg-slate-600">ENHANCEMENTS</div>'
    '<ul class="leaders">'
    '<li><div class="flex flex-row justify-between"><span>Bestial Aspect</span><span>30 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Blasphemous Engine</span>'
    '<span class="text-emerald-600 dark:text-emerald-400">▼ (-10) 25 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Fleshmetal Fusion</span><span>35 pts</span></div></li>'
    '<li><div class="flex flex-row justify-between"><span>Knight Diabolus</span><span>25 pts</span></div></li>'
    '</ul></div></div>'
)

CK_UNIT_DESPOILER = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="bg-slate-500 px-1 py-0.5 text-xl font-bold text-white dark:bg-slate-800">KNIGHT DESPOILER</div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 1ST UNIT COSTS</div>'
    '<ul class="leaders bg-yellow"><li><span>1 model</span><span>360 pts</span></li></ul></div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 2ND + UNIT COSTS</div>'
    '<ul class="leaders bg-yellow"><li><span>1 model</span><span>390 pts</span></li></ul></div>'
    '<div class="space-y-1">'
    '<div class="flex flex-row justify-between bg-slate-200 px-1 py-0.5 font-bold dark:bg-slate-600">'
    '<span>WARGEAR OPTIONS</span><img alt="" src="/cog.svg"/></div>'
    '<div><ul class="leaders">'
    '<li><span>per Despoiler gatling cannon</span><span>25 pts</span></li>'
    '<li><span>per Despoiler battle cannon</span><span>10 pts</span></li>'
    '</ul></div></div></div>'
)

CK_UNIT_TYRANT = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="flex flex-row justify-between bg-red-500 px-1 py-0.5 font-bold text-white">'
    '<span class="keep-all text-xl">KNIGHT TYRANT</span>'
    '<span class="self-end pl-2 text-sm text-nowrap">▲</span></div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 1ST UNIT COSTS</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>1 model</span><span class="text-red-500 dark:text-red-400">▲ (+10) 400 pts</span></li>'
    '</ul></div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR 2ND + UNIT COSTS</div>'
    '<ul class="leaders bg-yellow">'
    '<li><span>1 model</span><span class="text-red-500 dark:text-red-400">▲ (+10) 420 pts</span></li>'
    '</ul></div></div>'
)

CK_UNIT_BRIGAND = (
    '<div class="m-1 flex flex-col space-y-1 print:break-inside-avoid-page">'
    '<div class="bg-slate-500 px-1 py-0.5 text-xl font-bold text-white dark:bg-slate-800">WAR DOG BRIGAND</div>'
    '<div class="space-y-1">'
    '<div class="bg-slate-200 px-1 py-0.5 font-bold text-black dark:bg-slate-600 dark:text-white">YOUR UNIT COSTS</div>'
    '<ul class="leaders bg-yellow"><li><span>1 model</span><span>135 pts</span></li></ul></div></div>'
)


def _wrap_gw_page(det_cards: list[str], unit_cards: list[str]) -> str:
    """Wrap real GW card excerpts in the real page shell from reference/gw-dec10/."""
    det_section = ""
    if det_cards:
        det_section = (
            '<div class="mb-5 flex flex-col">'
            '<h3 class="font-header p-1 text-4xl print:break-after-avoid-page">DETACHMENTS</h3>'
            '<div class="grid grid-cols-1 gap-1 text-sm">'
            + "".join(det_cards)
            + "</div></div>"
        )
    unit_section = ""
    if unit_cards:
        unit_section = (
            '<div hidden id="S:1"><div class="mb-5 flex flex-col">'
            '<h3 class="font-header p-1 text-4xl print:break-after-avoid-page">UNITS</h3>'
            '<div class="pb-2"><div class="grid grid-cols-1 gap-1 text-sm">'
            + "".join(unit_cards)
            + "</div></div></div></div>"
        )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charSet="utf-8"/></head>'
        "<body>"
        "<h1>FACTION POINTS</h1>"
        + det_section
        + unit_section
        + '<script>self.__next_f.push([1,"ignored script payload 999 pts"])</script>'
        "</body></html>"
    )


# ---------------------------------------------------------------------------
# Minimal BSData catalogue fixture builders
# ---------------------------------------------------------------------------


def _make_costs(pts: int = 0, dp: int = 0, include_dp: bool = True) -> list[dict]:
    costs = [{"name": "pts", "typeId": PTS_COST_TYPE_ID, "value": pts}]
    if include_dp:
        costs.append({"name": "Detachment Points", "typeId": DP_COST_TYPE_ID, "value": dp})
    return costs


def _make_unit(
    name: str,
    uid: str,
    base_pts: int,
    *,
    size_options: dict[int, int] | None = None,
    tier_increments: dict[int, int] | None = None,
) -> dict:
    entry: dict = {
        "name": name,
        "id": uid,
        "type": "unit",
        "costs": _make_costs(pts=base_pts),
    }
    if size_options:
        entry["selectionEntryGroups"] = [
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
        entry["modifiers"] = [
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
                                "value": threshold,
                            }
                        ],
                    }
                ],
            }
            for threshold, inc in sorted(tier_increments.items())
        ]
    return entry


def _make_detachment(
    name: str,
    did: str,
    dp: int,
    *,
    has_three_dp_link: bool = False,
    include_dp_cost: bool = True,
) -> dict:
    cat_links = [
        {
            "name": "Purge the Foe",
            "id": f"{did}-disp",
            "hidden": False,
            "primary": False,
            "targetId": "6fe0-3dbe-f7e0-10bb",
        }
    ]
    if has_three_dp_link:
        cat_links.append(
            {
                "name": THREE_DP_CATEGORY_NAME,
                "id": f"{did}-3dp",
                "hidden": False,
                "primary": False,
                "targetId": THREE_DP_CATEGORY_ID,
            }
        )
    return {
        "name": name,
        "id": did,
        "type": "upgrade",
        "costs": _make_costs(pts=0, dp=dp, include_dp=include_dp_cost),
        "categoryLinks": cat_links,
    }


def _make_catalogue(
    name: str,
    cid: str,
    *,
    revision: int = 1,
    units: list[dict] | None = None,
    detachments: list[dict] | None = None,
    enhancements: dict[str, list[tuple[str, int]]] | None = None,
) -> dict:
    shared_segs: list[dict] = []
    if detachments is not None:
        shared_segs.append(
            {
                "name": "Detachment",
                "id": f"{cid}-det-grp",
                "selectionEntries": detachments,
            }
        )
    if enhancements is not None:
        subgroups = []
        for idx, (det_grp_name, items) in enumerate(enhancements.items()):
            subgroups.append(
                {
                    "name": det_grp_name,
                    "id": f"{cid}-enh-sub-{idx}",
                    "selectionEntries": [
                        {
                            "name": ename,
                            "id": f"{cid}-enh-{idx}-{j}",
                            "type": "upgrade",
                            "costs": _make_costs(pts=epts),
                        }
                        for j, (ename, epts) in enumerate(items)
                    ],
                }
            )
        shared_segs.append(
            {
                "name": "Enhancements",
                "id": f"{cid}-enh-grp",
                "selectionEntryGroups": subgroups,
            }
        )
    return {
        "catalogue": {
            "name": name,
            "id": cid,
            "revision": revision,
            "library": False,
            "type": "catalogue",
            "sharedSelectionEntries": units or [],
            "sharedSelectionEntryGroups": shared_segs,
        }
    }


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Parser & Fetcher Tests
# ---------------------------------------------------------------------------


class TestGWParserAndFetcher(unittest.TestCase):
    def test_parse_real_daemons_and_knights_excerpts(self) -> None:
        cd_html = _wrap_gw_page(
            [CD_DET_BLOOD_LEGION],
            [CD_UNIT_BEASTS, CD_UNIT_BLOODCRUSHERS, CD_UNIT_BLOODLETTERS],
        )
        page = parse_gw_page(cd_html, "chaos-daemons")
        units = {u.name: u for u in page.units_for_sections()}

        self.assertEqual(units["BEASTS OF NURGLE"].price(1, 1), 80)
        self.assertEqual(units["BEASTS OF NURGLE"].price(1, 2), 150)

        self.assertEqual(units["BLOODCRUSHERS"].price(1, 3), 95)
        self.assertEqual(units["BLOODCRUSHERS"].price(1, 6), 210)
        self.assertEqual(units["BLOODCRUSHERS"].price(3, 3), 135)
        self.assertEqual(units["BLOODCRUSHERS"].price(3, 6), 250)

        self.assertEqual(units["BLOODLETTERS"].price(1, 10), 100)

        enhs = {(e.detachment, e.name): e.pts for e in page.enhancements}
        self.assertEqual(enhs[("BLOOD LEGION", "Brazenmaw")], 15)
        self.assertEqual(enhs[("BLOOD LEGION", "Fury’s Cage")], 20)
        self.assertEqual(enhs[("BLOOD LEGION", "Slaughterthirst")], 25)

    def test_wargear_options_ignored_and_comma_points_parsed(self) -> None:
        titan_card = CD_UNIT_BEASTS.replace("BEASTS OF NURGLE", "WARLORD TITAN").replace(
            "80 pts", "3,500 pts"
        ).replace("<li><span>2 models</span><span>150 pts</span></li>", "")
        ck_html = _wrap_gw_page([CK_DET_INFERNAL], [CK_UNIT_DESPOILER, CK_UNIT_TYRANT, titan_card])
        page = parse_gw_page(ck_html, "chaos-knights")
        units = {u.name: u for u in page.units_for_sections()}

        # Wargear options ('per Despoiler gatling cannon') must NOT pollute size rows
        desp = units["KNIGHT DESPOILER"]
        self.assertEqual(desp.all_sizes(), [1])
        self.assertEqual(desp.price(1, 1), 360)
        self.assertEqual(desp.price(2, 1), 390)

        self.assertEqual(units["KNIGHT TYRANT"].price(1, 1), 400)
        self.assertEqual(units["KNIGHT TYRANT"].price(2, 1), 420)
        self.assertEqual(units["WARLORD TITAN"].price(1, 1), 3500)

        enhs = {e.name: e.pts for e in page.enhancements}
        self.assertEqual(enhs["Blasphemous Engine"], 25)

    def test_points_ranges_rejected_and_footnote_markers_parsed(self) -> None:
        # Footnote markers parsed cleanly
        self.assertEqual(parse_points_text("100 pts*"), (100, None))
        self.assertEqual(parse_points_text("▼ (-10) 85 pts†"), (85, None))
        self.assertEqual(parse_points_text("2,100 pts[1]"), (2100, None))
        self.assertEqual(parse_size_label("10 models*"), (10, None))
        self.assertEqual(parse_size_label("1 Sword Brother, 4 Neophytes, 5 Initiates"), (10, None))

        # Ranges rejected with warnings (never guess an endpoint)
        pts_val, pts_warn = parse_points_text("100-120 pts")
        self.assertIsNone(pts_val)
        self.assertIsNotNone(pts_warn)

        sz_val, sz_warn = parse_size_label("5-10 models")
        self.assertIsNone(sz_val)
        self.assertIsNotNone(sz_warn)

        # Wargear/add-on lines silently out of scope
        self.assertEqual(parse_size_label("per Despoiler gatling cannon"), (None, None))
        self.assertEqual(parse_size_label("+ 1 Tidewall Defence Platform"), (None, None))

    def test_soft_error_http_200_detected_by_fetcher_and_parser(self) -> None:
        soft_404 = "<html><body><h1>404: This page could not be found</h1></body></html>"

        class _FakeResp:
            status = 200

            def read(self) -> bytes:
                return soft_404.encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            with self.assertRaises(GWFetchError):
                fetch_faction_page("bad-slug", retries=1, sleep_fn=lambda _: None)

        with self.assertRaises(GWParseError):
            parse_gw_page(soft_404, "bad-slug")


# ---------------------------------------------------------------------------
# Reconciler, Overlay, Failure Semantics & Idempotency Tests
# ---------------------------------------------------------------------------


class TestGWReconcile(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.empty_overlay = self.root / "empty-overlay.json"
        _write_json(self.empty_overlay, [])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_value_differs_updated_size_options_tiers_and_enhancements_and_idempotent(self) -> None:
        cat_path = self.root / "Chaos - Chaos Daemons.json"
        cat = _make_catalogue(
            "Chaos - Chaos Daemons",
            "d265-877b-e03d-30ca",
            revision=5,
            units=[
                # Base differs (90 -> 80), 2-model sub-cost differs (80 -> 70 since 150-80=70)
                _make_unit("Beasts of Nurgle", "u-beasts", 90, size_options={1: 0, 2: 80}),
                # Base matches (95), 6-model sub-cost differs (100 -> 115), copy 3+ tier differs (20 -> 40)
                _make_unit(
                    "Bloodcrushers",
                    "u-crushers",
                    95,
                    size_options={3: 0, 6: 100},
                    tier_increments={2: 20},
                ),
                # Matches exactly -> untouched
                _make_unit("Bloodletters", "u-letters", 100),
                # Catalogue-only unit (missing from GW page) -> skipped + reported
                _make_unit("Furies [Legends]", "u-furies", 65),
            ],
            detachments=[_make_detachment("Blood Legion", "det-bl", dp=2)],
            enhancements={
                "Blood Legion Enhancements": [
                    ("Brazenmaw", 15),  # matches
                    ("Fury's Cage", 25),  # differs -> 20 (tests curly apostrophe matching)
                    ("Slaughterthirst (Aura)", 30),  # differs -> 25 (tests (Aura) tag matching)
                    ("Old Relic", 10),  # catalogue-only
                ]
            },
        )
        _write_json(cat_path, cat)

        cd_html = _wrap_gw_page(
            [CD_DET_BLOOD_LEGION],
            [CD_UNIT_BEASTS, CD_UNIT_BLOODCRUSHERS, CD_UNIT_BLOODLETTERS, CK_UNIT_BRIGAND],
        )

        # First run (apply)
        report1 = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: cd_html,
            max_workers=1,
        )
        frep1 = report1.factions[0]
        change_map = {(c.entry, c.field): (c.old_value, c.new_value) for c in frep1.changes}

        self.assertEqual(change_map[("Beasts of Nurgle", "pts")], (90, 80))
        self.assertEqual(change_map[("Beasts of Nurgle", "pts (2 models)")], (80, 70))
        self.assertEqual(change_map[("Bloodcrushers", "pts (6 models)")], (100, 115))
        self.assertEqual(change_map[("Bloodcrushers", "pts (copy 3+ increment)")], (20, 40))
        self.assertEqual(change_map[("BLOOD LEGION / Fury's Cage", "pts")], (25, 20))
        self.assertEqual(change_map[("BLOOD LEGION / Slaughterthirst (Aura)", "pts")], (30, 25))
        self.assertNotIn(("Bloodletters", "pts"), change_map)
        self.assertNotIn(("BLOOD LEGION / Brazenmaw", "pts"), change_map)

        # Missing entries reported on both sides
        self.assertIn("Unit: WAR DOG BRIGAND", frep1.gw_unmatched)
        self.assertIn("Enhancement: BLOOD LEGION / Gateway Unto Damnation", frep1.gw_unmatched)
        self.assertIn("Unit: Furies [Legends]", frep1.catalogue_unmatched)
        self.assertIn("Enhancement: Blood Legion Enhancements / Old Relic", frep1.catalogue_unmatched)

        self.assertEqual(report1.files_written, ["Chaos - Chaos Daemons.json"])
        reloaded = json.loads(cat_path.read_text(encoding="utf-8"))
        self.assertEqual(reloaded["catalogue"]["revision"], 6)

        # Second run (idempotency check): zero changes, zero files written, revision untouched
        before_bytes = cat_path.read_bytes()
        report2 = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: cd_html,
            max_workers=1,
        )
        self.assertEqual(report2.counts()["gw_changes"], 0)
        self.assertEqual(report2.files_written, [])
        self.assertEqual(cat_path.read_bytes(), before_bytes)

    def test_value_matches_leaves_file_untouched(self) -> None:
        cat_path = self.root / "Chaos - Chaos Knights.json"
        cat = _make_catalogue(
            "Chaos - Chaos Knights",
            "46d8-abc8-ef3a-9f85",
            revision=3,
            units=[_make_unit("War Dog Brigand", "u-brigand", 135)],
        )
        _write_json(cat_path, cat)
        before_bytes = cat_path.read_bytes()

        ck_html = _wrap_gw_page([], [CK_UNIT_BRIGAND])
        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: ck_html,
            max_workers=1,
        )
        self.assertEqual(report.counts()["gw_changes"], 0)
        self.assertEqual(report.files_written, [])
        self.assertEqual(cat_path.read_bytes(), before_bytes)

    def test_ambiguous_duplicate_name_skipped_never_guessed(self) -> None:
        cat_path = self.root / "Chaos - Chaos Knights.json"
        cat = _make_catalogue(
            "Chaos - Chaos Knights",
            "46d8-abc8-ef3a-9f85",
            units=[
                _make_unit("War Dog Brigand", "u-brigand-1", 150),
                _make_unit("War Dog Brigand", "u-brigand-2", 160),
            ],
        )
        _write_json(cat_path, cat)
        ck_html = _wrap_gw_page([], [CK_UNIT_BRIGAND])

        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: ck_html,
            max_workers=1,
        )
        self.assertEqual(report.counts()["gw_changes"], 0)
        self.assertEqual(report.counts()["ambiguous_matches"], 1)
        self.assertEqual(report.files_written, [])

    def test_same_enhancement_name_in_two_detachments_disambiguated(self) -> None:
        cat_path = self.root / "Chaos - Chaos Knights.json"
        cat = _make_catalogue(
            "Chaos - Chaos Knights",
            "46d8-abc8-ef3a-9f85",
            units=[_make_unit("War Dog Brigand", "u-brigand", 135)],
            enhancements={
                "Infernal Lance Enhancements": [("Shared Relic", 99)],
                "Traitoris Lance Enhancements": [("Shared Relic", 99)],
            },
        )
        _write_json(cat_path, cat)

        det1 = CK_DET_INFERNAL.replace("Bestial Aspect", "Shared Relic").replace("30 pts", "15 pts")
        det2 = (
            CK_DET_INFERNAL.replace("INFERNAL LANCE", "TRAITORIS LANCE")
            .replace("Bestial Aspect", "Shared Relic")
            .replace("30 pts", "25 pts")
        )
        html = _wrap_gw_page([det1, det2], [CK_UNIT_BRIGAND])

        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: html,
            max_workers=1,
        )
        reloaded = json.loads(cat_path.read_text(encoding="utf-8"))["catalogue"]
        subgroups = reloaded["sharedSelectionEntryGroups"][0]["selectionEntryGroups"]
        pts_by_det = {
            sg["name"]: sg["selectionEntries"][0]["costs"][0]["value"] for sg in subgroups
        }
        self.assertEqual(pts_by_det["Infernal Lance Enhancements"], 15)
        self.assertEqual(pts_by_det["Traitoris Lance Enhancements"], 25)
        self.assertEqual(report.counts()["ambiguous_matches"], 0)

    def test_one_faction_fetch_fails_others_still_processed(self) -> None:
        cd_path = self.root / "Chaos - Chaos Daemons.json"
        ck_path = self.root / "Chaos - Chaos Knights.json"
        _write_json(
            cd_path,
            _make_catalogue("Chaos - Chaos Daemons", "cid-cd", units=[_make_unit("Bloodletters", "u1", 110)]),
        )
        _write_json(
            ck_path,
            _make_catalogue("Chaos - Chaos Knights", "cid-ck", units=[_make_unit("War Dog Brigand", "u2", 150)]),
        )

        ck_html = _wrap_gw_page([], [CK_UNIT_BRIGAND])

        def flaky_fetch(slug: str) -> str:
            if slug == "chaos-daemons":
                raise GWFetchError("HTTP 503 Service Unavailable")
            return ck_html

        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=flaky_fetch,
            max_workers=1,
        )
        self.assertFalse(report.total_failure)
        self.assertEqual(report.factions_attempted, 2)
        self.assertEqual(report.factions_succeeded, 1)
        self.assertIn("chaos-daemons", report.fetch_parse_failures)
        self.assertEqual(report.files_written, ["Chaos - Chaos Knights.json"])

        ck_after = json.loads(ck_path.read_text(encoding="utf-8"))["catalogue"]
        self.assertEqual(ck_after["sharedSelectionEntries"][0]["costs"][0]["value"], 135)

    def test_all_fetches_fail_prints_banner_exits_zero_and_writes_nothing(self) -> None:
        ck_path = self.root / "Chaos - Chaos Knights.json"
        _write_json(
            ck_path,
            _make_catalogue("Chaos - Chaos Knights", "cid-ck", units=[_make_unit("War Dog Brigand", "u2", 150)]),
        )
        before_bytes = ck_path.read_bytes()
        report_dir = self.root / "reports"

        def fail_all(slug: str) -> str:
            raise GWFetchError(f"Connection timed out for {slug}")

        with mock.patch("tools.gw_reconcile.reconciler.fetch_faction_page", side_effect=fail_all):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    [
                        "run",
                        "--catalogue-dir",
                        str(self.root),
                        "--overlay",
                        str(self.empty_overlay),
                        "--report-dir",
                        str(report_dir),
                        "--max-workers",
                        "1",
                    ]
                )

        self.assertEqual(rc, 0)
        self.assertIn(TOTAL_FAILURE_BANNER, out.getvalue())
        self.assertEqual(ck_path.read_bytes(), before_bytes)

        md_text = (report_dir / MD_REPORT_FILENAME).read_text(encoding="utf-8")
        json_data = json.loads((report_dir / JSON_REPORT_FILENAME).read_text(encoding="utf-8"))
        self.assertTrue(md_text.startswith(f"# {TOTAL_FAILURE_BANNER}"))
        self.assertTrue(json_data["total_failure"])
        self.assertEqual(json_data["banner"], TOTAL_FAILURE_BANNER)
        self.assertEqual(json_data["files_written"], [])

    def test_overlay_dp_change_removes_and_adds_three_dp_link_and_flags_noop(self) -> None:
        csm_path = self.root / "Chaos - Chaos Space Marines.json"
        cat = _make_catalogue(
            "Chaos - Chaos Space Marines",
            "c8da-e875-58f7-f6d6",
            units=[_make_unit("War Dog Brigand", "u1", 135)],
            detachments=[
                _make_detachment("Huron's Marauders", "det-huron", dp=3, has_three_dp_link=True),
                _make_detachment("Renegade Raiders", "det-rr", dp=2, has_three_dp_link=False),
                _make_detachment("Pactbound Zealots", "det-pz", dp=2, has_three_dp_link=False),
            ],
        )
        _write_json(csm_path, cat)

        overlay_path = self.root / "overlay.json"
        _write_json(
            overlay_path,
            [
                {
                    "catalogue": "Chaos - Chaos Space Marines.json",
                    "entry": "Huron's Marauders",
                    "field": "Detachment Points",
                    "value": 2,
                    "source": "GW Dec 2026",
                    "date": "2026-12-12",
                    "note": "3->2",
                },
                {
                    "catalogue": "Chaos - Chaos Space Marines.json",
                    "entry": "Renegade Raiders",
                    "field": "Detachment Points",
                    "value": 2,
                    "source": "GW Dec 2026",
                    "date": "2026-12-12",
                    "note": "already 2",
                },
                {
                    "catalogue": "Chaos - Chaos Space Marines.json",
                    "entry": "Pactbound Zealots",
                    "field": "Detachment Points",
                    "value": 3,
                    "source": "Test promote",
                    "date": "2026-12-12",
                    "note": "2->3 adds link",
                },
            ],
        )

        html = _wrap_gw_page([], [CK_UNIT_BRIGAND])
        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=overlay_path,
            fetch_fn=lambda slug: html,
            max_workers=1,
        )

        frep = report.factions[0]
        self.assertEqual([o.entry for o in frep.overlay_applied], ["Huron's Marauders", "Pactbound Zealots"])
        self.assertEqual([o.entry for o in frep.overlay_noops], ["Renegade Raiders"])
        self.assertIn("removed 3DP Detachment categoryLink", frep.overlay_applied[0].detail)
        self.assertIn("added 3DP Detachment categoryLink", frep.overlay_applied[1].detail)

        reloaded = json.loads(csm_path.read_text(encoding="utf-8"))["catalogue"]
        dets = {d["name"]: d for d in reloaded["sharedSelectionEntryGroups"][0]["selectionEntries"]}

        # Huron's Marauders: DP=2 and 3DP Detachment link removed
        huron_dp = [c["value"] for c in dets["Huron's Marauders"]["costs"] if c["name"] == "Detachment Points"][0]
        self.assertEqual(huron_dp, 2)
        self.assertFalse(
            any(cl["name"] == THREE_DP_CATEGORY_NAME for cl in dets["Huron's Marauders"].get("categoryLinks", []))
        )

        # Pactbound Zealots: DP=3 and 3DP Detachment link added
        pz_dp = [c["value"] for c in dets["Pactbound Zealots"]["costs"] if c["name"] == "Detachment Points"][0]
        self.assertEqual(pz_dp, 3)
        self.assertTrue(
            any(cl["targetId"] == THREE_DP_CATEGORY_ID for cl in dets["Pactbound Zealots"].get("categoryLinks", []))
        )

        # Second run: all 3 overlays are now no-ops, 0 files written
        report2 = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=overlay_path,
            fetch_fn=lambda slug: html,
            max_workers=1,
        )
        self.assertEqual(report2.counts()["overlay_applied"], 0)
        self.assertEqual(report2.counts()["overlay_noops"], 3)
        self.assertEqual(report2.files_written, [])

    def test_overlay_missing_catalogue_or_entry_and_malformed_json_exit_nonzero(self) -> None:
        csm_path = self.root / "Chaos - Chaos Space Marines.json"
        _write_json(
            csm_path,
            _make_catalogue(
                "Chaos - Chaos Space Marines",
                "c8da",
                detachments=[_make_detachment("Huron's Marauders", "det-1", dp=2)],
            ),
        )

        # 1. Malformed JSON
        bad_json = self.root / "bad.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = cli_main(["run", "--catalogue-dir", str(self.root), "--overlay", str(bad_json)])
        self.assertNotEqual(rc, 0)

        # 2. Missing target catalogue
        missing_cat = self.root / "missing-cat.json"
        _write_json(
            missing_cat,
            [
                {
                    "catalogue": "Does Not Exist.json",
                    "entry": "Huron's Marauders",
                    "field": "Detachment Points",
                    "value": 2,
                    "source": "s",
                    "date": "2026-12-12",
                    "note": "n",
                }
            ],
        )
        with self.assertRaises(OverlayConfigError):
            run_reconcile(catalogue_dir=self.root, overlay_path=missing_cat, fetch_fn=lambda _: "")

        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = cli_main(["run", "--catalogue-dir", str(self.root), "--overlay", str(missing_cat)])
        self.assertNotEqual(rc2, 0)

        # 3. Missing target entry inside existing catalogue
        missing_entry = self.root / "missing-entry.json"
        _write_json(
            missing_entry,
            [
                {
                    "catalogue": "Chaos - Chaos Space Marines.json",
                    "entry": "Nonexistent Detachment",
                    "field": "Detachment Points",
                    "value": 2,
                    "source": "s",
                    "date": "2026-12-12",
                    "note": "n",
                }
            ],
        )
        err3 = io.StringIO()
        with redirect_stderr(err3):
            rc3 = cli_main(["run", "--catalogue-dir", str(self.root), "--overlay", str(missing_entry)])
        self.assertNotEqual(rc3, 0)

    def test_overlay_missing_field_reports_error_does_not_invent_field_and_exits_zero(self) -> None:
        csm_path = self.root / "Chaos - Chaos Space Marines.json"
        _write_json(
            csm_path,
            _make_catalogue(
                "Chaos - Chaos Space Marines",
                "c8da",
                units=[_make_unit("War Dog Brigand", "u1", 135)],
                detachments=[
                    _make_detachment("Huron's Marauders", "det-1", dp=2, include_dp_cost=False)
                ],
            ),
        )
        ov_path = self.root / "missing-field.json"
        _write_json(
            ov_path,
            [
                {
                    "catalogue": "Chaos - Chaos Space Marines.json",
                    "entry": "Huron's Marauders",
                    "field": "Detachment Points",
                    "value": 2,
                    "source": "s",
                    "date": "2026-12-12",
                    "note": "n",
                }
            ],
        )

        html = _wrap_gw_page([], [CK_UNIT_BRIGAND])
        with mock.patch("tools.gw_reconcile.reconciler.fetch_faction_page", return_value=html):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    [
                        "run",
                        "--catalogue-dir",
                        str(self.root),
                        "--overlay",
                        str(ov_path),
                        "--max-workers",
                        "1",
                    ]
                )
        self.assertEqual(rc, 0)
        self.assertIn("Overlay errors        : 1", out.getvalue())

        # Field must NOT have been invented
        reloaded = json.loads(csm_path.read_text(encoding="utf-8"))["catalogue"]
        det = reloaded["sharedSelectionEntryGroups"][0]["selectionEntries"][0]
        self.assertFalse(any(c["name"] == "Detachment Points" for c in det["costs"]))

    def test_adversarial_ally_stubs_reconciled_independently_and_corrupt_json_isolated(self) -> None:
        # Same unit ("Bloodletters") appears in Chaos Daemons (100 pts on CD page)
        # and World Eaters (115 pts on WE page). Each catalogue must reconcile against its own page.
        cd_path = self.root / "Chaos - Chaos Daemons.json"
        we_path = self.root / "Chaos - World Eaters.json"
        corrupt_path = self.root / "Orks.json"
        uncovered_path = self.root / "Unaligned Forces.json"

        _write_json(cd_path, _make_catalogue("CD", "cid-cd", units=[_make_unit("Bloodletters", "u1", 120)]))
        _write_json(we_path, _make_catalogue("WE", "cid-we", units=[_make_unit("Bloodletters", "u2", 120)]))
        corrupt_path.write_text("{corrupt mid-sync json", encoding="utf-8")
        _write_json(uncovered_path, _make_catalogue("Unaligned", "cid-un", units=[]))

        cd_html = _wrap_gw_page([], [CD_UNIT_BLOODLETTERS])  # 100 pts
        we_html = _wrap_gw_page([], [CD_UNIT_BLOODLETTERS.replace("100 pts", "115 pts")])

        pages = {"chaos-daemons": cd_html, "world-eaters": we_html}
        report = run_reconcile(
            catalogue_dir=self.root,
            dry_run=False,
            overlay_path=self.empty_overlay,
            fetch_fn=lambda slug: pages[slug],
            max_workers=1,
        )

        cd_pts = json.loads(cd_path.read_text(encoding="utf-8"))["catalogue"]["sharedSelectionEntries"][0]["costs"][0]["value"]
        we_pts = json.loads(we_path.read_text(encoding="utf-8"))["catalogue"]["sharedSelectionEntries"][0]["costs"][0]["value"]
        self.assertEqual(cd_pts, 100)
        self.assertEqual(we_pts, 115)
        self.assertIn("Orks.json", report.catalogue_read_errors)
        self.assertEqual(report.uncovered_catalogues, ["Unaligned Forces.json"])

        # Verify markdown + JSON reports serialize cleanly
        report_dir = self.root / "out-reports"
        json_p, md_p = write_reports(report, report_dir)
        self.assertTrue(json_p.exists())
        self.assertTrue(md_p.exists())
        md = render_markdown_report(report)
        self.assertIn("Unaligned Forces.json", md)
        self.assertIn("Orks.json", md)
        self.assertIn("GW Reconcile Summary", format_stdout_summary(report))

    def test_slug_map_covers_all_repo_root_catalogues(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        from tools.gw_reconcile.config import CATALOGUE_SLUG_MAP, NON_CATALOGUE_JSON_FILES

        missing = [
            p.name
            for p in sorted(repo_root.glob("*.json"))
            if not p.name.startswith(".")
            and p.name not in NON_CATALOGUE_JSON_FILES
            and p.name not in CATALOGUE_SLUG_MAP
        ]
        self.assertEqual(missing, [], f"Repo root catalogues missing from CATALOGUE_SLUG_MAP: {missing}")


if __name__ == "__main__":
    unittest.main()
