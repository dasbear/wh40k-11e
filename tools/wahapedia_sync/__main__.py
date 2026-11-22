"""CLI entrypoint for Wahapedia 11e -> BSData JSON sync pipeline."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from .builder import BuildStats, build_catalogues
from .config import GAME_SYSTEM_FILENAME, STATE_FILENAME, WAHAPEDIA_BASE_URL
from .fetcher import download_all_csvs, fetch_remote_last_update, load_dataset
from .ids import GameSystemIndex
from .manifest import MANIFEST_FILENAME, build_manifest, build_pages_site, write_manifest
from .validator import validate_catalogues


def _default_repo_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_state(repo_dir: Path) -> dict:
    p = repo_dir / STATE_FILENAME
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _write_state(repo_dir: Path, last_update: str, summary: dict) -> None:
    payload = {
        "wahapedia_last_update": last_update,
        "synced_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_url": WAHAPEDIA_BASE_URL,
        "summary": summary,
    }
    (repo_dir / STATE_FILENAME).write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )


def _write_sync_report(
    report_dir: Path,
    status: str,
    previous_ts: str,
    current_ts: str,
    stats: list[BuildStats],
) -> None:
    report_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "status": status,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "previous_wahapedia_last_update": previous_ts,
        "current_wahapedia_last_update": current_ts,
        "catalogues": len(stats),
        "units": sum(s.units for s in stats),
        "detachments": sum(s.detachments for s in stats),
        "enhancements": sum(s.enhancements for s in stats),
        "wargear_groups": sum(s.wargear_groups for s in stats),
    }
    (report_dir / "sync-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# Wahapedia 11e Sync Summary",
        "",
        f"- **Status:** `{status}`",
        f"- **Previous Wahapedia timestamp:** `{previous_ts or 'none'}`",
        f"- **Current Wahapedia timestamp:** `{current_ts or 'unknown'}`",
        f"- **Catalogues built:** {summary['catalogues']}",
        f"- **Units:** {summary['units']} | **Detachments:** {summary['detachments']} | **Enhancements:** {summary['enhancements']} | **Wargear groups/options:** {summary['wargear_groups']}",
        "",
    ]
    if stats:
        lines.append("| Catalogue | Units | Legends | Detachments | Enhancements | Wargear |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for s in stats:
            lines.append(
                f"| {s.filename} | {s.units} | {s.legends_units} | {s.detachments} | {s.enhancements} | {s.wargear_groups} |"
            )
        lines.append("")
    (report_dir / "sync-summary.md").write_text("\n".join(lines), encoding="utf-8")


def cmd_check(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    state = _read_state(repo_dir)
    local_ts = state.get("wahapedia_last_update", "")
    remote_ts = fetch_remote_last_update(base_url=args.base_url)

    print(f"Local last_update : {local_ts or '(never synced)'}")
    print(f"Remote last_update: {remote_ts}")
    if remote_ts != local_ts:
        print("Status: UPDATE AVAILABLE")
        return 2 if args.exit_code else 0
    print("Status: UP TO DATE")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    cache_dir = Path(args.cache_dir).resolve()
    ts = download_all_csvs(cache_dir=cache_dir, base_url=args.base_url)
    print(f"Downloaded Wahapedia 11e CSVs to {cache_dir} (last_update={ts})")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    cache_dir = Path(args.cache_dir).resolve()
    gs = GameSystemIndex.from_file(repo_dir / GAME_SYSTEM_FILENAME)
    dataset = load_dataset(cache_dir)

    filter_files = set(args.catalogue) if args.catalogue else None
    filter_factions = set(args.faction) if args.faction else None

    stats = build_catalogues(
        dataset=dataset,
        repo_dir=repo_dir,
        gs=gs,
        filter_filenames=filter_files,
        filter_factions=filter_factions,
        write=not args.dry_run,
    )

    total_units = sum(s.units for s in stats)
    total_dets = sum(s.detachments for s in stats)
    total_enhs = sum(s.enhancements for s in stats)
    total_wg = sum(s.wargear_groups for s in stats)
    total_tiered = sum(s.tiered_cost_units for s in stats)
    total_multisize = sum(s.multi_size_units for s in stats)

    for s in stats:
        print(
            f"  {s.filename:45s} units={s.units:3d} (legends={s.legends_units:2d}) "
            f"dets={s.detachments:2d} enhs={s.enhancements:3d} wg={s.wargear_groups:3d}"
        )
    print(
        f"\nBuilt {len(stats)} catalogues: {total_units} units, {total_dets} detachments, "
        f"{total_enhs} enhancements, {total_wg} wargear groups/options, "
        f"{total_multisize} multi-size units, {total_tiered} tiered-cost units."
    )

    if not args.dry_run and not filter_files and not filter_factions and args.update_state:
        _write_state(
            repo_dir,
            dataset.last_update,
            {
                "catalogues": len(stats),
                "units": total_units,
                "detachments": total_dets,
                "enhancements": total_enhs,
                "wargear_groups": total_wg,
            },
        )
        write_manifest(repo_dir)
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    gs = GameSystemIndex.from_file(repo_dir / GAME_SYSTEM_FILENAME)
    results = validate_catalogues(repo_dir, gs, filenames=args.catalogue or None)

    err_total = 0
    warn_total = 0
    for r in results:
        err_total += len(r.errors)
        warn_total += len(r.warnings)
        if r.errors:
            print(f"FAIL {r.filename} ({len(r.errors)} errors):")
            for e in r.errors[:10]:
                print(f"  - {e}")
        elif args.verbose:
            print(f"OK   {r.filename} ({r.unit_count} units, {len(r.warnings)} warnings)")

    print(
        f"\nValidated {len(results)} catalogues: {err_total} errors, {warn_total} warnings."
    )
    return 1 if err_total else 0


def cmd_manifest(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    if args.check:
        expected = build_manifest(repo_dir)
        manifest_path = repo_dir / MANIFEST_FILENAME
        if not manifest_path.exists():
            print(f"FAIL: {MANIFEST_FILENAME} is missing. Run 'manifest' to generate it.", file=sys.stderr)
            return 1
        actual = json.loads(manifest_path.read_text(encoding="utf-8"))
        if actual != expected:
            print(f"FAIL: {MANIFEST_FILENAME} is out of date. Run 'python3 -m tools.wahapedia_sync manifest'.", file=sys.stderr)
            return 1
        print(f"OK   {MANIFEST_FILENAME} matches {len(expected['catalogues'])} catalogues.")
        return 0

    if args.pages_dir:
        pages_dir = Path(args.pages_dir).resolve()
        manifest = build_pages_site(repo_dir, pages_dir)
        print(
            f"Built GitLab Pages bundle in {pages_dir} "
            f"({len(manifest['catalogues'])} catalogues + {GAME_SYSTEM_FILENAME} + index.json + index.html)."
        )
        return 0

    manifest = write_manifest(repo_dir)
    print(f"Wrote {repo_dir / MANIFEST_FILENAME} ({len(manifest['catalogues'])} catalogues).")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_dir).resolve()
    cache_dir = Path(args.cache_dir).resolve()
    report_dir = Path(args.report_dir).resolve() if args.report_dir else None
    state = _read_state(repo_dir)
    local_ts = state.get("wahapedia_last_update", "")

    if not args.skip_fetch:
        remote_ts = fetch_remote_last_update(base_url=args.base_url)
        if not args.force and remote_ts == local_ts:
            print(f"Already up to date with Wahapedia ({remote_ts}). Use --force to rebuild.")
            if report_dir:
                _write_sync_report(report_dir, "up_to_date", local_ts, remote_ts, [])
            return 0
        print(f"Wahapedia update detected ({local_ts or 'none'} -> {remote_ts}); downloading CSVs...")
        download_all_csvs(cache_dir=cache_dir, base_url=args.base_url)

    gs = GameSystemIndex.from_file(repo_dir / GAME_SYSTEM_FILENAME)
    dataset = load_dataset(cache_dir)
    stats = build_catalogues(dataset=dataset, repo_dir=repo_dir, gs=gs, write=True)

    results = validate_catalogues(repo_dir, gs)
    errors = sum(len(r.errors) for r in results)
    if errors:
        print(f"Validation failed with {errors} errors!", file=sys.stderr)
        for r in results:
            for e in r.errors[:5]:
                print(f"  [{r.filename}] {e}", file=sys.stderr)
        if report_dir:
            _write_sync_report(report_dir, "validation_failed", local_ts, dataset.last_update, stats)
        return 1

    _write_state(
        repo_dir,
        dataset.last_update,
        {
            "catalogues": len(stats),
            "units": sum(s.units for s in stats),
            "detachments": sum(s.detachments for s in stats),
            "enhancements": sum(s.enhancements for s in stats),
            "wargear_groups": sum(s.wargear_groups for s in stats),
        },
    )
    write_manifest(repo_dir)

    if report_dir:
        _write_sync_report(report_dir, "synced", local_ts, dataset.last_update, stats)

    print(
        f"Sync complete: {len(stats)} catalogues rebuilt, validated, and indexed "
        f"(Wahapedia last_update={dataset.last_update})."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wahapedia_sync",
        description="Sync Warhammer 40,000 11th Edition Wahapedia CSV exports into BSData JSON catalogues.",
    )
    parser.add_argument(
        "--repo-dir",
        default=str(_default_repo_dir()),
        help="Path to the wh40k-11e repository root.",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(_default_repo_dir() / ".wahapedia-cache"),
        help="Directory to store downloaded Wahapedia CSV files.",
    )
    parser.add_argument(
        "--base-url",
        default=WAHAPEDIA_BASE_URL,
        help="Base URL for Wahapedia 11e CSV exports.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check if Wahapedia has a newer Last_update.csv.")
    p_check.add_argument(
        "--exit-code",
        action="store_true",
        help="Exit with code 2 when an update is available.",
    )
    p_check.set_defaults(func=cmd_check)

    p_fetch = sub.add_parser("fetch", help="Download all Wahapedia 11e CSV files to cache.")
    p_fetch.set_defaults(func=cmd_fetch)

    p_build = sub.add_parser("build", help="Rebuild BSData JSON catalogues from cached CSVs.")
    p_build.add_argument("--catalogue", action="append", help="Build only specific catalogue filename(s).")
    p_build.add_argument("--faction", action="append", help="Build only specific Wahapedia faction_id(s).")
    p_build.add_argument("--dry-run", action="store_true", help="Build in memory without writing files.")
    p_build.add_argument("--update-state", action="store_true", help="Write .wahapedia-state.json and index.json.")
    p_build.set_defaults(func=cmd_build)

    p_val = sub.add_parser("validate", help="Validate BSData JSON catalogues.")
    p_val.add_argument("--catalogue", action="append", help="Validate specific catalogue filename(s).")
    p_val.add_argument("-v", "--verbose", action="store_true", help="Show per-catalogue OK lines.")
    p_val.set_defaults(func=cmd_validate)

    p_man = sub.add_parser("manifest", help="Generate or verify index.json and GitLab Pages bundle.")
    p_man.add_argument("--check", action="store_true", help="Fail if index.json is missing or stale.")
    p_man.add_argument("--pages-dir", help="Build full GitLab Pages static site into this directory.")
    p_man.set_defaults(func=cmd_manifest)

    p_sync = sub.add_parser("sync", help="Check, fetch, build, validate, and update state/manifest.")
    p_sync.add_argument("--force", action="store_true", help="Rebuild even if Last_update.csv has not changed.")
    p_sync.add_argument("--skip-fetch", action="store_true", help="Use already-cached CSVs without network.")
    p_sync.add_argument("--report-dir", help="Optional directory for sync-summary.{json,md} reports.")
    p_sync.set_defaults(func=cmd_sync)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
