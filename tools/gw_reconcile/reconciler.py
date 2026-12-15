"""Core reconciliation engine: GW points pass + overlay pass."""

from __future__ import annotations

import concurrent.futures
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import (
    CATALOGUE_SLUG_MAP,
    DEFAULT_MAX_WORKERS,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    GW_BASE_URL,
    NON_CATALOGUE_JSON_FILES,
    USER_AGENT,
    CatalogueMapping,
)
from .fetcher import GWFetchError, fetch_faction_page
from .matcher import (
    collect_catalogue_enhancements,
    collect_catalogue_units,
    match_enhancement,
    match_unit,
    normalize_detachment_name,
    normalize_enhancement_name,
    normalize_name,
    pts_cost,
    size_children,
    tier_modifiers,
)
from .overlay import (
    OverlayOutcome,
    apply_overlay_entry,
    load_gs_categories,
    load_overlay,
    validate_overlay_targets,
)
from .parser import GWEnhancementEntry, GWPageData, GWParseError, GWUnitEntry, parse_gw_page


@dataclass(frozen=True)
class ValueChange:
    catalogue: str
    entry: str
    field: str
    old_value: int | float
    new_value: int | float
    kind: str = "gw"  # "gw"


@dataclass
class FactionReport:
    catalogue: str
    slug: str
    extra_slugs: list[str] = field(default_factory=list)
    changes: list[ValueChange] = field(default_factory=list)
    overlay_applied: list[OverlayOutcome] = field(default_factory=list)
    overlay_noops: list[OverlayOutcome] = field(default_factory=list)
    overlay_errors: list[OverlayOutcome] = field(default_factory=list)
    gw_unmatched: list[str] = field(default_factory=list)
    catalogue_unmatched: list[str] = field(default_factory=list)
    ambiguous_matches: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class ReconcileReport:
    generated_at_utc: str
    catalogue_dir: str
    dry_run: bool
    factions_attempted: int = 0
    factions_succeeded: int = 0
    total_failure: bool = False
    factions: list[FactionReport] = field(default_factory=list)
    fetch_parse_failures: dict[str, str] = field(default_factory=dict)
    catalogue_read_errors: dict[str, str] = field(default_factory=dict)
    uncovered_catalogues: list[str] = field(default_factory=list)
    files_written: list[str] = field(default_factory=list)
    manifest_updated: bool = False

    def counts(self) -> dict[str, int]:
        return {
            "factions_attempted": self.factions_attempted,
            "factions_succeeded": self.factions_succeeded,
            "catalogues_processed": len(self.factions),
            "gw_changes": sum(len(f.changes) for f in self.factions),
            "overlay_applied": sum(len(f.overlay_applied) for f in self.factions),
            "overlay_noops": sum(len(f.overlay_noops) for f in self.factions),
            "overlay_errors": sum(len(f.overlay_errors) for f in self.factions),
            "gw_unmatched": sum(len(f.gw_unmatched) for f in self.factions),
            "catalogue_unmatched": sum(len(f.catalogue_unmatched) for f in self.factions),
            "ambiguous_matches": sum(len(f.ambiguous_matches) for f in self.factions),
            "fetch_parse_failures": len(self.fetch_parse_failures),
            "catalogue_read_errors": len(self.catalogue_read_errors),
            "uncovered_catalogues": len(self.uncovered_catalogues),
            "files_written": len(self.files_written),
        }


def _discover_catalogue_files(
    catalogue_dir: Path,
    exclude_paths: set[Path] | None = None,
) -> list[str]:
    excluded = exclude_paths or set()
    files: list[str] = []
    for p in sorted(catalogue_dir.glob("*.json")):
        if p.name.startswith(".") or p.name in NON_CATALOGUE_JSON_FILES:
            continue
        if p.resolve() in excluded:
            continue
        if p.is_file():
            files.append(p.name)
    return files


