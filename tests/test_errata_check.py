"""Unit and integration tests for tools/errata_check (all 8 check classes + adversarial cases)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tools.errata_check import (
    BaselineEntry,
    CheckerConfigError,
    Finding,
    render_markdown_report,
    report_to_dict,
    run_errata_check,
    write_reports,
)
from tools.errata_check.__main__ import main as cli_main
from tools.errata_check.assertions import load_all_assertions, run_errata_assertions
from tools.errata_check.baseline import diff_findings, load_baseline
from tools.errata_check.checks import (
    check_cross_catalogue_agreement,
    check_detachment_registry,
    check_enhancement_eligibility,
    check_leader_consistency,
    check_overlay_obsolescence,
    check_phantom_id_census,
    check_points_coverage,
    collect_corpus_enhancement_ids,
    load_detachment_registry,
)
from tools.errata_check.config import (
    CHECK_CROSS_CATALOGUE,
    CHECK_DETACHMENT_REGISTRY,
    CHECK_ENHANCEMENT_ELIGIBILITY,
    CHECK_ERRATA_ASSERTIONS,
    CHECK_INPUT_INTEGRITY,
    CHECK_LEADER_CONSISTENCY,
    CHECK_OVERLAY_OBSOLESCENCE,
    CHECK_PHANTOM_ID_CENSUS,
    CHECK_POINTS_COVERAGE,
    DEFAULT_ASSERTIONS_DIR,
    DEFAULT_BASELINE_PATH,
    DEFAULT_DETACHMENTS_REGISTRY,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_SOURCE_VERDICTS_PATH,
)
from tools.errata_check.loader import load_corpus
from tools.gw_reconcile.config import DP_COST_TYPE_ID, PTS_COST_TYPE_ID
from tools.gw_reconcile.overlay import KIND_ABILITY_TEXT_REPLACE, KIND_POINTS_SET, load_overlay
from tools.gw_reconcile.verdicts import (
    evaluate_overlay_verdicts,
    load_source_verdicts,
    write_source_verdicts,
)
from tools.wahapedia_sync.config import STATE_FILENAME

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Minimal BSData JSON fixture builders
# ---------------------------------------------------------------------------


def _pts(val: int | float) -> dict[str, Any]:
    return {"name": "pts", "typeId": PTS_COST_TYPE_ID, "value": val}


def _dp(val: int | float) -> dict[str, Any]:
    return {"name": "Detachment Points", "typeId": DP_COST_TYPE_ID, "value": val}


def _make_tier_mod(copies_before: int | None, inc: int | float) -> dict[str, Any]:
    lcg: dict[str, Any] = {"type": "atLeast"}
    if copies_before is not None:
        lcg["value"] = copies_before
    return {
        "field": PTS_COST_TYPE_ID,
        "type": "increment",
        "value": inc,
        "conditionGroups": [{"type": "and", "localConditionGroups": [lcg]}],
    }


def _make_unit(
    name: str,
    *,
    uid: str = "u-1",
    pts: int | float | None = 100,
    bands: list[tuple[str, int | float | None]] | None = None,
    tiers: list[tuple[int | None, int | float]] | None = None,
    categories: list[str] | None = None,
    profiles: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
    info_links: list[dict[str, Any]] | None = None,
    entry_links: list[dict[str, Any]] | None = None,
    associations: list[dict[str, Any]] | None = None,
    comment: str = "",
    wargear: list[tuple[str, int | float]] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": name,
        "id": uid,
        "type": "unit",
        "costs": [_pts(pts)] if pts is not None else [],
        "categoryLinks": [
            {"name": c, "id": f"cl-{i}", "primary": i == 0, "targetId": f"cat-{i}"}
            for i, c in enumerate(categories or ["Infantry"])
        ],
        "profiles": list(profiles or []),
    }
    if rules:
        entry["rules"] = list(rules)
    if info_links:
        entry["infoLinks"] = list(info_links)
    if entry_links:
        entry["entryLinks"] = list(entry_links)
    if associations:
        entry["associations"] = list(associations)
    if comment:
        entry["comment"] = comment
    if tiers:
        entry["modifiers"] = [_make_tier_mod(cb, inc) for cb, inc in tiers]

    segs: list[dict[str, Any]] = []
    if bands is not None:
        children = []
        for idx, (label, delta) in enumerate(bands):
            ch: dict[str, Any] = {
                "name": label,
                "id": f"{uid}-sz-{idx}",
                "type": "upgrade",
                "costs": [_pts(delta)] if delta is not None else [],
            }
            children.append(ch)
        segs.append(
            {
                "name": "Unit Size",
                "id": f"{uid}-sizes",
                "selectionEntries": children,
                "constraints": [{"type": "min", "value": 1}, {"type": "max", "value": 1}],
            }
        )
    if wargear:
        wg_children = [
            {
                "name": wname,
                "id": f"{uid}-wg-{idx}",
                "type": "upgrade",
                "costs": [_pts(wpts)],
            }
            for idx, (wname, wpts) in enumerate(wargear)
        ]
        segs.append(
            {
                "name": "Wargear Options",
                "id": f"{uid}-wg",
                "selectionEntries": wg_children,
            }
        )
    if segs:
        entry["selectionEntryGroups"] = segs
    return entry


def _make_detachment(
    name: str,
    *,
    did: str = "d-1",
    dp: int = 2,
    abilities: list[tuple[str, str]] | None = None,
    chapter_primary_id: str | None = None,
) -> dict[str, Any]:
    det: dict[str, Any] = {
        "name": name,
        "id": did,
        "type": "upgrade",
        "costs": [_dp(dp)],
        "profiles": [
            {
                "name": ab_name,
                "id": f"{did}-ab-{i}",
                "typeName": "Abilities",
                "characteristics": [{"name": "Description", "$text": ab_text}],
            }
            for i, (ab_name, ab_text) in enumerate(abilities or [])
        ],
    }
    if chapter_primary_id is not None:
        det["modifiers"] = [
            {
                "field": "hidden",
                "type": "set",
                "value": True,
                "conditions": [
                    {
                        "scope": "primary-catalogue",
                        "type": "notInstanceOf",
                        "childId": chapter_primary_id,
                        "value": 1,
                    }
                ],
            }
        ]
    return det


def _make_enhancement(
    name: str,
    *,
    eid: str = "enh-1",
    pts: int = 20,
    text: str = "Bearer gains +1 Attack.",
) -> dict[str, Any]:
    return {
        "name": name,
        "id": eid,
        "type": "upgrade",
        "costs": [_pts(pts)],
        "profiles": [
            {
                "name": name,
                "id": f"{eid}-prof",
                "typeName": "Abilities",
                "characteristics": [{"name": "Description", "$text": text}],
            }
        ],
    }


def _make_catalogue(
    name: str,
    *,
    cid: str = "cat-1",
    library: bool = False,
    units: list[dict[str, Any]] | None = None,
    detachments: list[dict[str, Any]] | None = None,
    enhancements: dict[str, list[dict[str, Any]]] | None = None,
    shared_rules: list[dict[str, Any]] | None = None,
    catalogue_links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    segs: list[dict[str, Any]] = []
    if detachments is not None:
        segs.append(
            {
                "name": "Detachment",
                "id": f"{cid}-det-grp",
                "selectionEntries": list(detachments),
            }
        )
    if enhancements is not None:
        sub_groups = [
            {
                "name": f"{det_name} Enhancements",
                "id": f"{cid}-enh-{i}",
                "selectionEntries": list(entries),
            }
            for i, (det_name, entries) in enumerate(enhancements.items())
        ]
        segs.append(
            {
                "name": "Enhancements",
                "id": f"{cid}-enh-grp",
                "selectionEntryGroups": sub_groups,
            }
        )
    cat: dict[str, Any] = {
        "name": name,
        "id": cid,
        "library": library,
        "sharedSelectionEntries": list(units or []),
        "sharedSelectionEntryGroups": segs,
    }
    if shared_rules:
        cat["sharedRules"] = list(shared_rules)
    if catalogue_links:
        cat["catalogueLinks"] = list(catalogue_links)
    return {"catalogue": cat}


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _make_assoc(targets: list[str], label: str = "Leader") -> list[dict[str, Any]]:
    return [
        {
            "name": "Leading" if label == "Leader" else "Supporting",
            "label": label,
            "conditionGroups": [
                {
                    "type": "or",
                    "conditions": [{"childName": t, "type": "instanceOf"} for t in targets],
                }
            ],
        }
    ]


def _make_leader_profile(targets: list[str], name: str = "Leader") -> dict[str, Any]:
    text = "\n".join(f"- {t}" for t in targets)
    return {
        "name": name,
        "typeName": "Abilities",
        "characteristics": [{"name": "Description", "$text": text}],
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestInputIntegrityAndPointsCoverage(unittest.TestCase):
    def test_empty_directory_emits_integrity_finding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            corpus = load_corpus(Path(td))
            self.assertTrue(
                any(f.check == CHECK_INPUT_INTEGRITY for f in corpus.load_findings),
                "Empty directory must never silently pass",
            )

    def test_malformed_catalogue_json_emits_integrity_finding(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "Broken.json").write_text("{not valid json", encoding="utf-8")
            corpus = load_corpus(Path(td))
            self.assertTrue(
                any(
                    f.check == CHECK_INPUT_INTEGRITY and f.catalogue == "Broken.json"
                    for f in corpus.load_findings
                )
            )

    def test_points_coverage_catches_missing_and_nonpositive_costs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cat = _make_catalogue(
                "Test Faction",
                units=[
                    _make_unit("Good Single", uid="u1", pts=100),
                    _make_unit(
                        "Good Multi",
                        uid="u2",
                        pts=80,
                        bands=[("5 models", 0), ("10 models", 70)],
                        tiers=[(2, 15)],
                    ),
                    _make_unit("Missing Base", uid="u3", pts=None),
                    _make_unit("Zero Base", uid="u4", pts=0),
                    _make_unit(
                        "Missing Band Cost",
                        uid="u5",
                        pts=90,
                        bands=[("5 models", 0), ("10 models", None)],
                    ),
                    _make_unit(
                        "Negative Band Delta",
                        uid="u6",
                        pts=90,
                        bands=[("5 models", 0), ("10 models", -10)],
                    ),
                    _make_unit("Broken Tier", uid="u7", pts=100, tiers=[(None, 20)]),
                ],
            )
            _write_json(Path(td) / "Test.json", cat)
            corpus = load_corpus(Path(td))
            findings, cov = check_points_coverage(corpus)

            self.assertEqual(cov["units_checked"], 7)
            self.assertEqual(cov["bands_checked"], 10)  # 4 single + 3*2 multi
            self.assertEqual(cov["per_faction"]["Test.json"]["units_checked"], 7)

            targets = {f.target for f in findings}
            self.assertEqual(
                targets,
                {"Missing Base", "Zero Base", "Missing Band Cost", "Negative Band Delta", "Broken Tier"},
            )


class TestEnhancementEligibilityScan(unittest.TestCase):
    def test_planted_acastus_violation_caught_via_profile_rule_and_shared_rule(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cat = _make_catalogue(
                "Knights",
                units=[
                    _make_unit(
                        "Planted Profile Acastus",
                        uid="u1",
                        pts=700,
                        profiles=[
                            {
                                "name": "A Class of Their Own",
                                "typeName": "Abilities",
                                "characteristics": [
                                    {
                                        "name": "Description",
                                        "$text": "This unit cannot be given an enhancement, unless otherwise stated.",
                                    }
                                ],
                            }
                        ],
                        comment="ELIGIBLE_ENH:enh-1,enh-2",
                        entry_links=[{"name": "Enhancements", "targetId": "cat-1-enh-grp"}],
                    ),
                    _make_unit(
                        "Planted Link-Only Violation",
                        uid="u2",
                        pts=500,
                        info_links=[{"type": "rule", "name": "Aid Unlooked For", "targetId": "sr-1"}],
                        entry_links=[{"name": "Enhancements", "targetId": "cat-1-enh-grp"}],
                    ),
                    _make_unit(
                        "Compliant Fixed Acastus",
                        uid="u3",
                        pts=700,
                        rules=[
                            {
                                "name": "A Class of Their Own",
                                "description": "This unit cannot be given an enhancement.",
                            }
                        ],
                    ),
                ],
                enhancements={"Det": [_make_enhancement("Test Enh", eid="enh-1")]},
                shared_rules=[
                    {
                        "id": "sr-1",
                        "name": "Aid Unlooked For",
                        "description": "This unit cannot be given an Enhancement.",
                    }
                ],
            )
            _write_json(Path(td) / "Knights.json", cat)
            corpus = load_corpus(Path(td))
            findings, cov = check_enhancement_eligibility(corpus)

            self.assertEqual(cov["units_checked"], 3)
            self.assertEqual(cov["restricted_units_found"], 3)
            self.assertEqual(cov["restricted_units_compliant"], 1)
            self.assertEqual(cov["restricted_units_violating"], 2)
            self.assertEqual(
                {f.target for f in findings},
                {"Planted Profile Acastus", "Planted Link-Only Violation"},
            )


class TestLeaderConsistency(unittest.TestCase):
    def test_leader_mismatch_and_adversarial_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cat = _make_catalogue(
                "Agents",
                units=[
                    _make_unit(
                        "Consistent Leader",
                        uid="u1",
                        associations=_make_assoc(["Squad A", "Squad B"]),
                        profiles=[_make_leader_profile(["Squad A", "Squad B"])],
                    ),
                    _make_unit(
                        "Drifted Inquisitor",
                        uid="u2",
                        associations=_make_assoc(["Squad A", "Deathwatch Kill Team"]),
                        profiles=[_make_leader_profile(["Squad A"])],
                    ),
                    _make_unit(
                        "Stripped Associations",
                        uid="u3",
                        profiles=[_make_leader_profile(["Squad A"])],
                    ),
                    _make_unit(
                        "Unparseable Leader Text",
                        uid="u4",
                        associations=_make_assoc(["Squad A"]),
                        profiles=[
                            {
                                "name": "Leader",
                                "typeName": "Abilities",
                                "characteristics": [{"name": "Description", "$text": "Leads stuff."}],
                            }
                        ],
                    ),
                    _make_unit(
                        "Loyal Protector Bodyguard",
                        uid="u5",
                        associations=_make_assoc(["Command Squad"], label="Support"),
                        profiles=[
                            {
                                "name": "LOYAL PROTECTOR",
                                "typeName": "Abilities",
                                "characteristics": [{"name": "Description", "$text": "Attaches to Command Squad."}],
                            }
                        ],
                    ),
                ],
            )
            _write_json(Path(td) / "Agents.json", cat)
            corpus = load_corpus(Path(td))
            findings, cov = check_leader_consistency(corpus)

            self.assertEqual(cov["leader_units_checked"], 4)
            self.assertEqual(
                {f.target for f in findings},
                {"Drifted Inquisitor", "Stripped Associations", "Unparseable Leader Text"},
            )


class TestPhantomIdCensus(unittest.TestCase):
    def test_phantom_id_appears_in_census_and_resolved_id_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cat_a = _make_catalogue(
                "Faction A",
                cid="cat-a",
                units=[
                    _make_unit("Hero A", uid="u1", comment="ELIGIBLE_ENH:enh-real,enh-ghost-1,enh-ghost-2"),
                    _make_unit("Hero B", uid="u2", comment="ELIGIBLE_ENH:enh-ghost-1"),
                ],
                enhancements={"Det A": [_make_enhancement("Real Enh", eid="enh-real")]},
            )
            _write_json(Path(td) / "FactionA.json", cat_a)
            corpus = load_corpus(Path(td))
            defined = collect_corpus_enhancement_ids(corpus)
            findings, cov, census = check_phantom_id_census(corpus, defined)

            self.assertEqual(cov["total_refs_checked"], 4)
            self.assertEqual(cov["total_phantom_refs"], 3)
            self.assertEqual(census["FactionA.json"]["phantom_id_count"], 2)
            self.assertEqual(census["FactionA.json"]["phantom_ids"], ["enh-ghost-1", "enh-ghost-2"])
            self.assertEqual({f.target for f in findings}, {"enh-ghost-1", "enh-ghost-2"})


class TestCrossCatalogueAgreement(unittest.TestCase):
    def test_planted_points_and_surcharge_disagreement_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            daemons = _make_catalogue(
                "Chaos - Chaos Daemons",
                cid="cd",
                units=[
                    _make_unit(
                        "Bloodcrushers",
                        uid="d1",
                        pts=95,
                        bands=[("3 models", 0), ("6 models", 115)],
                        tiers=[(2, 40)],
                        categories=["Faction: Legiones Daemonica"],
                    ),
                    _make_unit(
                        "Chaos Rhino",
                        uid="d2",
                        pts=75,
                        categories=["Faction: Heretic Astartes"],
                    ),
                ],
            )
            world_eaters = _make_catalogue(
                "Chaos - World Eaters",
                cid="we",
                units=[
                    _make_unit(
                        "Bloodcrushers",
                        uid="w1",
                        pts=95,
                        bands=[("3 models", 0), ("6 models", 95)],  # stale 190 vs 210
                        tiers=[(2, 20)],  # stale +20 vs +40
                        categories=["Faction: Blood Legions"],
                    ),
                    _make_unit(
                        "Chaos Rhino",
                        uid="w2",
                        pts=80,  # distinct faction homonym -> intentionally allowed
                        categories=["Faction: World Eaters"],
                    ),
                ],
            )
            _write_json(Path(td) / "Chaos - Chaos Daemons.json", daemons)
            _write_json(Path(td) / "Chaos - World Eaters.json", world_eaters)

            corpus = load_corpus(Path(td))
            findings, cov = check_cross_catalogue_agreement(corpus)

            self.assertEqual(cov["ally_pairs_checked"], 1)
            self.assertEqual(cov["distinct_faction_homonyms_skipped"], 1)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].target, "Bloodcrushers")
            self.assertEqual(findings[0].check, CHECK_CROSS_CATALOGUE)

    def test_untagged_duplicate_unit_points_disagreement_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            c1 = _make_catalogue("Cat 1", cid="c1", units=[_make_unit("Shared Tank", pts=150)])
            c2 = _make_catalogue("Cat 2", cid="c2", units=[_make_unit("Shared Tank", pts=160)])
            _write_json(Path(td) / "Cat1.json", c1)
            _write_json(Path(td) / "Cat2.json", c2)
            corpus = load_corpus(Path(td))
            findings, _cov = check_cross_catalogue_agreement(corpus)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].target, "Shared Tank")

    def test_library_vs_playable_disagreement_caught(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            playable = _make_catalogue(
                "Tyranids",
                cid="tyr-p",
                library=False,
                units=[_make_unit("Termagants", pts=60, categories=["Faction: Tyranids"])],
            )
            lib = _make_catalogue(
                "Library - Tyranids",
                cid="tyr-l",
                library=True,
                units=[_make_unit("Termagants", pts=65, categories=["Faction: Tyranids"])],
            )
            _write_json(Path(td) / "Tyranids.json", playable)
            _write_json(Path(td) / "Library - Tyranids.json", lib)
            corpus = load_corpus(Path(td))
            findings, cov = check_cross_catalogue_agreement(corpus)
            self.assertEqual(cov["library_pairs_checked"], 1)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].details["relation"], "library-vs-playable")


class TestDetachmentRegistry(unittest.TestCase):
    def test_missing_and_wrong_chapter_hidden_detachments_reported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            parent = _make_catalogue(
                "Space Marines",
                cid="sm-id",
                detachments=[
                    _make_detachment("Gladius Task Force", did="d1"),
                    _make_detachment("Inner Circle Task Force", did="d2", chapter_primary_id="da-id"),
                    _make_detachment("Other Chapter Det", did="d3", chapter_primary_id="bt-id"),
                ],
            )
            da = _make_catalogue(
                "Dark Angels",
                cid="da-id",
                catalogue_links=[{"name": "Space Marines", "targetId": "sm-id"}],
            )
            _write_json(td_path / "SM.json", parent)
            _write_json(td_path / "DA.json", da)

            reg = _write_json(
                td_path / "detachments.json",
                {
                    "schemaVersion": 1,
                    "factions": [
                        {
                            "faction": "dark-angels",
                            "catalogue": "DA.json",
                            "source": "gw-article",
                            "detachments": [
                                "Inner Circle Task Force",
                                "Company of Hunters",
                                "Other Chapter Det",  # hidden for DA -> must NOT silently pass!
                            ],
                        }
                    ],
                },
            )
            corpus = load_corpus(td_path)
            findings, cov = check_detachment_registry(corpus, reg)
            self.assertEqual(cov["detachments_expected"], 3)
            self.assertEqual(cov["detachments_present"], 1)
            self.assertEqual(cov["detachments_missing"], 2)
            self.assertEqual({f.target for f in findings}, {"Company of Hunters", "Other Chapter Det"})


class TestAssertionCheckTypesAndAdversarialTraps(unittest.TestCase):
    def _build_fixture_corpus(self, td: Path) -> Any:
        cat = _make_catalogue(
            "Fixture Faction",
            cid="fix-1",
            units=[
                _make_unit(
                    "Screamers",
                    uid="u-scr",
                    pts=80,
                    bands=[("3 models", 0), ("6 models", 80)],
                    tiers=[(2, 20)],
                    categories=["Beast", "Fly", "Frame"],
                    profiles=[
                        {
                            "name": "Screamers",
                            "typeName": "Unit",
                            "characteristics": [
                                {"name": "M", "$text": '14"'},
                                {"name": "InSv", "$text": "4+"},
                            ],
                        }
                    ],
                    rules=[
                        {
                            "name": "Relentless March (Aura)",
                            "description": "Add 2\" to Move characteristic of friendly units within 6\".",
                        }
                    ],
                    associations=_make_assoc(["Unit Alpha", "Unit Beta"], label="Leader"),
                    comment="ELIGIBLE_ENH:enh-ok",
                    entry_links=[{"name": "Enhancements", "targetId": "fix-1-enh-grp"}],
                    wargear=[("Multi-melta", 10)],
                ),
                _make_unit("Empty Ability Unit", uid="u-empty", pts=50, profiles=[]),
                _make_unit(
                    "Multi Profile Unit",
                    uid="u-multi",
                    pts=100,
                    profiles=[
                        {
                            "name": "Model A",
                            "typeName": "Unit",
                            "characteristics": [{"name": "T", "$text": "5"}],
                        },
                        {
                            "name": "Model B",
                            "typeName": "Unit",
                            "characteristics": [{"name": "T", "$text": "4"}],
                        },
                    ],
                ),
                _make_unit(
                    "Link Only Unit",
                    uid="u-link",
                    pts=100,
                    entry_links=[{"name": "Enhancements", "targetId": "fix-1-enh-grp"}],
                ),
                _make_unit("Zero Enh Unit", uid="u-zero", pts=100),
            ],
            detachments=[
                _make_detachment(
                    "Test Detachment",
                    did="d-1",
                    dp=2,
                    abilities=[("Det Rule", "Units gain Stealth.")],
                )
            ],
            enhancements={
                "Test Detachment": [_make_enhancement("Test Enh", eid="enh-ok", pts=25)]
            },
        )
        _write_json(td / "Fixture.json", cat)
        return load_corpus(td)

    def test_all_assertion_types_pass_and_fail_and_catch_silent_traps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            corpus = self._build_fixture_corpus(td_path)
            defined = collect_corpus_enhancement_ids(corpus)
            adir = td_path / "assertions"

            # Passing set covering every check type
            _write_json(
                adir / "pass.json",
                {
                    "schemaVersion": 1,
                    "faction": "pass-faction",
                    "assertions": [
                        {
                            "id": "p-cat-present",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "category-present",
                            "expected": "Frame",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-cat-absent",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "category-absent",
                            "expected": "Aircraft",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-prof-field",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "profile-field-equals",
                            "field": "InSv",
                            "expected": "4+",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-ab-contains",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "ability-text-contains",
                            "ability": "Relentless March (Aura)",
                            "expected": 'add 2" to move',
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-ab-not-contains",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "ability-text-not-contains",
                            "ability": "Relentless March (Aura)",
                            "expected": "(excluding Monster units)",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-base",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "points-equals",
                            "expected": 80,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-band",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "points-equals",
                            "band": 6,
                            "expected": 160,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-tier",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "points-equals",
                            "band": 3,
                            "copyTier": 2,
                            "expected": 100,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-wargear",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "points-equals",
                            "wargear": "Multi-melta",
                            "expected": 10,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-enh",
                            "catalogue": "Fixture.json",
                            "target": "Test Enh",
                            "targetType": "enhancement",
                            "detachment": "Test Detachment",
                            "check": "points-equals",
                            "expected": 25,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-pts-dp",
                            "catalogue": "Fixture.json",
                            "target": "Test Detachment",
                            "targetType": "detachment",
                            "check": "points-equals",
                            "field": "Detachment Points",
                            "expected": 2,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-leader",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "leader-list-equals",
                            "role": "Leader",
                            "expected": ["Unit Beta", "Unit Alpha"],
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-enh-count-1",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "enhancement-eligible-count",
                            "expected": 1,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "p-enh-count-0",
                            "catalogue": "Fixture.json",
                            "target": "Zero Enh Unit",
                            "check": "enhancement-eligible-count",
                            "expected": 0,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                    ],
                },
            )
            findings, cov = run_errata_assertions(corpus, adir, defined)
            self.assertEqual(findings, [])
            self.assertEqual(cov["assertions_passed"], 14)

            # Failing + adversarial silent-pass trap set
            _write_json(
                adir / "fail.json",
                {
                    "schemaVersion": 1,
                    "faction": "fail-faction",
                    "assertions": [
                        {
                            "id": "f-cat-present",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "category-present",
                            "expected": "Aircraft",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-cat-absent-on-missing-unit",
                            "catalogue": "Fixture.json",
                            "target": "Renamed Nonexistent Unit",
                            "check": "category-absent",
                            "expected": "Aircraft",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-prof-multi-mismatch",
                            "catalogue": "Fixture.json",
                            "target": "Multi Profile Unit",
                            "check": "profile-field-equals",
                            "field": "T",
                            "expected": "5",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-ab-not-contains-missing-ability",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "ability-text-not-contains",
                            "ability": "Renamed Missing Ability",
                            "expected": "anything",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-ab-not-contains-empty-star",
                            "catalogue": "Fixture.json",
                            "target": "Empty Ability Unit",
                            "check": "ability-text-not-contains",
                            "ability": "*",
                            "expected": "Hover",
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-pts-wrong",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "points-equals",
                            "band": 6,
                            "expected": 150,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-leader-wrong",
                            "catalogue": "Fixture.json",
                            "target": "Screamers",
                            "check": "leader-list-equals",
                            "expected": ["Unit Alpha"],
                            "source": "test",
                            "date": "2026-12-14",
                        },
                        {
                            "id": "f-enh-0-with-link-only",
                            "catalogue": "Fixture.json",
                            "target": "Link Only Unit",
                            "check": "enhancement-eligible-count",
                            "expected": 0,
                            "source": "test",
                            "date": "2026-12-14",
                        },
                    ],
                },
            )
            findings2, cov2 = run_errata_assertions(corpus, adir, defined)
            self.assertEqual(cov2["assertions_failed"], 8)
            failed_ids = {f.details["assertion_id"] for f in findings2}
            self.assertEqual(
                failed_ids,
                {
                    "f-cat-present",
                    "f-cat-absent-on-missing-unit",
                    "f-prof-multi-mismatch",
                    "f-ab-not-contains-missing-ability",
                    "f-ab-not-contains-empty-star",
                    "f-pts-wrong",
                    "f-leader-wrong",
                    "f-enh-0-with-link-only",
                },
            )


class TestOverlayObsolescenceAndBaselineDiffing(unittest.TestCase):
    def test_overlay_obsolescence_from_source_verdicts_and_genuinely_obsolete_fixture(self) -> None:
        """Genuine obsolescence: raw data already carries target -> verdict noop -> checker flags it;
        applied-at-source entry is NOT flagged even after being baked into catalogues."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            raw_dir = td_path / "raw"
            baked_dir = td_path / "baked"
            _write_json(
                raw_dir / ".wahapedia-state.json",
                {"wahapedia_last_update": "2026-12-16 09:00:00"},
            )
            _write_json(
                raw_dir / "Chaos - Chaos Space Marines.json",
                _make_catalogue(
                    "CSM",
                    cid="csm-1",
                    units=[_make_unit("Marine", pts=100)],
                    detachments=[
                        # Already at target DP=2 in raw data -> genuinely obsolete (noop)
                        _make_detachment("Renegade Raiders", did="d1", dp=2),
                        # Still DP=3 in raw data -> actively needed (applied)
                        _make_detachment("Huron's Marauders", did="d2", dp=3),
                    ],
                ),
            )
            ov_path = _write_json(
                td_path / "overlay.json",
                [
                    {
                        "catalogue": "Chaos - Chaos Space Marines.json",
                        "entry": "Renegade Raiders",
                        "field": "Detachment Points",
                        "value": 2,
                        "source": "GW Dec 2026",
                        "date": "2026-12-12",
                        "note": "Already 2 DP in raw data",
                    },
                    {
                        "catalogue": "Chaos - Chaos Space Marines.json",
                        "entry": "Huron's Marauders",
                        "field": "Detachment Points",
                        "value": 2,
                        "source": "GW Dec 2026",
                        "date": "2026-12-12",
                        "note": "Still 3 DP in raw data",
                    },
                ],
            )
            # 1. Evaluate verdicts against raw data (must not modify raw files)
            raw_before = (raw_dir / "Chaos - Chaos Space Marines.json").read_bytes()
            verdicts = evaluate_overlay_verdicts(catalogue_dir=raw_dir, overlay_path=ov_path)
            self.assertEqual(
                (raw_dir / "Chaos - Chaos Space Marines.json").read_bytes(), raw_before
            )
            verdicts_path = write_source_verdicts(verdicts, td_path / "source_verdicts.json")

            # 2. Simulate baked catalogues (both detachments now DP=2 on disk)
            _write_json(
                baked_dir / ".wahapedia-state.json",
                {"wahapedia_last_update": "2026-12-16 09:00:00"},
            )
            _write_json(
                baked_dir / "Chaos - Chaos Space Marines.json",
                _make_catalogue(
                    "CSM",
                    cid="csm-1",
                    units=[_make_unit("Marine", pts=100)],
                    detachments=[
                        _make_detachment("Renegade Raiders", did="d1", dp=2),
                        _make_detachment("Huron's Marauders", did="d2", dp=2),
                    ],
                ),
            )
            # Even if a baked reconcile-report says both are noop, checker uses source_verdicts
            baked_rec_report = _write_json(
                td_path / "gw-reconcile-report.json",
                {
                    "factions": [
                        {
                            "catalogue": "Chaos - Chaos Space Marines.json",
                            "overlay_applied": [],
                            "overlay_noops": [
                                {"catalogue": "Chaos - Chaos Space Marines.json", "entry": "Huron's Marauders", "field": "Detachment Points", "kind": "field-set"},
                                {"catalogue": "Chaos - Chaos Space Marines.json", "entry": "Renegade Raiders", "field": "Detachment Points", "kind": "field-set"},
                            ],
                            "overlay_errors": [],
                        }
                    ]
                },
            )

            corpus = load_corpus(baked_dir)
            findings, cov, obsolete = check_overlay_obsolescence(
                corpus,
                source_verdicts_path=verdicts_path,
                overlay_path=ov_path,
                reconcile_report_path=baked_rec_report,
            )
            self.assertEqual(cov["mode"], "source-verdicts")
            self.assertEqual(cov["overlay_applied"], 1)
            self.assertEqual(cov["overlay_noops"], 1)
            self.assertEqual(cov["overlay_errors"], 0)
            self.assertEqual(len(obsolete), 1)
            self.assertEqual(obsolete[0]["entry"], "Renegade Raiders")
            self.assertEqual(obsolete[0]["source"], "GW Dec 2026")
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].check, CHECK_OVERLAY_OBSOLESCENCE)
            self.assertEqual(
                findings[0].key,
                f"{CHECK_OVERLAY_OBSOLESCENCE}::Chaos - Chaos Space Marines.json::field-set::Renegade Raiders::Detachment Points",
            )

    def test_overlay_obsolescence_edge_cases(self) -> None:
        """Covers: entry added post-sync, missing state file, differing Wahapedia stamp,
        verdict error on one entry, and stale verdict for retired entry (CSM precedent)."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cat_dir = td_path / "cats"
            _write_json(
                cat_dir / ".wahapedia-state.json",
                {"wahapedia_last_update": "2026-12-20 12:00:00"},
            )
            _write_json(
                cat_dir / "Necrons.json",
                _make_catalogue(
                    "Necrons",
                    cid="nec-1",
                    units=[
                        _make_unit(
                            "The Silent King",
                            uid="u-tsk",
                            pts=420,
                            profiles=[
                                {
                                    "name": "Relentless March (Aura)",
                                    "typeName": "Abilities",
                                    "characteristics": [
                                        {
                                            "name": "Description",
                                            "$text": "Completely rewritten ability text.",
                                        }
                                    ],
                                }
                            ],
                        ),
                        _make_unit("Warriors", uid="u-w", pts=100),
                        _make_unit("Immortals", uid="u-i", pts=70),
                    ],
                ),
            )
            corpus = load_corpus(cat_dir)

            # Edge case 1: State file missing entirely -> clean, no findings, no exception
            missing_findings, missing_cov, missing_obs = check_overlay_obsolescence(
                corpus,
                source_verdicts_path=td_path / "does-not-exist.json",
                overlay_path=DEFAULT_OVERLAY_PATH,
            )
            self.assertEqual(missing_findings, [])
            self.assertEqual(missing_obs, [])
            self.assertEqual(missing_cov["mode"], "no-source-verdicts")

            # Build raw fixture to produce:
            # - Warriors: applied (90 -> 100)
            # - The Silent King: error (guard mismatch — must not abort verdict mode or flag obsolete)
            # - Retired Unit: noop (will be removed from overlay.json later -> CSM retirement precedent)
            raw_dir = td_path / "raw"
            _write_json(
                raw_dir / ".wahapedia-state.json",
                {"wahapedia_last_update": "2026-12-15 11:53:37"},  # differs from cat_dir's 2026-12-20!
            )
            _write_json(
                raw_dir / "Necrons.json",
                _make_catalogue(
                    "Necrons",
                    cid="nec-1",
                    units=[
                        _make_unit(
                            "The Silent King",
                            uid="u-tsk",
                            pts=420,
                            profiles=[
                                {
                                    "name": "Relentless March (Aura)",
                                    "typeName": "Abilities",
                                    "characteristics": [
                                        {
                                            "name": "Description",
                                            "$text": "Unexpected wording without guard.",
                                        }
                                    ],
                                }
                            ],
                        ),
                        _make_unit("Warriors", uid="u-w", pts=90),
                        _make_unit("Retired Unit", uid="u-ret", pts=50),
                    ],
                ),
            )
            sync_overlay = _write_json(
                td_path / "overlay-at-sync.json",
                [
                    {
                        "kind": KIND_POINTS_SET,
                        "catalogue": "Necrons.json",
                        "entry": "Warriors",
                        "points": {"base": 100},
                        "source": "MFM",
                        "date": "2026-12-15",
                        "note": "Applied at source",
                    },
                    {
                        "kind": KIND_ABILITY_TEXT_REPLACE,
                        "catalogue": "Necrons.json",
                        "entry": "The Silent King",
                        "ability": "Relentless March (Aura)",
                        "guard": "(excluding Monster units)",
                        "value": "New text.",
                        "source": "Errata",
                        "date": "2026-12-15",
                        "note": "Guard mismatch -> error verdict",
                    },
                    {
                        "kind": KIND_POINTS_SET,
                        "catalogue": "Necrons.json",
                        "entry": "Retired Unit",
                        "points": {"base": 50},
                        "source": "MFM",
                        "date": "2026-12-15",
                        "note": "Noop at sync, later retired",
                    },
                ],
            )
            verdicts = evaluate_overlay_verdicts(catalogue_dir=raw_dir, overlay_path=sync_overlay)
            self.assertEqual(verdicts.counts(), {"total": 3, "applied": 1, "noop": 1, "error": 1})
            verdicts_path = write_source_verdicts(verdicts, td_path / "source_verdicts.json")

            # Current overlay.json:
            # - Keeps Warriors (recorded applied)
            # - Keeps The Silent King (recorded error -> must NOT flag obsolete)
            # - Retires Retired Unit (stale noop in verdicts file -> must be ignored!)
            # - Adds Immortals post-sync (no verdict recorded -> no flag, no crash)
            current_overlay = _write_json(
                td_path / "overlay-current.json",
                [
                    {
                        "kind": KIND_POINTS_SET,
                        "catalogue": "Necrons.json",
                        "entry": "Warriors",
                        "points": {"base": 100},
                        "source": "MFM",
                        "date": "2026-12-15",
                        "note": "Applied at source",
                    },
                    {
                        "kind": KIND_ABILITY_TEXT_REPLACE,
                        "catalogue": "Necrons.json",
                        "entry": "The Silent King",
                        "ability": "Relentless March (Aura)",
                        "guard": "(excluding Monster units)",
                        "value": "New text.",
                        "source": "Errata",
                        "date": "2026-12-15",
                        "note": "Guard mismatch -> error verdict",
                    },
                    {
                        "kind": KIND_POINTS_SET,
                        "catalogue": "Necrons.json",
                        "entry": "Immortals",
                        "points": {"base": 70},
                        "source": "MFM",
                        "date": "2026-12-17",
                        "note": "Added after last sync (no verdict recorded)",
                    },
                ],
            )

            findings, cov, obsolete = check_overlay_obsolescence(
                corpus,
                source_verdicts_path=verdicts_path,
                overlay_path=current_overlay,
            )
            self.assertEqual(findings, [])
            self.assertEqual(obsolete, [])
            self.assertEqual(cov["mode"], "source-verdicts")
            self.assertTrue(cov["stamp_mismatch"])
            self.assertEqual(cov["verdicts_wahapedia_last_update"], "2026-12-15 11:53:37")
            self.assertEqual(cov["catalogue_wahapedia_last_update"], "2026-12-20 12:00:00")
            self.assertEqual(cov["overlay_applied"], 1)
            self.assertEqual(cov["overlay_noops"], 0)
            self.assertEqual(cov["overlay_errors"], 1)
            self.assertEqual(cov["overlay_unrecorded"], 1)
            self.assertEqual(cov["stale_verdicts_ignored"], 1)

            # Malformed state file emits input-integrity finding (never crashes)
            bad_verdicts = td_path / "bad_verdicts.json"
            bad_verdicts.write_text("{not valid json", encoding="utf-8")
            bad_f, bad_cov, _ = check_overlay_obsolescence(
                corpus,
                source_verdicts_path=bad_verdicts,
                overlay_path=current_overlay,
            )
            self.assertEqual(bad_cov["mode"], "invalid-source-verdicts")
            self.assertTrue(any(f.check == CHECK_INPUT_INTEGRITY for f in bad_f))

    def test_baseline_diffing_classifies_new_known_resolved(self) -> None:
        baseline = [
            BaselineEntry("k-known", "phantom-id-census", "Cat.json", "id-1", "Known phantom"),
            BaselineEntry("k-resolved", "detachment-registry", "Cat.json", "Old Gap", "Now synced"),
        ]
        current = [
            Finding("k-known", "phantom-id-census", "info", "Cat.json", "id-1", "msg 1"),
            Finding("k-new", "enhancement-eligibility", "error", "Cat.json", "Acastus", "msg 2"),
        ]
        new_f, known_f, resolved_f = diff_findings(current, baseline)
        self.assertEqual([f.key for f in new_f], ["k-new"])
        self.assertEqual([(f.key, r) for f, r in known_f], [("k-known", "Known phantom")])
        self.assertEqual([b.key for b in resolved_f], ["k-resolved"])

    def test_deterministic_reports_and_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cat_dir = td_path / "cats"
            _write_json(
                cat_dir / "Test.json",
                _make_catalogue(
                    "Test",
                    units=[_make_unit("Unit A", pts=0)],  # triggers 1 new finding
                    enhancements={"D1": [_make_enhancement("E1")]},
                ),
            )
            base_path = _write_json(td_path / "baseline.json", {"schemaVersion": 1, "entries": []})
            rep1_dir = td_path / "rep1"
            rep2_dir = td_path / "rep2"

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_default = cli_main(
                    [
                        "run",
                        "--catalogue-dir",
                        str(cat_dir),
                        "--no-assertions",
                        "--no-detachments",
                        "--baseline",
                        str(base_path),
                        "--report-dir",
                        str(rep1_dir),
                    ]
                )
            self.assertEqual(rc_default, 0, "Report-only mode must exit 0 even with new findings")

            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_fail = cli_main(
                    [
                        "run",
                        "--catalogue-dir",
                        str(cat_dir),
                        "--no-assertions",
                        "--no-detachments",
                        "--baseline",
                        str(base_path),
                        "--report-dir",
                        str(rep2_dir),
                        "--fail-on-new",
                    ]
                )
            self.assertEqual(rc_fail, 1)

            # Byte-for-byte deterministic output (no timestamps inside findings)
            self.assertEqual(
                (rep1_dir / "drift-report.json").read_text(encoding="utf-8"),
                (rep2_dir / "drift-report.json").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (rep1_dir / "drift-report.md").read_text(encoding="utf-8"),
                (rep2_dir / "drift-report.md").read_text(encoding="utf-8"),
            )

            # Malformed baseline returns exit code 2
            bad_base = _write_json(td_path / "bad-baseline.json", {"schemaVersion": 99})
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_cfg = cli_main(
                    [
                        "run",
                        "--catalogue-dir",
                        str(cat_dir),
                        "--no-assertions",
                        "--no-detachments",
                        "--baseline",
                        str(bad_base),
                    ]
                )
            self.assertEqual(rc_cfg, 2)

    def test_strict_config_validation_rejects_malformed_configs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Duplicate baseline keys
            dup_base = _write_json(
                td_path / "dup-base.json",
                {
                    "schemaVersion": 1,
                    "entries": [
                        {"key": "k1", "check": "c", "catalogue": "a", "target": "t", "reason": "r1"},
                        {"key": "k1", "check": "c", "catalogue": "a", "target": "t", "reason": "r2"},
                    ],
                },
            )
            with self.assertRaises(CheckerConfigError):
                load_baseline(dup_base)

            # Empty detachment list in registry
            bad_reg = _write_json(
                td_path / "bad-reg.json",
                {
                    "schemaVersion": 1,
                    "factions": [
                        {"faction": "x", "catalogue": "X.json", "source": "gw-article", "detachments": []}
                    ],
                },
            )
            with self.assertRaises(CheckerConfigError):
                load_detachment_registry(bad_reg)

            # Assertion missing required provenance ('source')
            bad_adir = td_path / "bad-assertions"
            _write_json(
                bad_adir / "bad.json",
                {
                    "schemaVersion": 1,
                    "faction": "bad",
                    "assertions": [
                        {
                            "id": "a1",
                            "catalogue": "X.json",
                            "target": "U",
                            "check": "points-equals",
                            "expected": 100,
                            "date": "2026-12-14",
                        }
                    ],
                },
            )
            with self.assertRaises(CheckerConfigError):
                load_all_assertions(bad_adir)

    def test_in_memory_overlay_does_not_fallback_to_baked_catalogues(self) -> None:
        """Without recorded source verdicts, --apply-overlay against baked catalogues must NOT
        flag entries as obsolete (never fall back to judging baked data)."""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            cat_dir = td_path / "cats"
            _write_json(
                cat_dir / "Chaos - Chaos Space Marines.json",
                _make_catalogue(
                    "CSM",
                    cid="csm-1",
                    units=[_make_unit("Marine", pts=100)],
                    detachments=[_make_detachment("Renegade Raiders", did="d1", dp=2)],
                    enhancements={"Renegade Raiders": [_make_enhancement("E1", eid="e1")]},
                ),
            )
            ov_path = _write_json(
                td_path / "overlay.json",
                [
                    {
                        "catalogue": "Chaos - Chaos Space Marines.json",
                        "entry": "Renegade Raiders",
                        "field": "Detachment Points",
                        "value": 2,
                        "source": "GW Dec 2026",
                        "date": "2026-12-12",
                        "note": "Already 2 DP in baked catalogue",
                    }
                ],
            )
            # Missing verdicts file -> no obsolescence finding even with apply_overlay=True
            report_missing = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=None,
                detachments_registry=None,
                baseline_path=None,
                apply_overlay=True,
                overlay_path=ov_path,
                source_verdicts_path=td_path / "missing-verdicts.json",
            )
            self.assertEqual(report_missing.overlay_mode, "in-memory")
            self.assertEqual(report_missing.overlay_obsolete, [])
            self.assertFalse(
                any(f.check == CHECK_OVERLAY_OBSOLESCENCE for f in report_missing.new_findings)
            )

            # With recorded noop source verdict -> flagged as obsolete
            verdicts = evaluate_overlay_verdicts(catalogue_dir=cat_dir, overlay_path=ov_path)
            verdicts_path = write_source_verdicts(verdicts, td_path / "source_verdicts.json")
            report_noop = run_errata_check(
                catalogue_dir=cat_dir,
                assertions_dir=None,
                detachments_registry=None,
                baseline_path=None,
                apply_overlay=True,
                overlay_path=ov_path,
                source_verdicts_path=verdicts_path,
            )
            self.assertEqual(len(report_noop.overlay_obsolete), 1)
            self.assertEqual(report_noop.overlay_obsolete[0]["entry"], "Renegade Raiders")
            self.assertTrue(
                any(f.check == CHECK_OVERLAY_OBSOLESCENCE for f in report_noop.new_findings)
            )


class TestCommittedConfigsAndRealDataSmoke(unittest.TestCase):
    def test_committed_registry_assertions_and_baseline_validate(self) -> None:
        reg = load_detachment_registry(DEFAULT_DETACHMENTS_REGISTRY)
        self.assertEqual(len(reg), 12)
        by_faction, files = load_all_assertions(DEFAULT_ASSERTIONS_DIR)
        self.assertEqual(len(files), 12)
        self.assertGreaterEqual(sum(len(v) for v in by_faction.values()), 600)
        baseline = load_baseline(DEFAULT_BASELINE_PATH)
        self.assertEqual(len(baseline), 140)
        verdicts = load_source_verdicts(DEFAULT_SOURCE_VERDICTS_PATH)
        overlay_entries = load_overlay(DEFAULT_OVERLAY_PATH)
        state = json.loads((REPO_ROOT / STATE_FILENAME).read_text(encoding="utf-8"))
        expected_last_update = state["wahapedia_last_update"]
        self.assertIsInstance(expected_last_update, str)
        self.assertTrue(expected_last_update.strip())
        self.assertEqual(verdicts.wahapedia_last_update, expected_last_update)
        self.assertEqual(len(verdicts.verdicts), len(overlay_entries))
        self.assertEqual(verdicts.counts()["applied"], len(overlay_entries))
        self.assertEqual(verdicts.counts()["noop"], 0)
        self.assertEqual(verdicts.counts()["error"], 0)

    def test_real_repo_post_overlay_assertions_all_pass_and_report_renders(self) -> None:
        report = run_errata_check(
            catalogue_dir=REPO_ROOT,
            assertions_dir=DEFAULT_ASSERTIONS_DIR,
            detachments_registry=DEFAULT_DETACHMENTS_REGISTRY,
            baseline_path=DEFAULT_BASELINE_PATH,
            apply_overlay=True,
            overlay_path=DEFAULT_OVERLAY_PATH,
            source_verdicts_path=DEFAULT_SOURCE_VERDICTS_PATH,
        )
        self.assertEqual(report.coverage[CHECK_ERRATA_ASSERTIONS]["assertions_failed"], 0)
        self.assertEqual(report.coverage[CHECK_LEADER_CONSISTENCY]["leader_units_checked"], 373)
        self.assertEqual(report.coverage[CHECK_OVERLAY_OBSOLESCENCE]["mode"], "source-verdicts")
        self.assertEqual(report.coverage[CHECK_OVERLAY_OBSOLESCENCE]["overlay_applied"], 19)
        self.assertEqual(report.coverage[CHECK_OVERLAY_OBSOLESCENCE]["overlay_noops"], 0)
        self.assertEqual(report.overlay_obsolete, [])
        self.assertEqual(report.new_findings, [])
        self.assertEqual(len(report.known_findings), 140)
        self.assertEqual(len(report.resolved_findings), 0)
        retired_csm_dp = {"Huron's Marauders", "Renegade Raiders", "Creations of Bile"}
        self.assertFalse(
            any(
                item["catalogue"] == "Chaos - Chaos Space Marines.json"
                and item["entry"] in retired_csm_dp
                for item in report.overlay_obsolete
            ),
            "Retired legacy CSM Detachment Points entries must not appear in overlay_obsolete",
        )

        # Ensure report serialization and Markdown rendering succeed cleanly
        payload = report_to_dict(report)
        md = render_markdown_report(report)
        self.assertIn("# Errata Drift Report", md)
        self.assertEqual(payload["summary"]["known_findings"], 140)
        with tempfile.TemporaryDirectory() as td:
            jpath, mpath = write_reports(report, Path(td))
            self.assertTrue(jpath.exists())
            self.assertTrue(mpath.exists())


if __name__ == "__main__":
    unittest.main()
