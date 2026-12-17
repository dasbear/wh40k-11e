"""Automated Phase 2 errata drift checker for wh40k-11e BSData JSON catalogues."""

from __future__ import annotations

from pathlib import Path

from .baseline import diff_findings, load_baseline
from .checks import run_all_checks
from .config import (
    DEFAULT_ASSERTIONS_DIR,
    DEFAULT_BASELINE_PATH,
    DEFAULT_DETACHMENTS_REGISTRY,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_SOURCE_VERDICTS_PATH,
)
from .loader import load_corpus
from .models import BaselineEntry, CheckerConfigError, DriftReport, Finding
from .reporter import format_stdout_summary, render_markdown_report, report_to_dict, write_reports


def run_errata_check(
    *,
    catalogue_dir: Path,
    assertions_dir: Path | None = DEFAULT_ASSERTIONS_DIR,
    detachments_registry: Path | None = DEFAULT_DETACHMENTS_REGISTRY,
    baseline_path: Path | None = DEFAULT_BASELINE_PATH,
    reconcile_report_path: Path | None = None,
    gw_rules_diff_path: Path | None = None,
    apply_overlay: bool = False,
    overlay_path: Path = DEFAULT_OVERLAY_PATH,
    source_verdicts_path: Path | None = DEFAULT_SOURCE_VERDICTS_PATH,
) -> DriftReport:
    """Run all check classes and diff findings against the committed baseline."""
    corpus = load_corpus(
        catalogue_dir,
        apply_overlay=apply_overlay,
        overlay_path=overlay_path if apply_overlay else None,
    )
    findings, coverage, phantom_census, overlay_obsolete = run_all_checks(
        corpus,
        assertions_dir=assertions_dir,
        detachments_registry=detachments_registry,
        reconcile_report_path=reconcile_report_path,
        gw_rules_diff_path=gw_rules_diff_path,
        overlay_path=overlay_path,
        source_verdicts_path=source_verdicts_path,
    )
    baseline = load_baseline(baseline_path) if baseline_path is not None else []
    new_findings, known_findings, resolved_findings = diff_findings(findings, baseline)

    return DriftReport(
        catalogue_dir=str(Path(catalogue_dir).resolve()),
        overlay_mode="in-memory" if apply_overlay else "disk",
        new_findings=new_findings,
        known_findings=known_findings,
        resolved_findings=resolved_findings,
        coverage=coverage,
        phantom_census=phantom_census,
        overlay_obsolete=overlay_obsolete,
    )


__all__ = [
    "BaselineEntry",
    "CheckerConfigError",
    "DriftReport",
    "Finding",
    "format_stdout_summary",
    "render_markdown_report",
    "report_to_dict",
    "run_errata_check",
    "write_reports",
]
