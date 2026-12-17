"""Diff-friendly JSON, Markdown, and stdout reporting for tools/errata_check."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import (
    CHECK_CROSS_CATALOGUE,
    CHECK_DETACHMENT_REGISTRY,
    CHECK_ENHANCEMENT_ELIGIBILITY,
    CHECK_ERRATA_ASSERTIONS,
    CHECK_GW_RULES_CHANGES,
    CHECK_LEADER_CONSISTENCY,
    CHECK_OVERLAY_OBSOLESCENCE,
    CHECK_PHANTOM_ID_CENSUS,
    CHECK_POINTS_COVERAGE,
)
from .models import DriftReport

JSON_REPORT_FILENAME = "drift-report.json"
MD_REPORT_FILENAME = "drift-report.md"


def report_to_dict(report: DriftReport) -> dict[str, Any]:
    """Convert DriftReport to a deterministic, diff-friendly dict (no timestamps in findings)."""
    return {
        "schemaVersion": 1,
        "catalogue_dir": report.catalogue_dir,
        "overlay_mode": report.overlay_mode,
        "summary": report.summary_counts(),
        "new_findings": [f.to_dict() for f in report.new_findings],
        "known_findings": [f.to_dict(baseline_reason=reason) for f, reason in report.known_findings],
        "resolved_findings": [b.to_dict() for b in report.resolved_findings],
        "overlay_obsolete": list(report.overlay_obsolete),
        "phantom_census": report.phantom_census,
        "coverage": report.coverage,
    }


def render_markdown_report(report: DriftReport) -> str:
    """Render a concise, stable, diff-friendly Markdown drift report."""
    counts = report.summary_counts()
    cov = report.coverage
    lines: list[str] = []

    lines.append("# Errata Drift Report")
    lines.append("")
    lines.append(f"- **Overlay mode:** `{report.overlay_mode}`")
    lines.append(f"- **New findings:** {counts['new_findings']} "
                 f"({counts['new_errors']} error, {counts['new_warnings']} warning, {counts['new_info']} info)")
    lines.append(f"- **Known (baselined) findings:** {counts['known_findings']}")
    lines.append(f"- **Resolved (no longer present):** {counts['resolved_findings']}")
    lines.append(f"- **Possibly obsolete overlay entries (`noop`):** {counts['overlay_obsolete']}")
    lines.append("")

    # Coverage summary table (proves every check actually executed)
    lines.append("## Check Coverage Summary")
    lines.append("")
    lines.append("| Check Class | Coverage |")
    lines.append("| --- | --- |")

    c_pts = cov.get(CHECK_POINTS_COVERAGE, {})
    lines.append(
        f"| `{CHECK_POINTS_COVERAGE}` | "
        f"{c_pts.get('catalogues_checked', 0)} catalogues, "
        f"{c_pts.get('units_checked', 0)} units, "
        f"{c_pts.get('bands_checked', 0)} bands "
        f"({c_pts.get('multi_band_units_checked', 0)} multi-band units) |"
    )

    c_enh = cov.get(CHECK_ENHANCEMENT_ELIGIBILITY, {})
    lines.append(
        f"| `{CHECK_ENHANCEMENT_ELIGIBILITY}` | "
        f"{c_enh.get('catalogues_checked', 0)} playable catalogues, "
        f"{c_enh.get('units_checked', 0)} units, "
        f"{c_enh.get('texts_scanned', 0)} texts, "
        f"{c_enh.get('restricted_units_found', 0)} restricted "
        f"({c_enh.get('restricted_units_compliant', 0)} compliant, "
        f"{c_enh.get('restricted_units_violating', 0)} violating) |"
    )

    c_ldr = cov.get(CHECK_LEADER_CONSISTENCY, {})
    lines.append(
        f"| `{CHECK_LEADER_CONSISTENCY}` | "
        f"{c_ldr.get('catalogues_checked', 0)} playable catalogues, "
        f"{c_ldr.get('leader_units_checked', 0)} leader/support units checked "
        f"({c_ldr.get('total_units_scanned', 0)} scanned) |"
    )

    c_ph = cov.get(CHECK_PHANTOM_ID_CENSUS, {})
    lines.append(
        f"| `{CHECK_PHANTOM_ID_CENSUS}` | "
        f"{c_ph.get('catalogues_checked', 0)} playable catalogues, "
        f"{c_ph.get('defined_enhancements_in_corpus', 0)} defined enhancements, "
        f"{c_ph.get('total_refs_checked', 0)} refs checked, "
        f"{c_ph.get('total_phantom_ids_by_catalogue', 0)} phantom IDs "
        f"({c_ph.get('total_phantom_refs', 0)} refs) |"
    )

    c_cc = cov.get(CHECK_CROSS_CATALOGUE, {})
    lines.append(
        f"| `{CHECK_CROSS_CATALOGUE}` | "
        f"{c_cc.get('total_pairs_checked', 0)} pairs checked "
        f"({c_cc.get('ally_pairs_checked', 0)} ally, "
        f"{c_cc.get('library_pairs_checked', 0)} library, "
        f"{c_cc.get('same_faction_pairs_checked', 0)} same-faction; "
        f"{c_cc.get('distinct_faction_homonyms_skipped', 0)} distinct-faction homonyms) |"
    )

    c_det = cov.get(CHECK_DETACHMENT_REGISTRY, {})
    if c_det.get("skipped"):
        lines.append(f"| `{CHECK_DETACHMENT_REGISTRY}` | skipped |")
    else:
        lines.append(
            f"| `{CHECK_DETACHMENT_REGISTRY}` | "
            f"{c_det.get('factions_checked', 0)} factions, "
            f"{c_det.get('detachments_present', 0)}/{c_det.get('detachments_expected', 0)} present "
            f"({c_det.get('detachments_missing', 0)} missing) |"
        )

    c_as = cov.get(CHECK_ERRATA_ASSERTIONS, {})
    if c_as.get("skipped"):
        lines.append(f"| `{CHECK_ERRATA_ASSERTIONS}` | skipped |")
    else:
        lines.append(
            f"| `{CHECK_ERRATA_ASSERTIONS}` | "
            f"{c_as.get('factions_checked', 0)} factions, "
            f"{c_as.get('assertions_passed', 0)}/{c_as.get('assertions_checked', 0)} passed "
            f"({c_as.get('assertions_failed', 0)} failed) |"
        )

    c_ov = cov.get(CHECK_OVERLAY_OBSOLESCENCE, {})
    ov_extra: list[str] = []
    if c_ov.get("overlay_unrecorded"):
        ov_extra.append(f"{c_ov['overlay_unrecorded']} unrecorded")
    if c_ov.get("stale_verdicts_ignored"):
        ov_extra.append(f"{c_ov['stale_verdicts_ignored']} stale ignored")
    if c_ov.get("verdicts_wahapedia_last_update"):
        ov_extra.append(f"stamp=`{c_ov['verdicts_wahapedia_last_update']}`")
    ov_extra_str = (", " + ", ".join(ov_extra)) if ov_extra else ""
    lines.append(
        f"| `{CHECK_OVERLAY_OBSOLESCENCE}` | "
        f"mode=`{c_ov.get('mode', 'unknown')}`, "
        f"{c_ov.get('overlay_applied', 0)} applied, "
        f"{c_ov.get('overlay_noops', 0)} noop, "
        f"{c_ov.get('overlay_errors', 0)} errors{ov_extra_str} |"
    )

    c_gw = cov.get(CHECK_GW_RULES_CHANGES, {})
    if c_gw.get("mode") == "skipped-no-diff-artifact":
        lines.append(f"| `{CHECK_GW_RULES_CHANGES}` | skipped (no diff artifact) |")
    else:
        lines.append(
            f"| `{CHECK_GW_RULES_CHANGES}` | "
            f"mode=`{c_gw.get('mode', 'unknown')}`, "
            f"{c_gw.get('factions_watched', 0)} factions, "
            f"{c_gw.get('documents_tracked', 0)} documents (pdf=`{c_gw.get('pdf_text_mode', 'detect-only')}`), "
            f"{c_gw.get('candidates', 0)} candidates, "
            f"{c_gw.get('source_warnings', 0)} source warnings |"
        )
    lines.append("")

    # New findings (highlighted first!)
    lines.append(f"## New Findings ({len(report.new_findings)})")
    lines.append("")
    if not report.new_findings:
        lines.append("None — all checks match baseline.")
        lines.append("")
    else:
        lines.append("| Check | Severity | Catalogue | Target | Message |")
        lines.append("| --- | --- | --- | --- | --- |")
        for f in report.new_findings:
            msg = f.message.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| `{f.check}` | `{f.severity}` | {f.catalogue} | {f.target} | {msg} |"
            )
        lines.append("")

    # Resolved findings
    lines.append(f"## Resolved Findings ({len(report.resolved_findings)})")
    lines.append("")
    if not report.resolved_findings:
        lines.append("None.")
        lines.append("")
    else:
        lines.append("| Check | Catalogue | Target | Baseline Reason |")
        lines.append("| --- | --- | --- | --- |")
        for b in report.resolved_findings:
            reason = b.reason.replace("|", "\\|")
            lines.append(f"| `{b.check}` | {b.catalogue} | {b.target} | {reason} |")
        lines.append("")

    # Possibly obsolete overlay entries
    lines.append(
        f"## Possibly Obsolete Overlay Entries — Underlying Data May Have Caught Up ({len(report.overlay_obsolete)})"
    )
    lines.append("")
    if not report.overlay_obsolete:
        lines.append("None.")
        lines.append("")
    else:
        lines.append("| Catalogue | Entry | Kind | Field | Source | Date | Note |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for ov in report.overlay_obsolete:
            note = str(ov.get("note", "")).replace("|", "\\|")
            src = str(ov.get("source", "")).replace("|", "\\|")
            lines.append(
                f"| {ov['catalogue']} | {ov['entry']} | `{ov['kind']}` | `{ov['field']}` | "
                f"{src} | {ov['date']} | {note} |"
            )
        lines.append("")

    # Known findings summary (grouped by check so the report stays clean)
    lines.append(f"## Known (Baselined) Findings ({len(report.known_findings)})")
    lines.append("")
    if not report.known_findings:
        lines.append("None.")
        lines.append("")
    else:
        by_check: dict[str, list[tuple[Any, str]]] = {}
        for f, reason in report.known_findings:
            by_check.setdefault(f.check, []).append((f, reason))
        for ck in sorted(by_check):
            items = by_check[ck]
            lines.append(f"### `{ck}` ({len(items)})")
            lines.append("")
            if ck == CHECK_PHANTOM_ID_CENSUS:
                by_cat: dict[str, int] = {}
                for f, _ in items:
                    by_cat[f.catalogue] = by_cat.get(f.catalogue, 0) + 1
                lines.append("| Catalogue | Baselined Phantom IDs |")
                lines.append("| --- | ---: |")
                for cat_fn, cnt in sorted(by_cat.items()):
                    lines.append(f"| {cat_fn} | {cnt} |")
            else:
                lines.append("| Catalogue | Target | Reason |")
                lines.append("| --- | --- | --- |")
                for f, reason in items:
                    r = reason.replace("|", "\\|")
                    lines.append(f"| {f.catalogue} | {f.target} | {r} |")
            lines.append("")

    # Per-faction points coverage table (so silence explicitly means verified)
    per_fac_pts = c_pts.get("per_faction", {})
    if per_fac_pts:
        lines.append("## Per-Catalogue Points Coverage")
        lines.append("")
        lines.append("| Catalogue | Units Checked | Bands Checked |")
        lines.append("| --- | ---: | ---: |")
        for cat_fn, stats in sorted(per_fac_pts.items()):
            lines.append(
                f"| {cat_fn} | {stats['units_checked']} | {stats['bands_checked']} |"
            )
        lines.append("")

    # Per-faction phantom census table
    if report.phantom_census:
        lines.append("## Phantom ID Census (Playable Catalogues)")
        lines.append("")
        lines.append("| Catalogue | Total Refs | Phantom IDs | Phantom Refs |")
        lines.append("| --- | ---: | ---: | ---: |")
        for cat_fn, stats in sorted(report.phantom_census.items()):
            lines.append(
                f"| {cat_fn} | {stats['total_refs']} | {stats['phantom_id_count']} | {stats['phantom_ref_count']} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_reports(report: DriftReport, report_dir: Path) -> tuple[Path, Path]:
    """Write drift-report.json and drift-report.md into `report_dir`."""
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / JSON_REPORT_FILENAME
    md_path = report_dir / MD_REPORT_FILENAME

    json_path.write_text(
        json.dumps(report_to_dict(report), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def format_stdout_summary(report: DriftReport) -> str:
    """Format concise human-readable stdout summary."""
    counts = report.summary_counts()
    cov = report.coverage
    c_pts = cov.get(CHECK_POINTS_COVERAGE, {})
    c_enh = cov.get(CHECK_ENHANCEMENT_ELIGIBILITY, {})
    c_ldr = cov.get(CHECK_LEADER_CONSISTENCY, {})
    c_ph = cov.get(CHECK_PHANTOM_ID_CENSUS, {})
    c_cc = cov.get(CHECK_CROSS_CATALOGUE, {})
    c_det = cov.get(CHECK_DETACHMENT_REGISTRY, {})
    c_as = cov.get(CHECK_ERRATA_ASSERTIONS, {})
    c_ov = cov.get(CHECK_OVERLAY_OBSOLESCENCE, {})
    c_gw = cov.get(CHECK_GW_RULES_CHANGES, {})

    lines = [
        f"Errata Check Summary (overlay_mode={report.overlay_mode}):",
        f"  Catalogues loaded        : {cov.get('corpus', {}).get('total_catalogues_loaded', 0)} "
        f"({cov.get('corpus', {}).get('playable_catalogues', 0)} playable, "
        f"{cov.get('corpus', {}).get('library_catalogues', 0)} library)",
        f"  Points coverage          : {c_pts.get('units_checked', 0)} units / {c_pts.get('bands_checked', 0)} bands",
        f"  Enhancement scan         : {c_enh.get('units_checked', 0)} units / "
        f"{c_enh.get('restricted_units_found', 0)} restricted ({c_enh.get('restricted_units_violating', 0)} violating)",
        f"  Leader consistency       : {c_ldr.get('leader_units_checked', 0)} leader/support units checked",
        f"  Phantom ID census        : {c_ph.get('total_phantom_ids_by_catalogue', 0)} phantom IDs "
        f"({c_ph.get('total_phantom_refs', 0)}/{c_ph.get('total_refs_checked', 0)} refs)",
        f"  Cross-catalogue pairs    : {c_cc.get('total_pairs_checked', 0)} pairs checked "
        f"({c_cc.get('ally_pairs_checked', 0)} ally, {c_cc.get('library_pairs_checked', 0)} library)",
        f"  Detachment registry      : {c_det.get('detachments_present', 0)}/{c_det.get('detachments_expected', 0)} present "
        f"({c_det.get('detachments_missing', 0)} missing)",
        f"  Errata assertions        : {c_as.get('assertions_passed', 0)}/{c_as.get('assertions_checked', 0)} passed "
        f"({c_as.get('assertions_failed', 0)} failed)",
        f"  Overlay obsolescence     : {c_ov.get('overlay_noops', 0)} noop / {c_ov.get('overlay_applied', 0)} applied "
        f"(mode={c_ov.get('mode', 'unknown')})",
        f"  GW rules changes         : {c_gw.get('candidates', 0)} candidates / "
        f"{c_gw.get('source_warnings', 0)} source warnings (mode={c_gw.get('mode', 'skipped')})",
        f"  Findings                 : {counts['new_findings']} new, "
        f"{counts['known_findings']} known, {counts['resolved_findings']} resolved",
    ]
    if report.new_findings:
        lines.append("  New findings:")
        for f in report.new_findings:
            lines.append(f"    - [{f.check}] {f.catalogue} :: {f.target} — {f.message}")
    return "\n".join(lines)
