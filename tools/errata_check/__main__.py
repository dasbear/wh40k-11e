"""CLI entrypoint for `python3 -m tools.errata_check`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import CheckerConfigError, format_stdout_summary, run_errata_check, write_reports
from .config import (
    DEFAULT_ASSERTIONS_DIR,
    DEFAULT_BASELINE_PATH,
    DEFAULT_DETACHMENTS_REGISTRY,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_SOURCE_VERDICTS_PATH,
)


def _default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def cmd_run(args: argparse.Namespace) -> int:
    catalogue_dir = Path(args.catalogue_dir).resolve()
    assertions_dir = None if args.no_assertions else Path(args.assertions_dir).resolve()
    detachments_registry = None if args.no_detachments else Path(args.detachments_registry).resolve()
    baseline_path = None if args.no_baseline else Path(args.baseline).resolve()
    reconcile_report_path = (
        Path(args.reconcile_report).resolve() if args.reconcile_report else None
    )
    gw_rules_diff_path = (
        Path(args.gw_rules_diff).resolve() if args.gw_rules_diff else None
    )
    overlay_path = Path(args.overlay).resolve()
    source_verdicts_path = (
        None if args.no_source_verdicts else Path(args.source_verdicts).resolve()
    )
    report_dir = Path(args.report_dir).resolve() if args.report_dir else None

    try:
        report = run_errata_check(
            catalogue_dir=catalogue_dir,
            assertions_dir=assertions_dir,
            detachments_registry=detachments_registry,
            baseline_path=baseline_path,
            reconcile_report_path=reconcile_report_path,
            gw_rules_diff_path=gw_rules_diff_path,
            apply_overlay=args.apply_overlay,
            overlay_path=overlay_path,
            source_verdicts_path=source_verdicts_path,
        )
    except CheckerConfigError as exc:
        print(f"ERROR: Errata checker configuration error: {exc}", file=sys.stderr)
        return 2

    print(format_stdout_summary(report))
    if report_dir is not None:
        json_path, md_path = write_reports(report, report_dir)
        print(f"Reports written: {md_path}, {json_path}")

    if args.fail_on_new and report.new_findings:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="errata_check",
        description="Automated errata drift checker for wh40k-11e BSData JSON catalogues (report-only by default).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run all 8 check classes and produce a drift report.")
    p_run.add_argument(
        "--catalogue-dir",
        default=str(_default_repo_dir()),
        help="Directory containing BSData *.json catalogues (defaults to repo root).",
    )
    p_run.add_argument(
        "--assertions-dir",
        default=str(DEFAULT_ASSERTIONS_DIR),
        help="Directory containing per-faction assertion *.json files.",
    )
    p_run.add_argument(
        "--no-assertions",
        action="store_true",
        help="Skip Check 7 (per-faction errata assertions).",
    )
    p_run.add_argument(
        "--detachments-registry",
        default=str(DEFAULT_DETACHMENTS_REGISTRY),
        help="Path to registries/detachments.json.",
    )
    p_run.add_argument(
        "--no-detachments",
        action="store_true",
        help="Skip Check 6 (detachment registry).",
    )
    p_run.add_argument(
        "--baseline",
        default=str(DEFAULT_BASELINE_PATH),
        help="Path to baseline.json for new/known/resolved diffing.",
    )
    p_run.add_argument(
        "--no-baseline",
        action="store_true",
        help="Do not load a baseline file (treat every finding as new).",
    )
    p_run.add_argument(
        "--reconcile-report",
        help="Deprecated compatibility flag; Check 8 (overlay obsolescence) reads --source-verdicts.",
    )
    p_run.add_argument(
        "--source-verdicts",
        default=str(DEFAULT_SOURCE_VERDICTS_PATH),
        help="Path to source_verdicts.json for Check 8 (overlay obsolescence).",
    )
    p_run.add_argument(
        "--no-source-verdicts",
        action="store_true",
        help="Skip reading source_verdicts.json for Check 8 (overlay obsolescence).",
    )
    p_run.add_argument(
        "--gw-rules-diff",
        help="Path to gw-rules-diff.json for Check 9 (GW rules changes and source warnings).",
    )
    p_run.add_argument(
        "--apply-overlay",
        action="store_true",
        help="Apply tools/gw_reconcile/overlay.json in memory (read-only) before running checks.",
    )
    p_run.add_argument(
        "--overlay",
        default=str(DEFAULT_OVERLAY_PATH),
        help="Path to overlay.json (used by --apply-overlay and Check 8).",
    )
    p_run.add_argument(
        "--report-dir",
        help="Directory to write drift-report.json and drift-report.md.",
    )
    p_run.add_argument(
        "--fail-on-new",
        action="store_true",
        help="Exit non-zero if any new (unbaselined) findings are detected (off by default; v1 is report-only).",
    )
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