def _reconcile_unit_prices(
    cat_filename: str,
    cat_unit: dict[str, Any],
    gw_unit: GWUnitEntry,
    faction_report: FactionReport,
) -> bool:
    """Reconcile base pts, size-option sub-costs, and copy-count tier increments for one unit."""
    changed = False
    unit_name = str(cat_unit.get("name", gw_unit.name))
    gw_sizes = gw_unit.all_sizes()
    if not gw_sizes:
        return False

    smallest = gw_sizes[0]
    new_base = gw_unit.price(1, smallest)
    if new_base is None:
        faction_report.warnings.append(
            f"Unit {unit_name!r}: missing or ambiguous GW base price for {smallest} models; skipping"
        )
        return False

    base_cost = pts_cost(cat_unit)
    if base_cost is not None and base_cost.get("value") != new_base:
        old_base = base_cost.get("value")
        faction_report.changes.append(
            ValueChange(
                catalogue=cat_filename,
                entry=unit_name,
                field="pts",
                old_value=old_base,
                new_value=new_base,
            )
        )
        base_cost["value"] = new_base
        changed = True

    # Size-option sub-costs (delta relative to base cost at copy 1)
    for size, child in sorted(size_children(cat_unit).items()):
        if size not in gw_sizes:
            faction_report.warnings.append(
                f"Unit {unit_name!r}: catalogue size option '{size} models' not in GW table"
            )
            continue
        gw_size_pts = gw_unit.price(1, size)
        if gw_size_pts is None:
            faction_report.warnings.append(
                f"Unit {unit_name!r}: GW price for '{size} models' is ambiguous/missing; skipping"
            )
            continue
        want_delta = gw_size_pts - new_base
        child_cost = pts_cost(child)
        if child_cost is not None and child_cost.get("value") != want_delta:
            old_delta = child_cost.get("value")
            faction_report.changes.append(
                ValueChange(
                    catalogue=cat_filename,
                    entry=unit_name,
                    field=f"pts ({size} models)",
                    old_value=old_delta,
                    new_value=want_delta,
                )
            )
            child_cost["value"] = want_delta
            changed = True

    # Tiered copy-count increment modifiers
    for threshold, mod in tier_modifiers(cat_unit):
        if threshold is None:
            faction_report.warnings.append(
                f"Unit {unit_name!r}: tiered pts modifier without copy threshold; skipping"
            )
            continue
        p_hi = gw_unit.price(threshold + 1, smallest)
        p_lo = gw_unit.price(threshold, smallest)
        if p_hi is None or p_lo is None:
            continue
        want_inc = p_hi - p_lo
        if mod.get("value") != want_inc:
            old_inc = mod.get("value")
            faction_report.changes.append(
                ValueChange(
                    catalogue=cat_filename,
                    entry=unit_name,
                    field=f"pts (copy {threshold + 1}+ increment)",
                    old_value=old_inc,
                    new_value=want_inc,
                )
            )
            mod["value"] = want_inc
            changed = True

    return changed


