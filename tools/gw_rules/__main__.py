"""CLI entrypoint for `python3 -m tools.gw_rules`."""

from __future__ import annotations

import argparse
from pathlib import Path

from .config import (
    DEFAULT_DOCUMENTS_REGISTRY,
    DEFAULT_MAX_WORKERS,
    DEFAULT_RETRIES,
    DEFAULT_SNAPSHOTS_DIR,
    DEFAULT_TIMEOUT_SECONDS,
    FACTION_SLUGS,
    GW_RULES_BASE_URL,
)
from .reporter import format_watch_stdout_summary, write_watch_reports
from .watcher import run_watch


def _default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def cmd_watch(args: argparse.Namespace) -> int:
    factions = args.faction if args.faction else list(FACTION_SLUGS)
    snapshots_dir = Path(args.snapshots_dir).resolve()
    documents_registry = Path(args.documents_registry).resolve()
    catalogue_dir = Path(args.catalogue_dir).resolve() if args.catalogue_dir else None
    report_dir = Path(args.report_dir).resolve() if args.report_dir else None

    result, proposals = run_watch(
        factions=factions,
        snapshots_dir=snapshots_dir,
        documents_registry=documents_registry,
        catalogue_dir=catalogue_dir,
        update_snapshots=args.update_snapshots,
        watch_documents=not args.skip_documents,
        base_url=args.base_url,
        timeout=args.timeout,
        retries=args.retries,
        max_workers=args.workers,
    )

    print(format_watch_stdout_summary(result, proposals))
    if report_dir is not None:
        paths = write_watch_reports(result, proposals, report_dir)
        print(
            "Artifacts written: "
            + ", ".join(str(p) for p in (paths["diff_md"], paths["diff_json"], paths["proposals_md"], paths["proposals_json"]))
        )

    # Watch is report-only and never fails the run on source warnings or detected changes.
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gw_rules",
        description="Watch GW 40k rules-updates pages and errata/faction-pack PDFs, diff snapshots, and draft proposals.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_watch = sub.add_parser(
        "watch",
        help="Fetch GW rules sources, diff against snapshots, and draft review proposals.",
    )
    p_watch.add_argument(
        "--faction",
        action="append",
        help="Limit watch to specific GW faction slug(s) (repeatable; defaults to all 30 factions).",
    )
    p_watch.add_argument(
        "--snapshots-dir",
        default=str(DEFAULT_SNAPSHOTS_DIR),
        help="Directory for per-faction snapshot JSON files.",
    )
    p_watch.add_argument(
        "--documents-registry",
        default=str(DEFAULT_DOCUMENTS_REGISTRY),
        help="Path to committed PDF documents registry (documents.json).",
    )
    p_watch.add_argument(
        "--catalogue-dir",
        default=str(_default_repo_dir()),
        help="Read-only directory containing BSData *.json catalogues for proposal drafting.",
    )
    p_watch.add_argument(
        "--report-dir",
        help="Directory to write gw-rules-diff.{json,md} and gw-proposals.{json,md}.",
    )
    p_watch.add_argument(
        "--update-snapshots",
        action="store_true",
        help="Persist newly seeded or updated snapshots and documents.json to disk.",
    )
    p_watch.add_argument(
        "--skip-documents",
        action="store_true",
        help="Skip fetching the GW downloads/errata PDF index.",
    )
    p_watch.add_argument(
        "--base-url",
        default=GW_RULES_BASE_URL,
        help="Base URL for GW 40k rules site.",
    )
    p_watch.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout in seconds.",
    )
    p_watch.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRIES,
        help="HTTP retry count for transient errors.",
    )
    p_watch.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_MAX_WORKERS,
        help="Max concurrent HTTP workers.",
    )
    p_watch.set_defaults(func=cmd_watch)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
