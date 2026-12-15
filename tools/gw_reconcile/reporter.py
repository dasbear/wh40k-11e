"""Markdown, JSON, and stdout reporting for GW reconciliation runs."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import TOTAL_FAILURE_BANNER
from .reconciler import ReconcileReport

JSON_REPORT_FILENAME = "gw-reconcile-report.json"
MD_REPORT_FILENAME = "gw-reconcile-report.md"


def report_to_dict(report: ReconcileReport) -> dict[str, Any]:
    """Convert ReconcileReport into a JSON-serializable dict."""
    payload: dict[str, Any] = {
        "banner": TOTAL_FAILURE_BANNER if report.total_failure else None,
        "generated_at_utc": report.generated_at_utc,
        "catalogue_dir": report.catalogue_dir,
        "dry_run": report.dry_run,
        "total_failure": report.total_failure,
        "summary": report.counts(),
        "files_written": list(report.files_written),
        "manifest_updated": report.manifest_updated,
        "fetch_parse_failures": dict(report.fetch_parse_failures),
        "catalogue_read_errors": dict(report.catalogue_read_errors),
        "uncovered_catalogues": list(report.uncovered_catalogues),
        "factions": [asdict(f) for f in report.factions],
    }
    return payload


def render_markdown_report(report: ReconcileReport) -> str:
    """Render a human-readable Markdown report."""
    counts = report.counts()
    lines: list[str] = []

    if report.total_failure:
        lines.append(f"# {TOTAL_FAILURE_BANNER}")
        lines.append("")
        lines.append(
            "> **CRITICAL:** Zero GW faction pages were fetched/parsed successfully "
            f"({report.factions_attempted} attempted). No GW points were reconciled."
        )
        lines.append("")

    lines.append("# GW Reconciliation Report")
    lines.append("")
    lines.append(f"- **Generated (UTC):** `{report.generated_at_utc}`")
    lines.append(f"- **Mode:** `{'dry-run' if report.dry_run else 'apply'}`")
    lines.append(f"- **Catalogue directory:** `{report.catalogue_dir}`")
    lines.append(
        f"- **GW pages fetched:** {counts['factions_succeeded']} / {counts['factions_attempted']}"
    )
    lines.append(f"- **GW value changes:** {counts['gw_changes']}")
    lines.append(
        f"- **Overlay:** {counts['overlay_applied']} applied, "
        f"{counts['overlay_noops']} no-ops (retirement candidates), "
        f"{counts['overlay_errors']} errors"
    )
    lines.append(
        f"- **Unmatched / Ambiguous:** {counts['gw_unmatched']} GW-only, "
        f"{counts['catalogue_unmatched']} catalogue-only, "
        f"{counts['ambiguous_matches']} ambiguous"
    )
    lines.append(
        f"- **Failures / Uncovered:** {counts['fetch_parse_failures']} fetch/parse failures, "
        f"{counts['catalogue_read_errors']} catalogue read errors, "
        f"{counts['uncovered_catalogues']} uncovered catalogues"
    )
    lines.append(f"- **Files written:** {counts['files_written']}")
    lines.append("")

    if report.fetch_parse_failures:
        lines.append("## Fetch / Parse Failures")
        lines.append("")
        for slug, err in sorted(report.fetch_parse_failures.items()):
            lines.append(f"- `{slug}`: {err}")
        lines.append("")

    if report.catalogue_read_errors:
        lines.append("## Catalogue Read Errors")
        lines.append("")
        for fn, err in sorted(report.catalogue_read_errors.items()):
            lines.append(f"- `{fn}`: {err}")
        lines.append("")

    if report.uncovered_catalogues:
        lines.append("## Uncovered Catalogues (No GW Page)")
        lines.append("")
        for fn in report.uncovered_catalogues:
            lines.append(f"- `{fn}`")
        lines.append("")

    lines.append("## Per-Faction Summary")
    lines.append("")
    lines.append(
        "| Catalogue | GW Slug | GW Changes | Overlay Applied | Overlay No-ops | "
        "Overlay Errors | GW Unmatched | Cat Unmatched | Ambiguous |"
    )
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for f in report.factions:
        lines.append(
            f"| {f.catalogue} | `{f.slug}` | {len(f.changes)} | {len(f.overlay_applied)} | "
            f"{len(f.overlay_noops)} | {len(f.overlay_errors)} | {len(f.gw_unmatched)} | "
            f"{len(f.catalogue_unmatched)} | {len(f.ambiguous_matches)} |"
        )
    lines.append("")

    # Detailed sections per faction whenever there is anything noteworthy
    for f in report.factions:
        has_details = any(
            (
                f.changes,
                f.overlay_applied,
                f.overlay_noops,
                f.overlay_errors,
                f.gw_unmatched,
                f.catalogue_unmatched,
                f.ambiguous_matches,
                f.errors,
            )
        )
        if not has_details:
            continue

        lines.append(f"### {f.catalogue} (`{f.slug}`)")
        lines.append("")

        if f.errors:
            lines.append("**Errors:**")
            for err in f.errors:
                lines.append(f"- {err}")
            lines.append("")

        if f.changes:
            lines.append("**GW Value Changes:**")
            lines.append("")
            lines.append("| Entry | Field | Old | New |")
            lines.append("| --- | --- | ---: | ---: |")
            for c in f.changes:
                lines.append(f"| {c.entry} | `{c.field}` | {c.old_value} | {c.new_value} |")
            lines.append("")

        if f.overlay_applied:
            lines.append("**Overlay Applied:**")
            for ov in f.overlay_applied:
                lines.append(
                    f"- [{ov.kind}] `{ov.entry}` / `{ov.field}`: {ov.detail} "
                    f"*(source: {ov.source}, {ov.date})*"
                )
            lines.append("")

        if f.overlay_noops:
            lines.append("**Overlay No-ops (Retirement Candidates):**")
            for ov in f.overlay_noops:
                if ov.kind == "field-set" and ov.new_value is not None:
                    lines.append(
                        f"- [{ov.kind}] `{ov.entry}` / `{ov.field}` == `{ov.new_value}` — {ov.detail} "
                        f"*(source: {ov.source}, {ov.date})*"
                    )
                else:
                    lines.append(
                        f"- [{ov.kind}] `{ov.entry}` / `{ov.field}` — {ov.detail} "
                        f"*(source: {ov.source}, {ov.date})*"
                    )
            lines.append("")

        if f.overlay_errors:
            lines.append("**Overlay Errors:**")
            for ov in f.overlay_errors:
                lines.append(f"- [{ov.kind}] `{ov.entry}` / `{ov.field}`: {ov.detail}")
            lines.append("")

        if f.ambiguous_matches:
            lines.append("**Ambiguous Matches (Skipped):**")
            for item in f.ambiguous_matches:
                lines.append(f"- {item}")
            lines.append("")

        if f.gw_unmatched:
            lines.append(f"**GW Entries With No Catalogue Match ({len(f.gw_unmatched)}):**")
            for item in f.gw_unmatched:
                lines.append(f"- {item}")
            lines.append("")

        if f.catalogue_unmatched:
            lines.append(
                f"**Catalogue Entries With No GW Match ({len(f.catalogue_unmatched)}):**"
            )
            for item in f.catalogue_unmatched:
                lines.append(f"- {item}")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_reports(report: ReconcileReport, report_dir: Path) -> tuple[Path, Path]:
    """Write JSON and Markdown reports into `report_dir`."""
    report_dir.mkdir(parents=True, exist_ok=True)
    json_path = report_dir / JSON_REPORT_FILENAME
    md_path = report_dir / MD_REPORT_FILENAME

    json_path.write_text(
        json.dumps(report_to_dict(report), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def format_stdout_summary(report: ReconcileReport) -> str:
    """Format concise stdout summary (including prominent banner on total failure)."""
    counts = report.counts()
    lines: list[str] = []

    if report.total_failure:
        lines.append("=" * 72)
        lines.append(f"  {TOTAL_FAILURE_BANNER}")
        lines.append(
            f"  Zero GW faction pages fetched/parsed ({counts['factions_attempted']} attempted)."
        )
        lines.append("=" * 72)

    mode = "DRY-RUN" if report.dry_run else "APPLY"
    lines.append(f"GW Reconcile Summary ({mode}):")
    lines.append(
        f"  GW pages fetched      : {counts['factions_succeeded']}/{counts['factions_attempted']}"
    )
    lines.append(f"  Catalogues processed  : {counts['catalogues_processed']}")
    lines.append(f"  GW value changes      : {counts['gw_changes']}")
    lines.append(f"  Overlay applied       : {counts['overlay_applied']}")
    lines.append(f"  Overlay no-ops        : {counts['overlay_noops']} (retirement candidates)")
    lines.append(f"  Overlay errors        : {counts['overlay_errors']}")
    lines.append(f"  GW unmatched          : {counts['gw_unmatched']}")
    lines.append(f"  Catalogue unmatched   : {counts['catalogue_unmatched']}")
    lines.append(f"  Ambiguous skipped     : {counts['ambiguous_matches']}")
    lines.append(f"  Fetch/parse failures  : {counts['fetch_parse_failures']}")
    lines.append(f"  Catalogue read errors : {counts['catalogue_read_errors']}")
    lines.append(f"  Uncovered catalogues  : {counts['uncovered_catalogues']}")
    lines.append(f"  Files written         : {counts['files_written']}")

    return "\n".join(lines)