def _reconcile_catalogue_gw(
    cat_filename: str,
    catalogue_data: dict[str, Any],
    mapping: CatalogueMapping,
    parsed_pages: dict[str, GWPageData],
    fetch_failures: dict[str, str],
    faction_report: FactionReport,
) -> bool:
    """Apply GW unit and enhancement prices to one catalogue in memory. Returns True if modified."""
    dirty = False
    cat_obj = catalogue_data["catalogue"]

    if mapping.slug in fetch_failures:
        faction_report.errors.append(
            f"GW fetch/parse failed for slug {mapping.slug!r}: {fetch_failures[mapping.slug]}"
        )
        return False

    primary_page = parsed_pages.get(mapping.slug)
    if primary_page is None:
        faction_report.errors.append(f"No parsed GW page available for slug {mapping.slug!r}")
        return False

    # Collect GW units for this catalogue (primary + optional extra_unit_slugs)
    gw_units_raw: list[GWUnitEntry] = list(primary_page.units_for_sections(mapping.unit_sections))
    for w in primary_page.warnings:
        faction_report.warnings.append(w)

    for extra_slug in mapping.extra_unit_slugs:
        if extra_slug in fetch_failures:
            faction_report.warnings.append(
                f"Extra unit slug {extra_slug!r} failed: {fetch_failures[extra_slug]}"
            )
            continue
        extra_page = parsed_pages.get(extra_slug)
        if extra_page is not None:
            gw_units_raw.extend(extra_page.units_for_sections(None))

    # Deduplicate GW units by normalized name; flag conflicting duplicates as ambiguous
    gw_units_by_norm: dict[str, list[GWUnitEntry]] = {}
    for u in gw_units_raw:
        gw_units_by_norm.setdefault(normalize_name(u.name), []).append(u)

    cat_units = collect_catalogue_units(cat_obj)
    matched_unit_ids: set[int] = set()

    for _norm_name, gw_group in gw_units_by_norm.items():
        if len(gw_group) > 1:
            distinct_tiers = {
                tuple(
                    (tk, tuple(sorted(tv.items())))
                    for tk, tv in sorted(g.tiers.items())
                )
                for g in gw_group
            }
            if len(distinct_tiers) > 1:
                faction_report.ambiguous_matches.append(
                    f"Unit: {gw_group[0].name} (conflicting duplicate entries on GW page)"
                )
                continue
        gw_unit = gw_group[0]
        matched_cat_unit, status = match_unit(
            gw_unit.name,
            cat_units,
            strip_prefix=mapping.strip_gw_unit_prefix,
        )
        if status == "unmatched":
            faction_report.gw_unmatched.append(f"Unit: {gw_unit.name}")
            continue
        if status == "ambiguous" or matched_cat_unit is None:
            faction_report.ambiguous_matches.append(
                f"Unit: {gw_unit.name} (multiple catalogue entries match)"
            )
            continue

        matched_unit_ids.add(id(matched_cat_unit))
        if _reconcile_unit_prices(cat_filename, matched_cat_unit, gw_unit, faction_report):
            dirty = True

    for cu in cat_units:
        if id(cu) not in matched_unit_ids:
            faction_report.catalogue_unmatched.append(f"Unit: {cu.get('name', '<unnamed>')}")

    # Reconcile enhancements only for catalogues that host an Enhancements group
    cat_enhancements = collect_catalogue_enhancements(cat_obj)
    if cat_enhancements:
        gw_enhs_raw: list[GWEnhancementEntry] = list(primary_page.enhancements)
        for extra_slug in mapping.extra_enhancement_slugs:
            if extra_slug in fetch_failures:
                faction_report.warnings.append(
                    f"Extra enhancement slug {extra_slug!r} failed: {fetch_failures[extra_slug]}"
                )
                continue
            extra_page = parsed_pages.get(extra_slug)
            if extra_page is not None:
                gw_enhs_raw.extend(extra_page.enhancements)

        # Deduplicate GW enhancements by (normalized detachment, normalized enhancement name)
        gw_enh_groups: dict[tuple[str, str], list[GWEnhancementEntry]] = {}
        for ge in gw_enhs_raw:
            key = (normalize_detachment_name(ge.detachment), normalize_enhancement_name(ge.name))
            gw_enh_groups.setdefault(key, []).append(ge)

        matched_enh_ids: set[int] = set()
        for _key, group in gw_enh_groups.items():
            distinct_pts = {g.pts for g in group}
            if len(distinct_pts) > 1:
                faction_report.ambiguous_matches.append(
                    f"Enhancement: {group[0].detachment} / {group[0].name} "
                    "(conflicting duplicate prices on GW pages)"
                )
                continue
            gw_enh = group[0]
            matched_cat_enh, status = match_enhancement(
                gw_enh.detachment, gw_enh.name, cat_enhancements
            )
            if status == "unmatched":
                faction_report.gw_unmatched.append(
                    f"Enhancement: {gw_enh.detachment} / {gw_enh.name}"
                )
                continue
            if status == "ambiguous" or matched_cat_enh is None:
                faction_report.ambiguous_matches.append(
                    f"Enhancement: {gw_enh.detachment} / {gw_enh.name} "
                    "(multiple catalogue entries match)"
                )
                continue

            matched_enh_ids.add(id(matched_cat_enh))
            cost = pts_cost(matched_cat_enh)
            if cost is not None and cost.get("value") != gw_enh.pts:
                old_pts = cost.get("value")
                faction_report.changes.append(
                    ValueChange(
                        catalogue=cat_filename,
                        entry=f"{gw_enh.detachment} / {matched_cat_enh.get('name', gw_enh.name)}",
                        field="pts",
                        old_value=old_pts,
                        new_value=gw_enh.pts,
                    )
                )
                cost["value"] = gw_enh.pts
                dirty = True

        for det_group_name, ce in cat_enhancements:
            if id(ce) not in matched_enh_ids:
                label = f"{det_group_name} / {ce.get('name', '<unnamed>')}" if det_group_name else str(ce.get("name", "<unnamed>"))
                faction_report.catalogue_unmatched.append(f"Enhancement: {label}")

    return dirty


