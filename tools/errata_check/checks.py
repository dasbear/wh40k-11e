"""Implementation of all 8 errata check classes."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from tools.gw_reconcile.matcher import normalize_name, pts_cost, tier_modifiers
from tools.gw_reconcile.overlay import OverlayConfigError, load_overlay
from tools.gw_reconcile.verdicts import (
    SourceVerdictsError,
    load_source_verdicts,
    read_wahapedia_last_update,
)

from .assertions import run_errata_assertions
from .config import (
    ALLY_KEYWORD_HOME_CATALOGUE,
    CHECK_CROSS_CATALOGUE,
    CHECK_DETACHMENT_REGISTRY,
    CHECK_ENHANCEMENT_ELIGIBILITY,
    CHECK_GW_RULES_CHANGES,
    CHECK_GW_RULES_SOURCE,
    CHECK_INPUT_INTEGRITY,
    CHECK_LEADER_CONSISTENCY,
    CHECK_OVERLAY_OBSOLESCENCE,
    CHECK_PHANTOM_ID_CENSUS,
    CHECK_POINTS_COVERAGE,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_SOURCE_VERDICTS_PATH,
)
from .loader import (
    LoadedCatalogue,
    LoadedCorpus,
    collect_all_enhancements,
    collect_entry_texts,
    collect_size_options,
    collect_visible_detachments,
    extract_eligible_enh_ids,
    extract_leader_associations,
    extract_leader_profile_targets,
    extract_unit_faction_keywords,
    has_enhancements_link_or_group,
    iter_units,
    normalize_text,
    unit_pricing_signature,
)
from .models import CheckerConfigError, Finding

NO_ENHANCEMENT_RE = re.compile(r"cannot\s+be\s+given\s+an\s+enhancement", re.IGNORECASE)


def collect_corpus_enhancement_ids(corpus: LoadedCorpus) -> set[str]:
    """Collect every defined enhancement ID across all loaded catalogues."""
    defined: set[str] = set()
    for cat in corpus.all_catalogues():
        for _, enh in collect_all_enhancements(cat.catalogue):
            eid = enh.get("id")
            if isinstance(eid, str) and eid.strip():
                defined.add(eid.strip())
    return defined


# ---------------------------------------------------------------------------
# Check 1: Points coverage
# ---------------------------------------------------------------------------


def check_points_coverage(corpus: LoadedCorpus) -> tuple[list[Finding], dict[str, Any]]:
    """Every unit has a cost for every size band it offers; every cost present and > 0."""
    findings: list[Finding] = []
    per_faction: dict[str, dict[str, int]] = {}
    total_units = 0
    total_bands = 0
    multi_band_units = 0

    for cat in corpus.all_catalogues():
        units = iter_units(cat.catalogue)
        cat_units = 0
        cat_bands = 0
        for unit in units:
            cat_units += 1
            total_units += 1
            uname = str(unit.get("name", "<unnamed>"))
            bc = pts_cost(unit)
            base_val: int | float | None = None

            if bc is None:
                findings.append(
                    Finding(
                        key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::missing-base-pts",
                        check=CHECK_POINTS_COVERAGE,
                        severity="error",
                        catalogue=cat.filename,
                        target=uname,
                        message=f"Unit {uname!r} is missing a base 'pts' cost entry",
                    )
                )
            else:
                raw_val = bc.get("value")
                if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
                    findings.append(
                        Finding(
                            key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::invalid-base-pts",
                            check=CHECK_POINTS_COVERAGE,
                            severity="error",
                            catalogue=cat.filename,
                            target=uname,
                            message=f"Unit {uname!r} has non-numeric base pts value: {raw_val!r}",
                        )
                    )
                else:
                    base_val = raw_val
                    if base_val <= 0:
                        findings.append(
                            Finding(
                                key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::non-positive-base-pts",
                                check=CHECK_POINTS_COVERAGE,
                                severity="error",
                                catalogue=cat.filename,
                                target=uname,
                                message=f"Unit {uname!r} has non-positive base pts cost ({base_val})",
                                details={"base_pts": base_val},
                            )
                        )

            size_opts = collect_size_options(unit)
            if size_opts:
                multi_band_units += 1
                for label, parsed_sz, child in size_opts:
                    cat_bands += 1
                    total_bands += 1
                    band_tag = str(parsed_sz) if parsed_sz is not None else normalize_name(label)
                    cc = pts_cost(child)
                    if cc is None:
                        findings.append(
                            Finding(
                                key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::band-{band_tag}-missing-pts",
                                check=CHECK_POINTS_COVERAGE,
                                severity="error",
                                catalogue=cat.filename,
                                target=uname,
                                message=f"Unit {uname!r} size band {label!r} is missing a 'pts' cost entry",
                                details={"band": label},
                            )
                        )
                        continue
                    delta = cc.get("value")
                    if isinstance(delta, bool) or not isinstance(delta, (int, float)):
                        findings.append(
                            Finding(
                                key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::band-{band_tag}-invalid-pts",
                                check=CHECK_POINTS_COVERAGE,
                                severity="error",
                                catalogue=cat.filename,
                                target=uname,
                                message=f"Unit {uname!r} size band {label!r} has non-numeric pts delta {delta!r}",
                                details={"band": label, "delta": delta},
                            )
                        )
                        continue
                    if delta < 0:
                        findings.append(
                            Finding(
                                key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::band-{band_tag}-negative-delta",
                                check=CHECK_POINTS_COVERAGE,
                                severity="error",
                                catalogue=cat.filename,
                                target=uname,
                                message=f"Unit {uname!r} size band {label!r} has negative pts delta ({delta})",
                                details={"band": label, "delta": delta},
                            )
                        )
                    if base_val is not None:
                        total_band_pts = base_val + delta
                        if total_band_pts <= 0:
                            findings.append(
                                Finding(
                                    key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::band-{band_tag}-non-positive",
                                    check=CHECK_POINTS_COVERAGE,
                                    severity="error",
                                    catalogue=cat.filename,
                                    target=uname,
                                    message=f"Unit {uname!r} size band {label!r} has non-positive total pts ({total_band_pts})",
                                    details={"band": label, "base_pts": base_val, "delta": delta, "total_pts": total_band_pts},
                                )
                            )
            else:
                cat_bands += 1
                total_bands += 1

            # Also check copy-count tier modifiers for malformed thresholds or negative increments
            for thresh, mod in tier_modifiers(unit):
                inc = mod.get("value")
                if thresh is None or isinstance(inc, bool) or not isinstance(inc, (int, float)) or inc < 0:
                    findings.append(
                        Finding(
                            key=f"{CHECK_POINTS_COVERAGE}::{cat.filename}::{uname}::invalid-tier-{thresh}",
                            check=CHECK_POINTS_COVERAGE,
                            severity="error",
                            catalogue=cat.filename,
                            target=uname,
                            message=f"Unit {uname!r} has invalid copy-surcharge tier (threshold={thresh!r}, increment={inc!r})",
                            details={"threshold": thresh, "increment": inc},
                        )
                    )

        per_faction[cat.filename] = {
            "units_checked": cat_units,
            "bands_checked": cat_bands,
        }

    if corpus.catalogues and total_units == 0:
        findings.append(
            Finding(
                key=f"{CHECK_INPUT_INTEGRITY}::(corpus)::points-coverage-zero-units",
                check=CHECK_INPUT_INTEGRITY,
                severity="error",
                catalogue="(corpus)",
                target="points-coverage",
                message="Points coverage scanned 0 units across loaded catalogues",
            )
        )

    coverage = {
        "catalogues_checked": len(per_faction),
        "units_checked": total_units,
        "bands_checked": total_bands,
        "multi_band_units_checked": multi_band_units,
        "per_faction": per_faction,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Check 2: Enhancement-eligibility scan (Acastus class)
# ---------------------------------------------------------------------------


def check_enhancement_eligibility(corpus: LoadedCorpus) -> tuple[list[Finding], dict[str, Any]]:
    """Scan every playable unit's ability/rule texts for /cannot be given an enhancement/i."""
    findings: list[Finding] = []
    playable = corpus.playable_catalogues()
    units_checked = 0
    texts_scanned = 0
    restricted_found = 0
    restricted_compliant = 0
    restricted_violating = 0
    per_faction: dict[str, dict[str, int]] = {}

    for cat in playable:
        cat_units = 0
        cat_restricted = 0
        for unit in iter_units(cat.catalogue):
            cat_units += 1
            units_checked += 1
            uname = str(unit.get("name", "<unnamed>"))
            texts = collect_entry_texts(
                unit, cat.catalogue, gs_rules=corpus.game_system_rules, recursive=True
            )
            texts_scanned += len(texts)
            matching_rules = sorted(
                {
                    nm
                    for _, nm, txt in texts
                    if NO_ENHANCEMENT_RE.search(normalize_text(txt))
                }
            )
            if not matching_rules:
                continue

            cat_restricted += 1
            restricted_found += 1
            elig_ids = extract_eligible_enh_ids(unit)
            has_link = has_enhancements_link_or_group(unit, cat.catalogue)

            if elig_ids or has_link:
                restricted_violating += 1
                findings.append(
                    Finding(
                        key=f"{CHECK_ENHANCEMENT_ELIGIBILITY}::{cat.filename}::{uname}",
                        check=CHECK_ENHANCEMENT_ELIGIBILITY,
                        severity="error",
                        catalogue=cat.filename,
                        target=uname,
                        message=(
                            f"Unit {uname!r} carries 'cannot be given an enhancement' text "
                            f"({', '.join(matching_rules)}) but grants enhancement eligibility "
                            f"({len(elig_ids)} ELIGIBLE_ENH IDs, enhancements_link={has_link})"
                        ),
                        details={
                            "matching_rules": matching_rules,
                            "eligible_enh_count": len(elig_ids),
                            "has_enhancements_link": has_link,
                        },
                    )
                )
            else:
                restricted_compliant += 1

        per_faction[cat.filename] = {
            "units_checked": cat_units,
            "restricted_units_found": cat_restricted,
        }

    coverage = {
        "catalogues_checked": len(playable),
        "units_checked": units_checked,
        "texts_scanned": texts_scanned,
        "restricted_units_found": restricted_found,
        "restricted_units_compliant": restricted_compliant,
        "restricted_units_violating": restricted_violating,
        "per_faction": per_faction,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Check 3: Leader-list consistency
# ---------------------------------------------------------------------------


def check_leader_consistency(corpus: LoadedCorpus) -> tuple[list[Finding], dict[str, Any]]:
    """Where a unit carries both an attachment list and Leader/Support text, assert they agree."""
    findings: list[Finding] = []
    playable = corpus.playable_catalogues()
    units_checked = 0
    total_units_scanned = 0
    per_faction: dict[str, dict[str, int]] = {}

    for cat in playable:
        cat_checked = 0
        for unit in iter_units(cat.catalogue):
            total_units_scanned += 1
            uname = str(unit.get("name", "<unnamed>"))
            assoc_set, assoc_raw, _labels = extract_leader_associations(unit)
            has_prof, prof_set, prof_raw = extract_leader_profile_targets(unit)

            if not has_prof:
                continue

            cat_checked += 1
            units_checked += 1

            if assoc_set and not prof_set:
                findings.append(
                    Finding(
                        key=f"{CHECK_LEADER_CONSISTENCY}::{cat.filename}::{uname}::unparseable-leader-text",
                        check=CHECK_LEADER_CONSISTENCY,
                        severity="error",
                        catalogue=cat.filename,
                        target=uname,
                        message=(
                            f"Unit {uname!r} has {len(assoc_set)} leader association(s) and a "
                            "Leader/Support profile, but 0 bulleted unit entries parsed from text"
                        ),
                        details={"association_targets": sorted(assoc_raw.values())},
                    )
                )
                continue

            if prof_set and not assoc_set:
                findings.append(
                    Finding(
                        key=f"{CHECK_LEADER_CONSISTENCY}::{cat.filename}::{uname}::missing-associations",
                        check=CHECK_LEADER_CONSISTENCY,
                        severity="error",
                        catalogue=cat.filename,
                        target=uname,
                        message=(
                            f"Unit {uname!r} lists {len(prof_set)} unit(s) in Leader/Support text "
                            "but has no structured associations"
                        ),
                        details={"profile_targets": sorted(prof_raw.values())},
                    )
                )
                continue

            if assoc_set != prof_set:
                only_assoc = sorted(assoc_raw[k] for k in (assoc_set - prof_set))
                only_prof = sorted(prof_raw[k] for k in (prof_set - assoc_set))
                findings.append(
                    Finding(
                        key=f"{CHECK_LEADER_CONSISTENCY}::{cat.filename}::{uname}",
                        check=CHECK_LEADER_CONSISTENCY,
                        severity="error",
                        catalogue=cat.filename,
                        target=uname,
                        message=(
                            f"Leader/Support list mismatch on {uname!r}: "
                            f"only_in_associations={only_assoc}, only_in_profile={only_prof}"
                        ),
                        details={
                            "only_in_associations": only_assoc,
                            "only_in_profile": only_prof,
                        },
                    )
                )

        per_faction[cat.filename] = {"leader_units_checked": cat_checked}

    coverage = {
        "catalogues_checked": len(playable),
        "total_units_scanned": total_units_scanned,
        "leader_units_checked": units_checked,
        "per_faction": per_faction,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Check 4: Phantom ID census
# ---------------------------------------------------------------------------


def check_phantom_id_census(
    corpus: LoadedCorpus, defined_enh_ids: set[str]
) -> tuple[list[Finding], dict[str, Any], dict[str, dict[str, Any]]]:
    """Every ELIGIBLE_ENH ID referenced in playable catalogues must resolve in the corpus."""
    findings: list[Finding] = []
    playable = corpus.playable_catalogues()
    census: dict[str, dict[str, Any]] = {}

    if playable and not defined_enh_ids:
        findings.append(
            Finding(
                key=f"{CHECK_INPUT_INTEGRITY}::(corpus)::zero-defined-enhancements",
                check=CHECK_INPUT_INTEGRITY,
                severity="error",
                catalogue="(corpus)",
                target="phantom-id-census",
                message="Corpus contains 0 defined enhancement IDs; cannot verify ELIGIBLE_ENH references",
            )
        )

    total_refs = 0
    total_phantom_refs = 0
    total_distinct_phantoms = 0
    units_with_elig = 0

    for cat in playable:
        cat_refs = 0
        cat_phantom_refs = 0
        phantoms: dict[str, list[str]] = defaultdict(list)

        for unit in iter_units(cat.catalogue):
            uname = str(unit.get("name", "<unnamed>"))
            ids = extract_eligible_enh_ids(unit)
            if not ids:
                continue
            units_with_elig += 1
            for eid in ids:
                cat_refs += 1
                total_refs += 1
                if eid not in defined_enh_ids:
                    cat_phantom_refs += 1
                    total_phantom_refs += 1
                    if uname not in phantoms[eid]:
                        phantoms[eid].append(uname)

        sorted_phantom_ids = sorted(phantoms.keys())
        total_distinct_phantoms += len(sorted_phantom_ids)
        census[cat.filename] = {
            "total_refs": cat_refs,
            "phantom_id_count": len(sorted_phantom_ids),
            "phantom_ref_count": cat_phantom_refs,
            "phantom_ids": sorted_phantom_ids,
        }

        for eid in sorted_phantom_ids:
            ref_units = sorted(phantoms[eid])
            findings.append(
                Finding(
                    key=f"{CHECK_PHANTOM_ID_CENSUS}::{cat.filename}::{eid}",
                    check=CHECK_PHANTOM_ID_CENSUS,
                    severity="info",
                    catalogue=cat.filename,
                    target=eid,
                    message=(
                        f"Unresolved ELIGIBLE_ENH ID {eid!r} in {cat.filename} "
                        f"({len(ref_units)} unit reference(s))"
                    ),
                    details={
                        "phantom_id": eid,
                        "reference_count": len(ref_units),
                        "units": ref_units,
                    },
                )
            )

    coverage = {
        "catalogues_checked": len(playable),
        "defined_enhancements_in_corpus": len(defined_enh_ids),
        "units_with_eligible_enh": units_with_elig,
        "total_refs_checked": total_refs,
        "total_phantom_refs": total_phantom_refs,
        "total_phantom_ids_by_catalogue": total_distinct_phantoms,
    }
    return findings, coverage, census


# ---------------------------------------------------------------------------
# Check 5: Cross-catalogue agreement
# ---------------------------------------------------------------------------


def _find_canonical_home(
    host_cat: LoadedCatalogue, faction_kws: list[str], corpus: LoadedCorpus
) -> str | None:
    """If a unit in `host_cat` is an embedded ally copy, return its canonical home catalogue."""
    for kw in faction_kws:
        home = ALLY_KEYWORD_HOME_CATALOGUE.get(kw)
        if home and home != host_cat.filename and home in corpus.catalogues:
            # Skip when host itself IS a different chaos legion's native unit (e.g. Heretic Astartes in CSM)
            return home
    return None


def check_cross_catalogue_agreement(corpus: LoadedCorpus) -> tuple[list[Finding], dict[str, Any]]:
    """Units representing the same datasheet across catalogues must agree on bands & surcharges.

    Checks three classes:
    1. Embedded ally copies (e.g. WE Blood Legions, DG Plague Legions, TS Scintillating Legions,
       EC Legions of Excess, GSC Astra Militarum/Tyranids, CK/CD Heretic Astartes, IK AdMech)
       against their canonical home faction catalogue.
    2. Shared library <-> playable catalogue copies (matching `faction_ids`).
    3. Any two catalogues carrying a unit with the same normalized name AND identical/overlapping
       `Faction:` keywords (or both carrying no `Faction:` keywords, e.g. synthetic fixtures).
    """
    findings: list[Finding] = []
    seen_finding_keys: set[str] = set()

    # Index every unit by catalogue -> normalized name -> (raw_name, signature, faction_kws)
    cat_index: dict[str, dict[str, tuple[str, dict[str, Any], list[str]]]] = {}
    by_name: dict[str, list[tuple[LoadedCatalogue, str, dict[str, Any], list[str]]]] = defaultdict(list)

    for cat in corpus.all_catalogues():
        idx: dict[str, tuple[str, dict[str, Any], list[str]]] = {}
        for unit in iter_units(cat.catalogue):
            raw_name = str(unit.get("name", "<unnamed>"))
            norm = normalize_name(raw_name)
            sig = unit_pricing_signature(unit)
            kws = extract_unit_faction_keywords(unit)
            idx[norm] = (raw_name, sig, kws)
            by_name[norm].append((cat, raw_name, sig, kws))
        cat_index[cat.filename] = idx

    def _emit_disagreement(
        key: str,
        catalogue: str,
        unit_name: str,
        other_catalogue: str,
        sig_a: dict[str, Any],
        sig_b: dict[str, Any],
        relation: str,
    ) -> None:
        if key in seen_finding_keys:
            return
        seen_finding_keys.add(key)
        findings.append(
            Finding(
                key=key,
                check=CHECK_CROSS_CATALOGUE,
                severity="error",
                catalogue=catalogue,
                target=unit_name,
                message=(
                    f"Cross-catalogue pricing disagreement ({relation}) for {unit_name!r}: "
                    f"{catalogue}={sig_a} vs {other_catalogue}={sig_b}"
                ),
                details={
                    "relation": relation,
                    "catalogue_a": catalogue,
                    "pricing_a": sig_a,
                    "catalogue_b": other_catalogue,
                    "pricing_b": sig_b,
                },
            )
        )

    ally_pairs_checked = 0
    library_pairs_checked = 0
    same_faction_pairs_checked = 0
    distinct_faction_homonyms = 0
    compared_pairs: set[tuple[str, str, str]] = set()

    # 1. Embedded ally copies vs canonical home catalogue
    for cat in corpus.playable_catalogues():
        for norm, (raw_name, sig, kws) in sorted(cat_index[cat.filename].items()):
            home_fn = _find_canonical_home(cat, kws, corpus)
            if home_fn is None:
                continue
            home_entry = cat_index.get(home_fn, {}).get(norm)
            if home_entry is None:
                continue
            pair_id = (norm, *sorted((cat.filename, home_fn)))
            compared_pairs.add(pair_id)
            ally_pairs_checked += 1
            _hname, home_sig, _hkws = home_entry
            if sig != home_sig:
                _emit_disagreement(
                    key=f"{CHECK_CROSS_CATALOGUE}::{cat.filename}::{raw_name}::vs::{home_fn}",
                    catalogue=cat.filename,
                    unit_name=raw_name,
                    other_catalogue=home_fn,
                    sig_a=sig,
                    sig_b=home_sig,
                    relation="embedded-ally-vs-home",
                )

    # 2. Library <-> Playable pairs (same faction_ids)
    for lib_cat in corpus.library_catalogues():
        if not lib_cat.faction_ids:
            continue
        lib_idx = cat_index[lib_cat.filename]
        for play_cat in corpus.playable_catalogues():
            if not any(fid in play_cat.faction_ids for fid in lib_cat.faction_ids):
                continue
            play_idx = cat_index[play_cat.filename]
            for norm in sorted(set(lib_idx.keys()) & set(play_idx.keys())):
                pair_id = (norm, *sorted((lib_cat.filename, play_cat.filename)))
                if pair_id in compared_pairs:
                    continue
                compared_pairs.add(pair_id)
                library_pairs_checked += 1
                raw_name, lib_sig, _ = lib_idx[norm]
                _, play_sig, _ = play_idx[norm]
                if lib_sig != play_sig:
                    _emit_disagreement(
                        key=f"{CHECK_CROSS_CATALOGUE}::{lib_cat.filename}::{raw_name}::vs::{play_cat.filename}",
                        catalogue=lib_cat.filename,
                        unit_name=raw_name,
                        other_catalogue=play_cat.filename,
                        sig_a=lib_sig,
                        sig_b=play_sig,
                        relation="library-vs-playable",
                    )

    # 3. General same-faction / untagged cross-catalogue pairs (also covers synthetic test fixtures)
    for norm, entries in sorted(by_name.items()):
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            cat_a, name_a, sig_a, kws_a = entries[i]
            for j in range(i + 1, len(entries)):
                cat_b, _name_b, sig_b, kws_b = entries[j]
                if cat_a.filename == cat_b.filename:
                    continue
                pair_id = (norm, *sorted((cat_a.filename, cat_b.filename)))
                if pair_id in compared_pairs:
                    continue
                set_a, set_b = set(kws_a), set(kws_b)
                # Compare if both share the exact same Faction keyword set (including both empty)
                if set_a == set_b:
                    compared_pairs.add(pair_id)
                    same_faction_pairs_checked += 1
                    if sig_a != sig_b:
                        fn_lo, fn_hi = sorted((cat_a.filename, cat_b.filename))
                        sa, sb = (sig_a, sig_b) if cat_a.filename == fn_lo else (sig_b, sig_a)
                        _emit_disagreement(
                            key=f"{CHECK_CROSS_CATALOGUE}::{fn_lo}::{name_a}::vs::{fn_hi}",
                            catalogue=fn_lo,
                            unit_name=name_a,
                            other_catalogue=fn_hi,
                            sig_a=sa,
                            sig_b=sb,
                            relation="same-faction-cross-catalogue",
                        )
                else:
                    distinct_faction_homonyms += 1

    coverage = {
        "shared_unit_names_found": sum(1 for v in by_name.values() if len({c.filename for c, _, _, _ in v}) >= 2),
        "ally_pairs_checked": ally_pairs_checked,
        "library_pairs_checked": library_pairs_checked,
        "same_faction_pairs_checked": same_faction_pairs_checked,
        "total_pairs_checked": ally_pairs_checked + library_pairs_checked + same_faction_pairs_checked,
        "distinct_faction_homonyms_skipped": distinct_faction_homonyms,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Check 6: Detachment registry
# ---------------------------------------------------------------------------


def load_detachment_registry(registry_path: Path) -> list[dict[str, Any]]:
    """Load and strictly validate registries/detachments.json."""
    if not registry_path.exists():
        raise CheckerConfigError(f"Detachment registry not found: {registry_path}")
    try:
        raw = json.loads(registry_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CheckerConfigError(f"Malformed detachment registry JSON in {registry_path}: {exc}") from exc

    if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
        raise CheckerConfigError(f"{registry_path}: expected object with schemaVersion == 1")
    factions = raw.get("factions")
    if not isinstance(factions, list) or not factions:
        raise CheckerConfigError(f"{registry_path}: 'factions' must be a non-empty list")

    valid_sources = {"gw-article", "data-seeded"}
    seen_factions: set[str] = set()
    validated: list[dict[str, Any]] = []

    for idx, entry in enumerate(factions):
        ctx = f"{registry_path.name}#factions[{idx}]"
        if not isinstance(entry, dict):
            raise CheckerConfigError(f"{ctx}: must be an object")
        for key in ("faction", "catalogue", "source", "detachments"):
            if key not in entry:
                raise CheckerConfigError(f"{ctx}: missing required key {key!r}")
        faction = entry["faction"]
        catalogue = entry["catalogue"]
        source = entry["source"]
        dets = entry["detachments"]
        if not isinstance(faction, str) or not faction.strip():
            raise CheckerConfigError(f"{ctx}: 'faction' must be a non-empty string")
        if faction in seen_factions:
            raise CheckerConfigError(f"{ctx}: duplicate faction {faction!r}")
        seen_factions.add(faction)
        if not isinstance(catalogue, str) or not catalogue.strip():
            raise CheckerConfigError(f"{ctx}: 'catalogue' must be a non-empty string")
        if source not in valid_sources:
            raise CheckerConfigError(f"{ctx}: 'source' must be one of {sorted(valid_sources)}")
        if not isinstance(dets, list) or not dets or any(
            not isinstance(d, str) or not d.strip() for d in dets
        ):
            raise CheckerConfigError(f"{ctx}: 'detachments' must be a non-empty list of strings")
        validated.append(entry)

    return validated


def check_detachment_registry(
    corpus: LoadedCorpus, registry_path: Path
) -> tuple[list[Finding], dict[str, Any]]:
    """Assert every expected detachment in registries/detachments.json exists and is visible."""
    entries = load_detachment_registry(registry_path)
    findings: list[Finding] = []
    per_faction: dict[str, dict[str, Any]] = {}
    total_expected = 0
    total_present = 0
    total_missing = 0

    for entry in entries:
        faction = entry["faction"]
        cat_fn = entry["catalogue"]
        source = entry["source"]
        expected_dets = entry["detachments"]
        total_expected += len(expected_dets)

        cat = corpus.catalogues.get(cat_fn)
        if cat is None:
            total_missing += len(expected_dets)
            findings.append(
                Finding(
                    key=f"{CHECK_DETACHMENT_REGISTRY}::{cat_fn}::missing-catalogue",
                    check=CHECK_DETACHMENT_REGISTRY,
                    severity="error",
                    catalogue=cat_fn,
                    target=faction,
                    message=f"Registry catalogue {cat_fn!r} for faction {faction!r} not found in corpus",
                    details={"faction": faction, "source": source},
                )
            )
            per_faction[faction] = {
                "catalogue": cat_fn,
                "source": source,
                "expected": len(expected_dets),
                "present": 0,
                "missing": len(expected_dets),
            }
            continue

        visible = collect_visible_detachments(corpus, cat)
        visible_norm = {normalize_name(str(d.get("name", ""))) for _, d in visible}

        present = 0
        missing = 0
        for det_name in expected_dets:
            if normalize_name(det_name) in visible_norm:
                present += 1
                total_present += 1
            else:
                missing += 1
                total_missing += 1
                findings.append(
                    Finding(
                        key=f"{CHECK_DETACHMENT_REGISTRY}::{cat_fn}::{det_name}",
                        check=CHECK_DETACHMENT_REGISTRY,
                        severity="warning",
                        catalogue=cat_fn,
                        target=det_name,
                        message=(
                            f"Expected detachment {det_name!r} for {faction} ({source}) "
                            f"is absent from {cat_fn} (sync gap)"
                        ),
                        details={
                            "faction": faction,
                            "source": source,
                            "kind": "sync-gap",
                        },
                    )
                )

        per_faction[faction] = {
            "catalogue": cat_fn,
            "source": source,
            "expected": len(expected_dets),
            "present": present,
            "missing": missing,
        }

    coverage = {
        "factions_checked": len(entries),
        "detachments_expected": total_expected,
        "detachments_present": total_present,
        "detachments_missing": total_missing,
        "per_faction": per_faction,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Check 8: Overlay obsolescence (source-verdict driven)
# ---------------------------------------------------------------------------


def check_overlay_obsolescence(
    corpus: LoadedCorpus,
    *,
    source_verdicts_path: Path | None = DEFAULT_SOURCE_VERDICTS_PATH,
    overlay_path: Path | None = DEFAULT_OVERLAY_PATH,
    reconcile_report_path: Path | None = None,
) -> tuple[list[Finding], dict[str, Any], list[dict[str, Any]]]:
    """Flag an overlay entry ONLY when its recorded raw-source verdict is 'noop'.

    Never falls back to judging against baked catalogues (disk or in-memory overlay
    outcomes, or gw-reconcile-report.json). Missing state file or unrecorded entries
    are never flagged. Stale verdicts for retired entries absent from overlay.json
    are ignored.
    """
    del reconcile_report_path  # Retained in signature for CLI/API compatibility; unused by design.

    if source_verdicts_path is None or not source_verdicts_path.exists():
        return (
            [],
            {
                "mode": "no-source-verdicts",
                "verdicts_wahapedia_last_update": "",
                "catalogue_wahapedia_last_update": read_wahapedia_last_update(corpus.catalogue_dir),
                "stamp_mismatch": False,
                "overlay_entries": 0,
                "overlay_applied": 0,
                "overlay_noops": 0,
                "overlay_errors": 0,
                "overlay_unrecorded": 0,
                "stale_verdicts_ignored": 0,
            },
            [],
        )

    try:
        verdicts_report = load_source_verdicts(source_verdicts_path)
    except SourceVerdictsError as exc:
        return (
            [
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(source-verdicts)::invalid-file",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(source-verdicts)",
                    target=str(source_verdicts_path),
                    message=str(exc),
                )
            ],
            {
                "mode": "invalid-source-verdicts",
                "verdicts_wahapedia_last_update": "",
                "catalogue_wahapedia_last_update": read_wahapedia_last_update(corpus.catalogue_dir),
                "stamp_mismatch": False,
                "overlay_entries": 0,
                "overlay_applied": 0,
                "overlay_noops": 0,
                "overlay_errors": 0,
                "overlay_unrecorded": 0,
                "stale_verdicts_ignored": 0,
            },
            [],
        )

    if overlay_path is None:
        return (
            [],
            {
                "mode": "skipped-no-overlay",
                "verdicts_wahapedia_last_update": verdicts_report.wahapedia_last_update,
                "catalogue_wahapedia_last_update": read_wahapedia_last_update(corpus.catalogue_dir),
                "stamp_mismatch": False,
                "overlay_entries": 0,
                "overlay_applied": 0,
                "overlay_noops": 0,
                "overlay_errors": 0,
                "overlay_unrecorded": 0,
                "stale_verdicts_ignored": len(verdicts_report.verdicts),
            },
            [],
        )

    try:
        overlay_entries = load_overlay(overlay_path)
    except OverlayConfigError as exc:
        return (
            [
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(overlay)::invalid-overlay",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(overlay)",
                    target=str(overlay_path),
                    message=f"Failed to load overlay for obsolescence check: {exc}",
                )
            ],
            {
                "mode": "invalid-overlay",
                "verdicts_wahapedia_last_update": verdicts_report.wahapedia_last_update,
                "catalogue_wahapedia_last_update": read_wahapedia_last_update(corpus.catalogue_dir),
                "stamp_mismatch": False,
                "overlay_entries": 0,
                "overlay_applied": 0,
                "overlay_noops": 0,
                "overlay_errors": 0,
                "overlay_unrecorded": 0,
                "stale_verdicts_ignored": 0,
            },
            [],
        )

    catalogue_stamp = read_wahapedia_last_update(corpus.catalogue_dir)
    verdicts_stamp = verdicts_report.wahapedia_last_update
    stamp_mismatch = bool(verdicts_stamp and catalogue_stamp and verdicts_stamp != catalogue_stamp)

    findings: list[Finding] = []
    obsolete_records: list[dict[str, Any]] = []
    applied_count = 0
    error_count = 0
    unrecorded_count = 0

    current_keys: set[str] = set()
    for ov in sorted(
        overlay_entries,
        key=lambda x: (x.catalogue, x.entry, x.kind, x.field_label()),
    ):
        ekey = ov.entry_key()
        current_keys.add(ekey)
        verdict = verdicts_report.verdicts.get(ekey)
        if verdict is None:
            unrecorded_count += 1
            continue

        if verdict.status == "applied":
            applied_count += 1
            continue

        if verdict.status == "error":
            # Recorded source error is not proof of obsolescence; never flag as obsolete.
            error_count += 1
            continue

        if verdict.status == "noop":
            field_lbl = ov.field_label()
            rec = {
                "catalogue": ov.catalogue,
                "entry": ov.entry,
                "kind": ov.kind,
                "field": field_lbl,
                "source": ov.source,
                "date": ov.date,
                "note": ov.note,
                "detail": verdict.detail,
                "wahapedia_last_update": verdicts_stamp,
            }
            obsolete_records.append(rec)
            findings.append(
                Finding(
                    key=f"{CHECK_OVERLAY_OBSOLESCENCE}::{ekey}",
                    check=CHECK_OVERLAY_OBSOLESCENCE,
                    severity="info",
                    catalogue=ov.catalogue,
                    target=f"{ov.entry} / {field_lbl}",
                    message=(
                        f"Overlay entry [{ov.kind}] {ov.entry!r} ({field_lbl}) is possibly obsolete — "
                        "no-op against raw source data"
                    ),
                    details=rec,
                )
            )

    stale_count = sum(1 for k in verdicts_report.verdicts if k not in current_keys)

    coverage = {
        "mode": "source-verdicts",
        "verdicts_wahapedia_last_update": verdicts_stamp,
        "catalogue_wahapedia_last_update": catalogue_stamp,
        "stamp_mismatch": stamp_mismatch,
        "overlay_entries": len(overlay_entries),
        "overlay_applied": applied_count,
        "overlay_noops": len(obsolete_records),
        "overlay_errors": error_count,
        "overlay_unrecorded": unrecorded_count,
        "stale_verdicts_ignored": stale_count,
    }
    return findings, coverage, obsolete_records


# ---------------------------------------------------------------------------
# Check 9: GW rules changes (consuming diff artifact from tools/gw_rules)
# ---------------------------------------------------------------------------


def check_gw_rules_changes(
    gw_rules_diff_path: Path | None,
) -> tuple[list[Finding], dict[str, Any]]:
    """Consume gw-rules-diff.json and emit gw-rules-changes / gw-rules-source findings."""
    if gw_rules_diff_path is None:
        return (
            [],
            {
                "mode": "skipped-no-diff-artifact",
                "factions_watched": 0,
                "documents_tracked": 0,
                "candidates": 0,
                "source_warnings": 0,
            },
        )

    if not gw_rules_diff_path.exists():
        return (
            [
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(gw-rules-diff)::missing-file",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(gw-rules-diff)",
                    target=str(gw_rules_diff_path),
                    message=f"GW rules diff artifact not found: {gw_rules_diff_path}",
                )
            ],
            {
                "mode": "missing-diff-artifact",
                "factions_watched": 0,
                "documents_tracked": 0,
                "candidates": 0,
                "source_warnings": 0,
            },
        )

    try:
        raw = json.loads(gw_rules_diff_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return (
            [
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(gw-rules-diff)::invalid-json",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(gw-rules-diff)",
                    target=str(gw_rules_diff_path),
                    message=f"Malformed JSON in GW rules diff artifact {gw_rules_diff_path}: {exc}",
                )
            ],
            {
                "mode": "invalid-diff-artifact",
                "factions_watched": 0,
                "documents_tracked": 0,
                "candidates": 0,
                "source_warnings": 0,
            },
        )

    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("candidates"), list)
        or not isinstance(raw.get("source_warnings"), list)
    ):
        return (
            [
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(gw-rules-diff)::invalid-schema",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(gw-rules-diff)",
                    target=str(gw_rules_diff_path),
                    message=f"GW rules diff artifact {gw_rules_diff_path} missing 'candidates' or 'source_warnings' list",
                )
            ],
            {
                "mode": "invalid-diff-artifact",
                "factions_watched": 0,
                "documents_tracked": 0,
                "candidates": 0,
                "source_warnings": 0,
            },
        )

    findings: list[Finding] = []
    candidates_count = 0
    warnings_count = 0

    for idx, item in enumerate(raw["candidates"]):
        if not isinstance(item, dict):
            continue
        candidates_count += 1
        faction = str(item.get("faction", "")).strip() or "unknown"
        catalogue = str(item.get("catalogue", "")).strip() or faction
        heading = str(item.get("section_heading", "")).strip() or f"section-{idx}"
        change_type = str(item.get("change_type", "modified")).strip()
        source_type = str(item.get("source_type", "faction-updates")).strip()
        source_url = str(item.get("source_url", "")).strip()
        doc_date = str(item.get("document_date", "")).strip()
        before_excerpt = str(item.get("before_excerpt", ""))
        after_excerpt = str(item.get("after_excerpt", ""))
        note = str(item.get("note", "")).strip()
        finding_key = str(item.get("finding_key", "")).strip()
        if not finding_key:
            finding_key = f"{CHECK_GW_RULES_CHANGES}::{faction}::{heading}::{change_type}"

        if source_type == "document-pdf":
            msg = (
                f"GW rules PDF {heading!r} ({change_type}, date={doc_date or 'unknown'}): "
                f"{note or 'document changed — manual text review'}"
            )
        else:
            msg = (
                f"GW rules update ({change_type}, date={doc_date or 'unknown'}) in "
                f"{faction!r} — {heading}"
            )

        findings.append(
            Finding(
                key=finding_key,
                check=CHECK_GW_RULES_CHANGES,
                severity="warning",
                catalogue=catalogue,
                target=heading,
                message=msg,
                details={
                    "faction": faction,
                    "section_heading": heading,
                    "change_type": change_type,
                    "source_type": source_type,
                    "before_excerpt": before_excerpt,
                    "after_excerpt": after_excerpt,
                    "source_url": source_url,
                    "document_date": doc_date,
                    **({"note": note} if note else {}),
                },
            )
        )

    for idx, warn in enumerate(raw["source_warnings"]):
        if not isinstance(warn, dict):
            continue
        warnings_count += 1
        faction = str(warn.get("faction", "")).strip() or "unknown"
        catalogue = str(warn.get("catalogue", "")).strip() or faction
        target = str(warn.get("target", "")).strip() or f"{faction}-source"
        source_type = str(warn.get("source_type", "faction-updates")).strip()
        source_url = str(warn.get("source_url", "")).strip()
        err = str(warn.get("error", "")).strip()
        msg = str(warn.get("message", "")).strip() or (
            f"GW rules source failure for {faction!r} ({source_url}): {err}"
        )
        finding_key = str(warn.get("finding_key", "")).strip()
        if not finding_key:
            finding_key = f"{CHECK_GW_RULES_SOURCE}::{faction}::{idx}"

        findings.append(
            Finding(
                key=finding_key,
                check=CHECK_GW_RULES_SOURCE,
                severity="warning",
                catalogue=catalogue,
                target=target,
                message=msg,
                details={
                    "faction": faction,
                    "source_type": source_type,
                    "source_url": source_url,
                    "error": err,
                },
            )
        )

    summary = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    coverage = {
        "mode": "diff-artifact",
        "pdf_text_mode": str(raw.get("pdf_text_mode", "detect-only")),
        "factions_watched": int(summary.get("factions_watched", 0)),
        "factions_succeeded": int(summary.get("factions_succeeded", 0)),
        "factions_failed": int(summary.get("factions_failed", 0)),
        "factions_seeded": int(summary.get("factions_seeded", 0)),
        "documents_tracked": int(summary.get("documents_tracked", 0)),
        "candidates": candidates_count,
        "source_warnings": warnings_count,
    }
    return findings, coverage


