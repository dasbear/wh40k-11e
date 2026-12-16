"""Unit, integration, schema-validation, and hard-guard tests for tools/gw_rules."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tools.errata_check import run_errata_check
from tools.errata_check.assertions import load_assertion_file
from tools.errata_check.config import CHECK_GW_RULES_CHANGES, CHECK_GW_RULES_SOURCE, CHECK_INPUT_INTEGRITY
from tools.gw_reconcile.config import (
    ABILITIES_DESCRIPTION_CHAR_ID,
    ABILITIES_PROFILE_TYPE_ID,
    PTS_COST_TYPE_ID,
)
from tools.gw_reconcile.fetcher import GWFetchError
from tools.gw_reconcile.overlay import apply_overlay_entry, load_overlay
from tools.gw_rules import (
    DEFAULT_DOCUMENTS_REGISTRY,
    DEFAULT_SNAPSHOTS_DIR,
    FACTION_SLUGS,
    PDF_TEXT_EXTRACTION_MODE,
    ChangeCandidate,
    DocumentRecord,
    diff_document_registries,
    diff_faction_snapshots,
    draft_proposals,
    load_documents_registry,
    load_faction_snapshot,
    parse_faction_updates_html,
    proposals_to_dict,
    render_proposals_markdown,
    run_watch,
    save_documents_registry,
    save_faction_snapshot,
    write_watch_reports,
)
from tools.gw_rules.fetcher import RawDownloadItem, parse_downloads_api_hits

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _gw_updates_html(
    *,
    faction_title: str = "WORLD EATERS",
    nav_text: str = "Home | Core Rules | Points",
    footer_text: str = "Terms of Website Use | Cookie Notice",
    card_class: str = "print:break-inside-avoid-page",
    releases: list[tuple[str, str, list[tuple[str, list[tuple[str, str, str]]]]]],
) -> str:
    """Build a realistic GW 40k-rules streaming-SSR HTML fixture."""
    blocks: list[str] = []
    for rel_heading, book_heading, cats in releases:
        cat_html: list[str] = []
        for cat_name, cards in cats:
            card_html: list[str] = []
            for card_id, title, body in cards:
                card_html.append(
                    f'<div id="{card_id}" class="{card_class}">'
                    f'<div class="bg-accent mb-2 flex flex-col p-2">'
                    f'<span class="mb-2 text-lg">'
                    f'<div id="{card_id}" class="anchor flex flex-row">{title}'
                    f'<button type="button" aria-label="Copy to clipboard">Copy</button>'
                    f'</div></span>'
                    f'<span>{body}</span>'
                    f'</div></div>'
                )
            cat_html.append(
                f'<h3 class="font-header">{cat_name}</h3>' + "".join(card_html)
            )
        blocks.append(
            f'<div class="flex flex-col">'
            f'<h2 class="font-header pb-4 text-4xl">{rel_heading}</h2>'
            f'<div class="pl-4">'
            f'<h2 class="font-header pb-4 text-3xl">{book_heading}</h2>'
            + "".join(cat_html)
            + "</div></div>"
        )

    return (
        "<!DOCTYPE html><html><head><title>Warhammer 40,000: Rules, Updates and Points</title>"
        "<style>.x{color:red}</style><script>window.__noise='abc';</script></head><body>"
        f"<header><nav><a href='/en'>{nav_text}</a></nav></header>"
        f"<main><h1>{faction_title}</h1><h2>v1.7</h2><h1>FACTION UPDATES</h1>"
        "<a href='/en/world-eaters'><button>Return to points</button></a>"
        "<template id='B:0'></template></main>"
        f"<footer><p>{footer_text}</p></footer>"
        f'<div hidden id="S:0"><div class="divide-y">{"".join(blocks)}</div></div>'
        "</body></html>"
    )


def _minimal_catalogue(
    *,
    name: str,
    units: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "catalogue": {
            "library": False,
            "id": f"cat-{name.lower().replace(' ', '-')}",
            "name": name,
            "revision": 1,
            "gameSystemId": "sys-352e-adc2-7639-d6a9",
            "gameSystemRevision": 1,
            "sharedSelectionEntries": units,
        }
    }


def _make_unit(
    *,
    uid: str,
    name: str,
    base_pts: int,
    abilities: list[tuple[str, str]] | None = None,
    bands: dict[int, int] | None = None,
) -> dict[str, Any]:
    profiles = []
    for idx, (ab_name, ab_desc) in enumerate(abilities or ()):
        profiles.append(
            {
                "id": f"{uid}-ab-{idx}",
                "name": ab_name,
                "hidden": False,
                "typeId": ABILITIES_PROFILE_TYPE_ID,
                "typeName": "Abilities",
                "characteristics": [
                    {
                        "name": "Description",
                        "typeId": ABILITIES_DESCRIPTION_CHAR_ID,
                        "$text": ab_desc,
                    }
                ],
            }
        )
    unit: dict[str, Any] = {
        "id": uid,
        "name": name,
        "type": "unit",
        "hidden": False,
        "costs": [{"name": "pts", "typeId": PTS_COST_TYPE_ID, "value": base_pts}],
        "profiles": profiles,
    }
    if bands:
        children = []
        for sz, total in sorted(bands.items()):
            children.append(
                {
                    "id": f"{uid}-sz-{sz}",
                    "name": f"{sz} models",
                    "type": "upgrade",
                    "hidden": False,
                    "costs": [
                        {"name": "pts", "typeId": PTS_COST_TYPE_ID, "value": total - base_pts}
                    ],
                }
            )
        unit["selectionEntryGroups"] = [
            {
                "id": f"{uid}-sz-grp",
                "name": "Unit Size",
                "hidden": False,
                "selectionEntries": children,
            }
        ]
    return unit


def _snapshot_tree_hashes(root: Path, patterns: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pat in patterns:
        for p in sorted(root.glob(pat)):
            if p.is_file():
                rel = str(p.relative_to(root))
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


# ---------------------------------------------------------------------------
# 1. Parsing, normalization, reorder invariance, and diffing tests
# ---------------------------------------------------------------------------


class TestSnapshotParsingAndDiffing(unittest.TestCase):
    def _sample_releases_v1(self) -> list[tuple[str, str, list[tuple[str, list[tuple[str, str, str]]]]]]:
        return [
            (
                "v1.7 - December 9, 2026",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            (
                                "id-1",
                                "Defiler, Unleash Wrath Ability",
                                "Unleash Wrath: At the end of your opponent's Movement phase, select one enemy unit within 12\".",
                            ),
                            (
                                "id-2",
                                "Bloodletters",
                                "10 models: 100 pts",
                            ),
                        ],
                    ),
                    (
                        "FAQs",
                        [
                            (
                                "id-3",
                                "Can Angron arrive via Deep Strike on turn 1?",
                                "No.",
                            ),
                        ],
                    ),
                ],
            ),
            (
                "v1.6 - October 23, 2026",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            ("id-4", "Night Scythe", "Core Abilities: Add 'Deep Strike'."),
                            ("id-5", "Night Scythe", "Profile: Change M to 14\"."),
                        ],
                    )
                ],
            ),
        ]

    def test_unchanged_page_yields_zero_candidates(self) -> None:
        html = _gw_updates_html(releases=self._sample_releases_v1())
        url = "https://40k-rules.warhammer-community.com/en/world-eaters/updates"
        s1 = parse_faction_updates_html(html, faction="world-eaters", source_url=url)
        s2 = parse_faction_updates_html(html, faction="world-eaters", source_url=url)
        self.assertEqual(s1.document_date, "2026-12-09")
        self.assertEqual(len(s1.sections), 4)
        self.assertEqual(diff_faction_snapshots(s1, s2), [])

    def test_diff_two_versions_yields_exact_changed_sections(self) -> None:
        url = "https://40k-rules.warhammer-community.com/en/world-eaters/updates"
        v1 = parse_faction_updates_html(
            _gw_updates_html(releases=self._sample_releases_v1()),
            faction="world-eaters",
            source_url=url,
        )

        # Modify 1 section, add 1 section, remove 1 section, leave others untouched
        releases_v2 = [
            (
                "v1.8 - January 20, 2027",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            (
                                "id-new",
                                "Skarbrand, Rage Embodied Ability",
                                "Replace with the following: 'While a friendly KHORNE unit is within 6\" of this model, add 1 to Attacks.'",
                            )
                        ],
                    )
                ],
            ),
            (
                "v1.7 - December 9, 2026",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            (
                                "id-1",
                                "Defiler, Unleash Wrath Ability",
                                "Unleash Wrath: At the end of your opponent's Movement phase, select one enemy unit within 9\".",
                            ),
                            (
                                "id-2",
                                "Bloodletters",
                                "10 models: 100 pts",
                            ),
                        ],
                    ),
                    # Removed FAQ id-3
                ],
            ),
            (
                "v1.6 - October 23, 2026",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            ("id-4", "Night Scythe", "Core Abilities: Add 'Deep Strike'."),
                            ("id-5", "Night Scythe", "Profile: Change M to 14\"."),
                        ],
                    )
                ],
            ),
        ]
        v2 = parse_faction_updates_html(
            _gw_updates_html(releases=releases_v2),
            faction="world-eaters",
            source_url=url,
        )

        candidates = diff_faction_snapshots(v1, v2)
        by_type = {c.change_type: c for c in candidates}
        self.assertEqual(len(candidates), 3)
        self.assertEqual(set(by_type.keys()), {"added", "modified", "removed"})

        self.assertIn("Skarbrand", by_type["added"].section_heading)
        self.assertEqual(by_type["added"].document_date, "2027-01-20")
        self.assertEqual(by_type["added"].before_excerpt, "")
        self.assertIn("add 1 to Attacks", by_type["added"].after_excerpt)

        self.assertIn("Unleash Wrath", by_type["modified"].section_heading)
        self.assertIn('12"', by_type["modified"].before_excerpt)
        self.assertIn('9"', by_type["modified"].after_excerpt)

        self.assertIn("Can Angron arrive", by_type["removed"].section_heading)
        self.assertEqual(by_type["removed"].after_excerpt, "")

        # Finding keys are deterministic across identical runs
        candidates_repeat = diff_faction_snapshots(v1, v2)
        self.assertEqual([c.finding_key for c in candidates], [c.finding_key for c in candidates_repeat])

    def test_restructured_page_reordered_sections_and_changed_chrome_yields_zero_candidates(self) -> None:
        url = "https://40k-rules.warhammer-community.com/en/world-eaters/updates"
        s1 = parse_faction_updates_html(
            _gw_updates_html(
                nav_text="Old Nav Menu | Sign In | Store",
                footer_text="Copyright 2025 Games Workshop",
                releases=self._sample_releases_v1(),
            ),
            faction="world-eaters",
            source_url=url,
        )

        # Completely reorder releases, categories, cards (including duplicate Night Scythe cards),
        # regenerate random DOM IDs, change nav/footer/scripts, reformat whitespace & smart quotes.
        reordered = [
            (
                "v1.6 – October 23, 2026",
                "Codex: World Eaters",
                [
                    (
                        "Errata",
                        [
                            ("new-rand-99", "Night Scythe", "Profile:   Change M to 14\u201d."),
                            ("new-rand-88", "Night Scythe", "Core Abilities: Add \u2018Deep Strike\u2019."),
                        ],
                    )
                ],
            ),
            (
                "v1.7 — December 9, 2026",
                "Codex: World Eaters",
                [
                    (
                        "FAQs",
                        [
                            ("new-rand-77", "Can Angron arrive via Deep Strike on turn 1?", "  No. \n"),
                        ],
                    ),
                    (
                        "Errata",
                        [
                            ("new-rand-66", "Bloodletters", "10 models:   100 pts"),
                            (
                                "new-rand-55",
                                "Defiler, Unleash Wrath Ability",
                                "Unleash Wrath:\n  At the end of your opponent\u2019s Movement phase,   select one enemy unit within 12\".",
                            ),
                        ],
                    ),
                ],
            ),
        ]
        html_restructured = _gw_updates_html(
            nav_text="Brand New Mega-Nav 2027 | Warhammer+ | Community",
            footer_text="Totally Different Legal Banner & Cookie Settings v9",
            card_class="totally-renamed-card-wrapper",  # relies on structural .anchor fallback
            releases=reordered,
        )
        s2 = parse_faction_updates_html(html_restructured, faction="world-eaters", source_url=url)
        self.assertEqual(diff_faction_snapshots(s1, s2), [])

    def test_generic_semantic_html_reorder_yields_zero_candidates(self) -> None:
        url = "https://40k-rules.warhammer-community.com/en/orks/updates"
        html_a = """
        <html><body>
          <nav>Top Nav A</nav>
          <main>
            <h1>ORKS UPDATES</h1>
            <time datetime="2026-12-09">Dec 9, 2026</time>
            <section><h2>Boyz</h2><p>Change Save to 5+.</p></section>
            <section><h2>Warboss</h2><p>Add Strategic Commander.</p></section>
          </main>
          <footer>Footer A</footer>
        </body></html>
        """
        html_b = """
        <html><body>
          <header><nav>Completely Different Nav B</nav></header>
          <article>
            <p>Updated 2026-12-09</p>
            <div><h2>Warboss</h2><p>Add   Strategic Commander.</p></div>
            <div><h2>Boyz</h2><p>Change Save to 5+.</p></div>
          </article>
          <aside>Promo sidebar</aside>
          <footer>Footer B</footer>
        </body></html>
        """
        sa = parse_faction_updates_html(html_a, faction="orks", source_url=url)
        sb = parse_faction_updates_html(html_b, faction="orks", source_url=url)
        self.assertEqual(sa.document_date, "2026-12-09")
        self.assertEqual(diff_faction_snapshots(sa, sb), [])


# ---------------------------------------------------------------------------
# 2. Fetch failure / 404 isolation & PDF detect-only registry tests
# ---------------------------------------------------------------------------


class TestFetchFailureAndPdfRegistry(unittest.TestCase):
    def test_fetch_404_emits_source_warning_preserves_snapshot_and_other_factions_succeed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            snap_dir = tmp / "snapshots"
            reg_path = tmp / "documents.json"

            # Seed two factions on disk
            url_we = "https://40k-rules.warhammer-community.com/en/world-eaters/updates"
            url_ne = "https://40k-rules.warhammer-community.com/en/necrons/updates"

            html_we_v1 = _gw_updates_html(
                faction_title="WORLD EATERS",
                releases=[
                    (
                        "v1.7 - December 9, 2026",
                        "Codex: World Eaters",
                        [("Errata", [("w1", "Bloodletters", "10 models: 100 pts")])],
                    )
                ],
            )
            html_ne_v1 = _gw_updates_html(
                faction_title="NECRONS",
                releases=[
                    (
                        "v1.7 - December 9, 2026",
                        "Codex: Necrons",
                        [("Errata", [("n1", "The Silent King", "Change Move to 8\".")])],
                    )
                ],
            )
            html_ne_v2 = _gw_updates_html(
                faction_title="NECRONS",
                releases=[
                    (
                        "v1.7 - December 9, 2026",
                        "Codex: Necrons",
                        [("Errata", [("n1", "The Silent King", "Change Move to 9\".")])],
                    )
                ],
            )

            save_faction_snapshot(
                parse_faction_updates_html(html_we_v1, faction="world-eaters", source_url=url_we),
                snap_dir / "world-eaters.json",
            )
            save_faction_snapshot(
                parse_faction_updates_html(html_ne_v1, faction="necrons", source_url=url_ne),
                snap_dir / "necrons.json",
            )
            we_bytes_before = (snap_dir / "world-eaters.json").read_bytes()

            def fake_fetch(slug: str) -> str:
                if slug == "world-eaters":
                    raise GWFetchError("HTTP 404 fetching world-eaters/updates: Not Found")
                if slug == "necrons":
                    return html_ne_v2
                raise AssertionError(f"Unexpected slug {slug}")

            result, proposals = run_watch(
                factions=("world-eaters", "necrons"),
                snapshots_dir=snap_dir,
                documents_registry=reg_path,
                update_snapshots=True,
                watch_documents=False,
                fetch_page_fn=fake_fetch,
            )

            self.assertEqual(result.factions_watched, 2)
            self.assertEqual(result.factions_succeeded, 1)
            self.assertEqual(result.factions_failed, 1)

            # Exactly 1 source warning for world-eaters, zero bogus diffs for world-eaters
            self.assertEqual(len(result.source_warnings), 1)
            self.assertEqual(result.source_warnings[0].faction, "world-eaters")
            self.assertEqual(result.source_warnings[0].finding_key, "gw-rules-source::world-eaters")

            # Existing world-eaters snapshot preserved byte-for-byte
            self.assertEqual((snap_dir / "world-eaters.json").read_bytes(), we_bytes_before)

            # Necrons unaffected and detected cleanly
            self.assertEqual(len(result.candidates), 1)
            self.assertEqual(result.candidates[0].faction, "necrons")
            self.assertEqual(len(proposals), 1)

    def test_pdf_document_registry_detect_only_and_index_filter(self) -> None:
        raw_hits = [
            {
                "title": "Faction Pack: World Eaters",
                "download_categories": ["faction-packs"],
                "topics": ["warhammer-40000", "world-eaters"],
                "id": {
                    "title": "Faction Pack: World Eaters",
                    "slug": "faction-pack-world-eaters",
                    "last_updated": "09/12/2026",
                    "file": "eng_09-12_world_eaters.pdf",
                },
            },
            {
                "title": "Universal Rules Updates",
                "download_categories": ["core-rules-and-key-downloads"],
                "topics": ["warhammer-40000"],
                "id": {
                    "title": "Universal Rules Updates",
                    "slug": "universal-rules-updates",
                    "last_updated": "26/08/2026",
                    "file": "eng_universal.pdf",
                },
            },
            {
                "title": "Faction Pack: Thousand Sons",
                "download_categories": ["faction-packs"],
                "topics": ["warhammer-40000", "emperors-children"],  # real GW CMS mistag
                "id": {
                    "title": "Faction Pack: Thousand Sons",
                    "slug": "faction-pack-thousand-sons",
                    "last_updated": "09/12/2026",
                    "file": "eng_09-12_thousand_sons.pdf",
                },
            },
            {
                "title": "Faction Pack: Leagues of Votann",
                "download_categories": ["faction-packs"],
                "topics": ["warhammer-40000", "leagues-of-votann"],
                "id": {
                    "title": "Faction Pack: Leagues of Votann",
                    "slug": "faction-pack-world-eaters",  # real GW CMS slug collision
                    "last_updated": "09/12/2026",
                    "file": "eng_09-12_votann.pdf",
                },
            },
            {
                "title": "Death World Jungle",
                "download_categories": ["terrain-area-footprints"],
                "topics": ["warhammer-40000"],
                "id": {
                    "title": "Death World Jungle",
                    "slug": "death-world-jungle",
                    "last_updated": "04/08/2026",
                    "file": "terrain.pdf",
                },
            },
        ]
        parsed = parse_downloads_api_hits(raw_hits)
        self.assertEqual(
            [p.id for p in parsed],
            [
                "universal-rules-updates",
                "faction-pack-leagues-of-votann",
                "faction-pack-thousand-sons",
                "faction-pack-world-eaters",
            ],
        )
        by_id = {p.id: p for p in parsed}
        self.assertEqual(by_id["universal-rules-updates"].faction, "core-rules")
        self.assertEqual(by_id["faction-pack-thousand-sons"].faction, "thousand-sons")
        self.assertEqual(by_id["faction-pack-leagues-of-votann"].faction, "leagues-of-votann")
        self.assertEqual(by_id["faction-pack-world-eaters"].date, "2026-12-09")

        old_docs = [
            DocumentRecord(
                id="faction-pack-world-eaters",
                name="Faction Pack: World Eaters",
                faction="world-eaters",
                category="faction-packs",
                url="https://assets.warhammer-community.com/eng_09-12_world_eaters.pdf",
                date="2026-12-09",
                hash="sha256:aaa111",
            )
        ]
        new_docs = [
            DocumentRecord(
                id="faction-pack-world-eaters",
                name="Faction Pack: World Eaters",
                faction="world-eaters",
                category="faction-packs",
                url="https://assets.warhammer-community.com/eng_15-01_world_eaters.pdf",
                date="2027-01-15",
                hash="sha256:bbb222",
            )
        ]
        cands = diff_document_registries(old_docs, new_docs)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].source_type, "document-pdf")
        self.assertIn("document changed — manual text review", cands[0].note)

        props = draft_proposals(cands, catalogue_dir=None)
        self.assertEqual(len(props), 1)
        self.assertEqual(props[0].status, "manual-review")
        self.assertIsNone(props[0].overlay_entry)
        self.assertIsNone(props[0].assertion_entry)


# ---------------------------------------------------------------------------
# 3. Proposal drafting + Brief 6 / Brief 7 schema validation tests
# ---------------------------------------------------------------------------


class TestProposalDraftingAndSchemaValidation(unittest.TestCase):
    def test_text_replacement_points_assertion_and_manual_drafts_all_validate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cat_dir = tmp / "catalogues"
            cat_dir.mkdir()

            necrons_cat = _minimal_catalogue(
                name="Necrons",
                units=[
                    _make_unit(
                        uid="u-tsk",
                        name="The Silent King",
                        base_pts=420,
                        abilities=[
                            (
                                "Relentless March (Aura)",
                                "While a friendly NECRONS unit (excluding Monster units) is within 6\" of this model, add 2\" to Move.",
                            ),
                            (
                                "Tunnelling Horrors",
                                "Set up this unit anywhere on the battlefield more than 9\" from enemy models.",
                            ),
                        ],
                    ),
                    _make_unit(
                        uid="u-wraiths",
                        name="Canoptek Wraiths",
                        base_pts=110,
                        bands={3: 110, 6: 220},
                    ),
                ],
            )
            cat_path = cat_dir / "Necrons.json"
            cat_path.write_text(json.dumps(necrons_cat, indent=2), encoding="utf-8")

            candidates = [
                # 1. Text replacement with identifiable datasheet ability -> guarded ability-text-replace
                ChangeCandidate(
                    finding_key="gw-rules-changes::necrons::tsk-march::111111111111",
                    source_type="faction-updates",
                    change_type="added",
                    faction="necrons",
                    catalogue="Necrons.json",
                    section_heading="v1.8 - January 20, 2027 | Codex: Necrons | Errata | The Silent King, Relentless March (Aura) Ability",
                    section_title="The Silent King, Relentless March (Aura) Ability",
                    category="Errata",
                    source_url="https://40k-rules.warhammer-community.com/en/necrons/updates",
                    document_date="2027-01-20",
                    before_excerpt="",
                    after_excerpt="Change to: While a friendly NECRONS unit is within 6\" of this model, add 2\" to Move.",
                    after_text="Change to: While a friendly NECRONS unit is within 6\" of this model, add 2\" to Move.",
                ),
                # 2. Text replacement where ability is NOT in current catalogue -> needs manual guard (no invented guard!)
                ChangeCandidate(
                    finding_key="gw-rules-changes::necrons::tsk-missing-ab::222222222222",
                    source_type="faction-updates",
                    change_type="added",
                    faction="necrons",
                    catalogue="Necrons.json",
                    section_heading="v1.8 - January 20, 2027 | Codex: Necrons | Errata | The Silent King, Phantom Crown Ability",
                    section_title="The Silent King, Phantom Crown Ability",
                    category="Errata",
                    source_url="https://40k-rules.warhammer-community.com/en/necrons/updates",
                    document_date="2027-01-20",
                    before_excerpt="",
                    after_excerpt="Replace with the following: 'Once per battle round, reduce incoming AP by 1.'",
                    after_text="Replace with the following: 'Once per battle round, reduce incoming AP by 1.'",
                ),
                # 3. Points-table change (multi-band + surcharge) -> valid points-set overlay entry
                ChangeCandidate(
                    finding_key="gw-rules-changes::necrons::wraiths-pts::333333333333",
                    source_type="faction-updates",
                    change_type="modified",
                    faction="necrons",
                    catalogue="Necrons.json",
                    section_heading="v1.8 - January 20, 2027 | Codex: Necrons | Errata | Canoptek Wraiths",
                    section_title="Canoptek Wraiths",
                    category="Errata",
                    source_url="https://40k-rules.warhammer-community.com/en/necrons/updates",
                    document_date="2027-01-20",
                    before_excerpt="3 models: 110 pts; 6 models: 220 pts",
                    after_excerpt="3 models: 120 pts\n6 models: 240 pts\n3rd+ unit: +30 pts",
                    after_text="3 models: 120 pts\n6 models: 240 pts\n3rd+ unit: +30 pts",
                ),
                # 4. Partial text edit -> valid ability-text-contains assertion
                ChangeCandidate(
                    finding_key="gw-rules-changes::necrons::tsk-tunnel::444444444444",
                    source_type="faction-updates",
                    change_type="added",
                    faction="necrons",
                    catalogue="Necrons.json",
                    section_heading="v1.8 - January 20, 2027 | Codex: Necrons | Errata | The Silent King, Tunnelling Horrors Ability",
                    section_title="The Silent King, Tunnelling Horrors Ability",
                    category="Errata",
                    source_url="https://40k-rules.warhammer-community.com/en/necrons/updates",
                    document_date="2027-01-20",
                    before_excerpt="",
                    after_excerpt='Change 9" to 8".',
                    after_text='Change 9" to 8".',
                ),
                # 5. Unmappable FAQ -> manual review
                ChangeCandidate(
                    finding_key="gw-rules-changes::necrons::faq-1::555555555555",
                    source_type="faction-updates",
                    change_type="added",
                    faction="necrons",
                    catalogue="Necrons.json",
                    section_heading="v1.8 - January 20, 2027 | Codex: Necrons | FAQs | Does Reanimation Protocols trigger in reserves?",
                    section_title="Does Reanimation Protocols trigger in reserves?",
                    category="FAQs",
                    source_url="https://40k-rules.warhammer-community.com/en/necrons/updates",
                    document_date="2027-01-20",
                    before_excerpt="",
                    after_excerpt="No, unless an ability explicitly states otherwise.",
                    after_text="No, unless an ability explicitly states otherwise.",
                ),
            ]

            proposals = draft_proposals(candidates, catalogue_dir=cat_dir)
            by_key = {p.finding_key: p for p in proposals}

            # 1. Guarded ability-text-replace
            p_rep = by_key["gw-rules-changes::necrons::tsk-march::111111111111"]
            self.assertEqual(p_rep.status, "ready")
            self.assertEqual(p_rep.draft_kind, "overlay:ability-text-replace")
            assert p_rep.overlay_entry is not None
            self.assertIn("(excluding Monster units)", p_rep.overlay_entry["guard"])

            # 2. Needs manual guard (never invents a guard!)
            p_mg = by_key["gw-rules-changes::necrons::tsk-missing-ab::222222222222"]
            self.assertEqual(p_mg.status, "needs-manual-guard")
            self.assertIsNone(p_mg.overlay_entry)
            self.assertIn("needs manual guard", p_mg.reason)
            assert p_mg.partial_draft is not None
            self.assertIsNone(p_mg.partial_draft["guard"])

            # 3. Points-set
            p_pts = by_key["gw-rules-changes::necrons::wraiths-pts::333333333333"]
            self.assertEqual(p_pts.status, "ready")
            self.assertEqual(p_pts.draft_kind, "overlay:points-set")
            assert p_pts.overlay_entry is not None
            self.assertEqual(
                p_pts.overlay_entry["points"],
                {
                    "base": 120,
                    "bands": {"3": 120, "6": 240},
                    "surcharges": [{"copiesBefore": 2, "increment": 30}],
                },
            )

            # 4. Checker assertion
            p_as = by_key["gw-rules-changes::necrons::tsk-tunnel::444444444444"]
            self.assertEqual(p_as.status, "ready")
            self.assertEqual(p_as.draft_kind, "assertion:ability-text-contains")
            assert p_as.assertion_entry is not None
            self.assertEqual(p_as.assertion_entry["expected"], '8"')

            # 5. Unmappable FAQ
            p_man = by_key["gw-rules-changes::necrons::faq-1::555555555555"]
            self.assertEqual(p_man.status, "manual-review")
            self.assertIn("manual review", p_man.reason)
            self.assertIsNone(p_man.overlay_entry)
            self.assertIsNone(p_man.assertion_entry)

            # Schema-validate drafted overlay entries via Brief 6 overlay loader AND apply in memory
            draft_overlay_path = tmp / "draft-overlay.json"
            draft_overlay_path.write_text(
                json.dumps([p_rep.overlay_entry, p_pts.overlay_entry], indent=2),
                encoding="utf-8",
            )
            loaded_ov = load_overlay(draft_overlay_path)
            self.assertEqual(len(loaded_ov), 2)
            cat_copy = json.loads(cat_path.read_text(encoding="utf-8"))
            for ov in loaded_ov:
                outcome, changed = apply_overlay_entry(ov, cat_copy)
                self.assertEqual(outcome.status, "applied", outcome.detail)
                self.assertTrue(changed)

            # Schema-validate drafted assertion via Brief 7 assertion loader
            draft_assert_path = tmp / "necrons-draft-assertions.json"
            draft_assert_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "faction": "Necrons",
                        "assertions": [p_as.assertion_entry],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            fac, loaded_as = load_assertion_file(draft_assert_path)
            self.assertEqual(fac, "Necrons")
            self.assertEqual(len(loaded_as), 1)

            # Markdown & JSON summary render cleanly
            md = render_proposals_markdown(proposals)
            self.assertIn("Approve", md)
            self.assertIn("needs manual guard", md)
            summary = proposals_to_dict(proposals)["summary"]
            self.assertEqual(summary["overlay_drafts"], 2)
            self.assertEqual(summary["assertion_drafts"], 1)
            self.assertEqual(summary["needs_manual_guard"], 1)
            self.assertEqual(summary["manual_review"], 1)


# ---------------------------------------------------------------------------
# 4. End-to-end errata_check integration, baseline diffing, and hard guard
# ---------------------------------------------------------------------------


class TestErrataCheckIntegrationAndHardGuard(unittest.TestCase):
    def test_full_pipeline_baseline_diffing_and_hard_guard_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cat_dir = tmp / "repo"
            cat_dir.mkdir()
            snap_dir = tmp / "snapshots"
            reg_path = tmp / "documents.json"
            report_dir = tmp / "reports"
            overlay_path = tmp / "overlay.json"
            assertions_dir = tmp / "assertions"
            assertions_dir.mkdir()
            baseline_path = tmp / "baseline.json"

            # Fixture catalogue, overlay, assertions, baseline
            cat_file = cat_dir / "Chaos - World Eaters.json"
            cat_file.write_text(
                json.dumps(
                    _minimal_catalogue(
                        name="World Eaters",
                        units=[
                            _make_unit(
                                uid="u-defiler",
                                name="Defiler",
                                base_pts=190,
                                abilities=[
                                    (
                                        "Unleash Wrath",
                                        "At the end of your opponent's Movement phase, select one enemy unit within 12\" and shoot.",
                                    )
                                ],
                            )
                        ],
                    ),
                    indent=2,
                ),
                encoding="utf-8",
            )
            overlay_path.write_text("[]\n", encoding="utf-8")
            (assertions_dir / "world-eaters.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "faction": "World Eaters",
                        "assertions": [
                            {
                                "id": "we-defiler-pts",
                                "catalogue": "Chaos - World Eaters.json",
                                "target": "Defiler",
                                "check": "points-equals",
                                "expected": 190,
                                "source": "fixture",
                                "date": "2026-12-09",
                            }
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            baseline_path.write_text(
                json.dumps({"schemaVersion": 1, "entries": []}, indent=2),
                encoding="utf-8",
            )

            # Record pre-run byte hashes of ALL protected files (hard guard!)
            protected_before = _snapshot_tree_hashes(
                tmp,
                ["repo/*.json", "overlay.json", "assertions/*.json", "baseline.json"],
            )

            # Seed snapshot v1
            url_we = "https://40k-rules.warhammer-community.com/en/world-eaters/updates"
            html_v1 = _gw_updates_html(
                releases=[
                    (
                        "v1.7 - December 9, 2026",
                        "Codex: World Eaters",
                        [
                            (
                                "Errata",
                                [
                                    (
                                        "c1",
                                        "Defiler, Unleash Wrath Ability",
                                        "At the end of your opponent's Movement phase, select one enemy unit within 12\" and shoot.",
                                    )
                                ],
                            )
                        ],
                    )
                ]
            )
            save_faction_snapshot(
                parse_faction_updates_html(html_v1, faction="world-eaters", source_url=url_we),
                snap_dir / "world-eaters.json",
            )
            save_documents_registry([], reg_path)

            # Run v2: world-eaters updates Unleash Wrath, necrons fails 404
            html_v2 = _gw_updates_html(
                releases=[
                    (
                        "v1.7 - December 9, 2026",
                        "Codex: World Eaters",
                        [
                            (
                                "Errata",
                                [
                                    (
                                        "c1",
                                        "Defiler, Unleash Wrath Ability",
                                        "Replace with the following: 'At the end of your opponent's Movement phase, select one enemy unit within 12\" and declare a charge with no charge bonus.'",
                                    )
                                ],
                            )
                        ],
                    )
                ]
            )

            def fake_fetch(slug: str) -> str:
                if slug == "world-eaters":
                    return html_v2
                raise GWFetchError("HTTP 404 fetching necrons/updates")

            watch_res, proposals = run_watch(
                factions=("world-eaters", "necrons"),
                snapshots_dir=snap_dir,
                documents_registry=reg_path,
                catalogue_dir=cat_dir,
                update_snapshots=False,
                watch_documents=False,
                fetch_page_fn=fake_fetch,
            )
            paths = write_watch_reports(watch_res, proposals, report_dir)

            # Feed diff artifact into errata_check
            drift = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=assertions_dir,
                detachments_registry=None,
                baseline_path=baseline_path,
                gw_rules_diff_path=paths["diff_json"],
                overlay_path=overlay_path,
            )

            gw_findings = [f for f in drift.new_findings if f.check == CHECK_GW_RULES_CHANGES]
            src_findings = [f for f in drift.new_findings if f.check == CHECK_GW_RULES_SOURCE]
            self.assertEqual(len(gw_findings), 1)
            self.assertEqual(len(src_findings), 1)
            self.assertEqual(src_findings[0].severity, "warning")

            # Verify every required field on gw-rules-changes finding
            det = gw_findings[0].details
            self.assertEqual(det["faction"], "world-eaters")
            self.assertIn("Unleash Wrath", det["section_heading"])
            self.assertTrue(det["before_excerpt"])
            self.assertTrue(det["after_excerpt"])
            self.assertEqual(det["source_url"], url_we)
            self.assertEqual(det["document_date"], "2026-12-09")

            # HARD GUARD: every protected file must be byte-identical after full pipeline run!
            protected_after = _snapshot_tree_hashes(
                tmp,
                ["repo/*.json", "overlay.json", "assertions/*.json", "baseline.json"],
            )
            self.assertEqual(protected_before, protected_after)

            # Baseline diffing: when Dylan baselines the candidate with his ruling, it moves to known;
            # when GW reverts / snapshot catches up, it moves to resolved.
            baseline_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "entries": [
                            {
                                "key": gw_findings[0].key,
                                "check": CHECK_GW_RULES_CHANGES,
                                "catalogue": gw_findings[0].catalogue,
                                "target": gw_findings[0].target,
                                "reason": "Reviewed by Dylan: overlay entry approved",
                            }
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            drift_known = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=assertions_dir,
                detachments_registry=None,
                baseline_path=baseline_path,
                gw_rules_diff_path=paths["diff_json"],
                overlay_path=overlay_path,
            )
            self.assertEqual([f for f in drift_known.new_findings if f.check == CHECK_GW_RULES_CHANGES], [])
            known_gw = [f for f, _ in drift_known.known_findings if f.check == CHECK_GW_RULES_CHANGES]
            self.assertEqual(len(known_gw), 1)

            # Now simulate empty diff (snapshot updated) -> baselined finding appears as resolved
            empty_diff_path = report_dir / "empty-diff.json"
            empty_diff_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "pdf_text_mode": PDF_TEXT_EXTRACTION_MODE,
                        "summary": {"factions_watched": 1, "documents_tracked": 0},
                        "candidates": [],
                        "source_warnings": [],
                    }
                ),
                encoding="utf-8",
            )
            drift_resolved = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=assertions_dir,
                detachments_registry=None,
                baseline_path=baseline_path,
                gw_rules_diff_path=empty_diff_path,
                overlay_path=overlay_path,
            )
            self.assertEqual(len(drift_resolved.resolved_findings), 1)
            self.assertEqual(drift_resolved.resolved_findings[0].key, gw_findings[0].key)

            # Missing diff artifact emits input-integrity error (never silent pass)
            drift_missing = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=assertions_dir,
                detachments_registry=None,
                baseline_path=None,
                gw_rules_diff_path=tmp / "nonexistent-diff.json",
                overlay_path=overlay_path,
            )
            self.assertTrue(
                any(f.check == CHECK_INPUT_INTEGRITY for f in drift_missing.new_findings)
            )


# ---------------------------------------------------------------------------
# 5. Committed repository snapshots & documents registry validation
# ---------------------------------------------------------------------------


class TestCommittedSnapshotsAndRegistry(unittest.TestCase):
    def test_committed_snapshots_and_documents_registry_validate(self) -> None:
        self.assertTrue(
            DEFAULT_SNAPSHOTS_DIR.exists(),
            f"Missing committed snapshots directory: {DEFAULT_SNAPSHOTS_DIR}",
        )
        for slug in FACTION_SLUGS:
            snap_path = DEFAULT_SNAPSHOTS_DIR / f"{slug}.json"
            self.assertTrue(snap_path.exists(), f"Missing committed snapshot for faction {slug!r}")
            snap = load_faction_snapshot(snap_path)
            self.assertEqual(snap.faction, slug)
            self.assertTrue(snap.source_url.endswith(f"/{slug}/updates"))
            self.assertGreater(len(snap.sections), 0, f"Empty snapshot for {slug!r}")

        self.assertTrue(
            DEFAULT_DOCUMENTS_REGISTRY.exists(),
            f"Missing committed PDF registry: {DEFAULT_DOCUMENTS_REGISTRY}",
        )
        docs = load_documents_registry(DEFAULT_DOCUMENTS_REGISTRY)
        self.assertGreater(len(docs), 0)
        for d in docs:
            self.assertTrue(d.hash.startswith("sha256:"), f"Document {d.id!r} missing sha256 hash")
            self.assertTrue(d.url.startswith("https://"), f"Document {d.id!r} invalid URL")


if __name__ == "__main__":
    unittest.main()