def _maybe_refresh_manifest(catalogue_dir: Path) -> bool:
    """Refresh index.json when operating on a full repo directory with manifest + gameSystem."""
    if not (catalogue_dir / "index.json").exists():
        return False
    if not (catalogue_dir / "Warhammer 40,000.json").exists():
        return False
    from tools.wahapedia_sync.manifest import write_manifest

    write_manifest(catalogue_dir)
    return True


def run_reconcile(
    *,
    catalogue_dir: Path,
    dry_run: bool = False,
    overlay_path: Path = DEFAULT_OVERLAY_PATH,
    slug_map: dict[str, CatalogueMapping | None] | None = None,
    base_url: str = GW_BASE_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    user_agent: str = USER_AGENT,
    max_workers: int = DEFAULT_MAX_WORKERS,
    fetch_fn: Callable[[str], str] | None = None,
) -> ReconcileReport:
    """Run GW points reconciliation + overlay pass against `catalogue_dir`.

    Raises OverlayConfigError (fail fast) if overlay JSON is malformed or points at a
    missing catalogue or entry. All GW network/parse failures degrade gracefully.
    """
    catalogue_dir = catalogue_dir.resolve()
    active_slug_map = CATALOGUE_SLUG_MAP if slug_map is None else slug_map

    report = ReconcileReport(
        generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        catalogue_dir=str(catalogue_dir),
        dry_run=dry_run,
    )

    # 1. Load & validate overlay up front so config bugs always fail fast (non-zero exit).
    overlay_entries = load_overlay(overlay_path)
    loaded_catalogues: dict[str, dict[str, Any]] = {}
    validate_overlay_targets(overlay_entries, catalogue_dir, loaded_catalogues)

    # 2. Discover catalogues in catalogue_dir and partition into covered vs uncovered.
    discovered = _discover_catalogue_files(catalogue_dir, exclude_paths={overlay_path.resolve()})
    covered: list[tuple[str, CatalogueMapping]] = []
    for fn in discovered:
        mapping = active_slug_map.get(fn)
        if mapping is None:
            report.uncovered_catalogues.append(fn)
        else:
            covered.append((fn, mapping))

    # 3. Load covered catalogues (degrade gracefully if an unrelated catalogue is invalid JSON).
    valid_covered: list[tuple[str, CatalogueMapping]] = []
    for fn, mapping in covered:
        if fn not in loaded_catalogues:
            p = catalogue_dir / fn
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                report.catalogue_read_errors[fn] = f"Invalid JSON: {exc}"
                continue
            if not isinstance(data, dict) or not isinstance(data.get("catalogue"), dict):
                report.catalogue_read_errors[fn] = "Missing top-level 'catalogue' object"
                continue
            loaded_catalogues[fn] = data
        valid_covered.append((fn, mapping))

    # 4. Fetch & parse every unique GW slug needed by the valid covered catalogues.
    needed_slugs: list[str] = sorted(
        {slug for _, mapping in valid_covered for slug in mapping.all_slugs()}
    )
    report.factions_attempted = len(needed_slugs)

    def _default_fetch(slug: str) -> str:
        return fetch_faction_page(
            slug,
            base_url=base_url,
            timeout=timeout,
            retries=retries,
            user_agent=user_agent,
        )

    fetcher = fetch_fn or _default_fetch
    parsed_pages: dict[str, GWPageData] = {}

    def _fetch_and_parse(slug: str) -> tuple[str, GWPageData | None, str | None]:
        try:
            html = fetcher(slug)
            page = parse_gw_page(html, slug)
            return slug, page, None
        except (GWFetchError, GWParseError) as exc:
            return slug, None, str(exc)
        except Exception as exc:  # pragma: no cover - defensive guard
            return slug, None, f"Unexpected error: {exc}"

    if needed_slugs:
        workers = max(1, min(max_workers, len(needed_slugs)))
        if workers == 1:
            results = [_fetch_and_parse(s) for s in needed_slugs]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                results = list(ex.map(_fetch_and_parse, needed_slugs))
        for slug, page, err in results:
            if err is not None or page is None:
                report.fetch_parse_failures[slug] = err or "Unknown fetch/parse error"
            else:
                parsed_pages[slug] = page

    report.factions_succeeded = len(parsed_pages)
    report.total_failure = report.factions_attempted > 0 and report.factions_succeeded == 0

    # 5. Reconcile GW points per covered catalogue independently.
    dirty_files: set[str] = set()
    faction_reports_by_cat: dict[str, FactionReport] = {}

    for fn, mapping in valid_covered:
        frep = FactionReport(
            catalogue=fn,
            slug=mapping.slug,
            extra_slugs=list(mapping.extra_unit_slugs + mapping.extra_enhancement_slugs),
        )
        faction_reports_by_cat[fn] = frep
        report.factions.append(frep)

        if _reconcile_catalogue_gw(
            fn,
            loaded_catalogues[fn],
            mapping,
            parsed_pages,
            report.fetch_parse_failures,
            frep,
        ):
            dirty_files.add(fn)

    # 6. Apply overlay entries AFTER the GW pass.
    gs_categories = load_gs_categories(catalogue_dir) if overlay_entries else {}
    for ov in overlay_entries:
        frep = faction_reports_by_cat.get(ov.catalogue)
        if frep is None:
            # Overlay target might live in an uncovered catalogue (still valid!).
            frep = FactionReport(catalogue=ov.catalogue, slug="(overlay-only)")
            faction_reports_by_cat[ov.catalogue] = frep
            report.factions.append(frep)

        outcome, changed = apply_overlay_entry(
            ov, loaded_catalogues[ov.catalogue], gs_categories=gs_categories
        )
        if outcome.status == "applied":
            frep.overlay_applied.append(outcome)
        elif outcome.status == "noop":
            frep.overlay_noops.append(outcome)
        else:
            frep.overlay_errors.append(outcome)

        if changed:
            dirty_files.add(ov.catalogue)

    # 7. Write modified catalogues (only when values actually changed and not dry-run).
    if not dry_run and dirty_files:
        for fn in sorted(dirty_files):
            payload = loaded_catalogues[fn]
            cat_obj = payload["catalogue"]
            cat_obj["revision"] = int(cat_obj.get("revision", 1)) + 1
            out_path = catalogue_dir / fn
            out_path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            report.files_written.append(fn)

        if report.files_written:
            report.manifest_updated = _maybe_refresh_manifest(catalogue_dir)

    return report
