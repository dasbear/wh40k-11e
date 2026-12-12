"""CLI entrypoint for `python3 -m tools.gw_reconcile`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import (
    DEFAULT_MAX_WORKERS,
    DEFAULT_OVERLAY_PATH,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    GW_BASE_URL,
)
from .overlay import OverlayConfigError
from .reconciler import run_reconcile
from .reporter import format_stdout_summary, write_reports


def _default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def cmd_run(args: argparse.Namespace) -> int:
    catalogue_dir = Path(args.catalogue_dir).resolve()
    overlay_path = Path(args.overlay).resolve()
    report_dir = Path(args.report_dir).resolve() if args.report_dir else None

    try:
        report = run_reconcile(
            catalogue_dir=catalogue_dir,
            dry_run=args.dry_run,
            overlay_path=overlay_path,
            base_url=args.base_url,
            timeout=args.timeout,
            retries=args.retries,
            max_workers=args.max_workers,
        )
    except OverlayConfigError as exc:
        print(f"ERROR: Overlay configuration error: {exc}", file=sys.stderr)
        return 1

    print(format_stdout_summary(report))
    if report_dir is not None:
        json_path, md_path = write_reports(report, report_dir)
        print(f"Reports written: {md_path}, {json_path}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gw_reconcile",
        description="Reconcile BSData JSON catalogues against official GW 40k points pages and overlay.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Fetch GW faction pages, reconcile points, and apply overlay.")
    p_run.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute diffs and reports without writing catalogue files.",
    )
    p_run.add_argument(
        "--report-dir",
        help="Directory to write gw-reconcile-report.{md,json}.",
    )
    p_run.add_argument(
        "--catalogue-dir",
        default=str(_default_repo_dir()),
        help="Directory containing BSData *.json catalogue files (defaults to repo root).",
    )
    p_run.add_argument(
        "--overlay",
        default=str(DEFAULT_OVERLAY_PATH),
        help="Path to overlay.json (defaults to tools/gw_reconcile/overlay.json).",
    )
    p_run.add_argument(
        "--base-url",
        default=GW_BASE_URL,
        help="Base URL for GW faction points pages.",
    )
    p_run.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Per-request HTTP timeout in seconds.",
    )
    p_run.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRIES,
        help="Number of retries per faction page fetch.",
    )
    p_run.add_argument(
        "--max-workers",
        type=int,
        default=DEFAULT_MAX_WORKERS,
        help="Maximum concurrent GW page fetches.",
    )
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