# ---------------------------------------------------------------------------
# Master runner
# ---------------------------------------------------------------------------


def run_all_checks(
    corpus: LoadedCorpus,
    *,
    assertions_dir: Path | None,
    detachments_registry: Path | None,
    reconcile_report_path: Path | None = None,
    gw_rules_diff_path: Path | None = None,
    overlay_path: Path | None = DEFAULT_OVERLAY_PATH,
    source_verdicts_path: Path | None = DEFAULT_SOURCE_VERDICTS_PATH,
) -> tuple[list[Finding], dict[str, Any], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Execute all check classes and return (findings, coverage, phantom_census, overlay_obsolete)."""
    findings: list[Finding] = list(corpus.load_findings)
    coverage: dict[str, Any] = {
        "corpus": {
            "total_catalogues_loaded": len(corpus.catalogues),
            "playable_catalogues": len(corpus.playable_catalogues()),
            "library_catalogues": len(corpus.library_catalogues()),
            "load_errors": len(corpus.load_findings),
            "overlay_applied_in_memory": corpus.overlay_applied_in_memory,
        }
    }

    defined_enh_ids = collect_corpus_enhancement_ids(corpus)

    # 1. Points coverage
    f1, c1 = check_points_coverage(corpus)
    findings.extend(f1)
    coverage[CHECK_POINTS_COVERAGE] = c1

    # 2. Enhancement-eligibility scan (Acastus class)
    f2, c2 = check_enhancement_eligibility(corpus)
    findings.extend(f2)
    coverage[CHECK_ENHANCEMENT_ELIGIBILITY] = c2

    # 3. Leader-list consistency
    f3, c3 = check_leader_consistency(corpus)
    findings.extend(f3)
    coverage[CHECK_LEADER_CONSISTENCY] = c3

    # 4. Phantom ID census
    f4, c4, phantom_census = check_phantom_id_census(corpus, defined_enh_ids)
    findings.extend(f4)
    coverage[CHECK_PHANTOM_ID_CENSUS] = c4

    # 5. Cross-catalogue agreement
    f5, c5 = check_cross_catalogue_agreement(corpus)
    findings.extend(f5)
    coverage[CHECK_CROSS_CATALOGUE] = c5

    # 6. Detachment registry
    if detachments_registry is not None:
        f6, c6 = check_detachment_registry(corpus, detachments_registry)
        findings.extend(f6)
        coverage[CHECK_DETACHMENT_REGISTRY] = c6
    else:
        coverage[CHECK_DETACHMENT_REGISTRY] = {"skipped": True}

    # 7. Per-faction errata assertions
    if assertions_dir is not None:
        f7, c7 = run_errata_assertions(corpus, assertions_dir, defined_enh_ids)
        findings.extend(f7)
        coverage["errata-assertions"] = c7
    else:
        coverage["errata-assertions"] = {"skipped": True}

    # 8. Overlay obsolescence
    f8, c8, overlay_obsolete = check_overlay_obsolescence(
        corpus,
        source_verdicts_path=source_verdicts_path,
        overlay_path=overlay_path,
        reconcile_report_path=reconcile_report_path,
    )
    findings.extend(f8)
    coverage[CHECK_OVERLAY_OBSOLESCENCE] = c8

    # 9. GW rules changes + source warnings
    f9, c9 = check_gw_rules_changes(gw_rules_diff_path)
    findings.extend(f9)
    coverage[CHECK_GW_RULES_CHANGES] = c9

    findings.sort(key=lambda f: f.sort_key())
    return findings, coverage, phantom_census, overlay_obsolete
