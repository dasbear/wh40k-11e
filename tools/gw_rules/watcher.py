"""End-to-end watch + snapshot + diff + proposal drafting pipeline for tools/gw_rules."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Iterable

from tools.gw_reconcile.fetcher import GWFetchError

from .config import (
    DEFAULT_DOCUMENTS_REGISTRY,
    DEFAULT_MAX_WORKERS,
    DEFAULT_RETRIES,
    DEFAULT_SNAPSHOTS_DIR,
    DEFAULT_TIMEOUT_SECONDS,
    FACTION_SLUGS,
    GW_DOWNLOADS_API_URL,
    GW_RULES_BASE_URL,
    PDF_TEXT_EXTRACTION_MODE,
    SLUG_TO_PRIMARY_CATALOGUE,
)
from .differ import (
    diff_document_registries,
    diff_faction_snapshots,
    load_documents_registry,
    load_faction_snapshot,
    save_documents_registry,
    save_faction_snapshot,
)
from .drafter import draft_proposals
from .fetcher import (
    RawDownloadItem,
    faction_updates_url,
    fetch_document_fingerprint,
    fetch_downloads_index,
    fetch_faction_updates_page,
)
from .models import (
    DocumentRecord,
    DraftProposal,
    FactionSnapshot,
    GWRulesConfigError,
    GWRulesParseError,
    SourceWarning,
    WatchDiffResult,
)
from .parser import parse_faction_updates_html

FetchPageFn = Callable[[str], str]
FetchDownloadsIndexFn = Callable[[], list[RawDownloadItem]]
FetchDocFingerprintFn = Callable[[str, DocumentRecord | None, str], tuple[str, str, int | None]]


def _default_fetch_page_fn(
    *, base_url: str, timeout: int, retries: int
) -> FetchPageFn:
    def _fn(slug: str) -> str:
        return fetch_faction_updates_page(
            slug,
            base_url=base_url,
            timeout=timeout,
            retries=retries,
        )

    return _fn


def _default_fetch_index_fn(*, timeout: int, retries: int) -> FetchDownloadsIndexFn:
    def _fn() -> list[RawDownloadItem]:
        return fetch_downloads_index(timeout=timeout, retries=retries)

    return _fn


def _default_fetch_fingerprint_fn(*, timeout: int, retries: int) -> FetchDocFingerprintFn:
    def _fn(
        url: str, existing: DocumentRecord | None, date: str
    ) -> tuple[str, str, int | None]:
        return fetch_document_fingerprint(
            url,
            existing=existing,
            date=date,
            timeout=timeout,
            retries=retries,
        )

    return _fn


def run_watch(
    *,
    factions: Iterable[str] = FACTION_SLUGS,
    snapshots_dir: Path = DEFAULT_SNAPSHOTS_DIR,
    documents_registry: Path = DEFAULT_DOCUMENTS_REGISTRY,
    catalogue_dir: Path | None = None,
    update_snapshots: bool = False,
    watch_documents: bool = True,
    base_url: str = GW_RULES_BASE_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    max_workers: int = DEFAULT_MAX_WORKERS,
    fetch_page_fn: FetchPageFn | None = None,
    fetch_index_fn: FetchDownloadsIndexFn | None = None,
    fetch_doc_fingerprint_fn: FetchDocFingerprintFn | None = None,
) -> tuple[WatchDiffResult, list[DraftProposal]]:
    """Watch GW faction updates pages + rules PDFs, diff against snapshots, and draft proposals.

    Never writes to overlay.json, assertions/, or any BSData catalogue JSON.
    Never fails the run or clobbers snapshots on individual source fetch failures.
    """
    faction_list = sorted(dict.fromkeys(factions))
    page_fetcher = fetch_page_fn or _default_fetch_page_fn(
        base_url=base_url, timeout=timeout, retries=retries
    )
    index_fetcher = fetch_index_fn or _default_fetch_index_fn(
        timeout=timeout, retries=retries
    )
    fp_fetcher = fetch_doc_fingerprint_fn or _default_fetch_fingerprint_fn(
        timeout=timeout, retries=retries
    )

    result = WatchDiffResult(
        pdf_text_mode=PDF_TEXT_EXTRACTION_MODE,
        factions_watched=len(faction_list),
        snapshots_updated=update_snapshots,
    )

    # ------------------------------------------------------------------
    # 1. Fetch + parse + diff all per-faction GW rules-updates pages
    # ------------------------------------------------------------------
    def _fetch_and_parse(slug: str) -> tuple[str, FactionSnapshot | None, str | None]:
        url = faction_updates_url(slug, base_url=base_url)
        try:
            html = page_fetcher(slug)
            snap = parse_faction_updates_html(html, faction=slug, source_url=url)
            return slug, snap, None
        except (GWFetchError, GWRulesParseError, OSError, RuntimeError) as exc:
            return slug, None, str(exc)

    parsed_by_faction: dict[str, tuple[FactionSnapshot | None, str | None]] = {}
    workers = max(1, min(max_workers, max(1, len(faction_list))))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(_fetch_and_parse, slug): slug for slug in faction_list}
        for fut in as_completed(future_map):
            slug, snap, err = fut.result()
            parsed_by_faction[slug] = (snap, err)

    for slug in faction_list:
        snap, err = parsed_by_faction[slug]
        url = faction_updates_url(slug, base_url=base_url)
        cat_label = SLUG_TO_PRIMARY_CATALOGUE.get(slug, slug)

        if err is not None or snap is None:
            result.factions_failed += 1
            result.source_warnings.append(
                SourceWarning(
                    finding_key=f"gw-rules-source::{slug}",
                    source_type="faction-updates",
                    faction=slug,
                    catalogue=cat_label,
                    target=f"{slug}/updates",
                    source_url=url,
                    error=err or "unknown fetch error",
                    message=(
                        f"GW rules-updates source for {slug!r} failed to fetch/parse "
                        f"(existing snapshot preserved): {err}"
                    ),
                )
            )
            continue

        result.factions_succeeded += 1
        snap_path = snapshots_dir / f"{slug}.json"

        if not snap_path.exists():
            # Initial baseline seed for this faction: zero candidates
            result.factions_seeded.append(slug)
            if update_snapshots:
                save_faction_snapshot(snap, snap_path)
            continue

        try:
            old_snap = load_faction_snapshot(snap_path)
        except GWRulesConfigError as exc:
            result.source_warnings.append(
                SourceWarning(
                    finding_key=f"gw-rules-source::{slug}::corrupt-snapshot",
                    source_type="faction-updates",
                    faction=slug,
                    catalogue=cat_label,
                    target=snap_path.name,
                    source_url=url,
                    error=str(exc),
                    message=f"Existing snapshot for {slug!r} is unreadable: {exc}",
                )
            )
            continue

        faction_candidates = diff_faction_snapshots(old_snap, snap)
        if faction_candidates:
            result.factions_changed.append(slug)
            result.candidates.extend(faction_candidates)

        if update_snapshots and (
            faction_candidates or old_snap.to_dict() != snap.to_dict()
        ):
            save_faction_snapshot(snap, snap_path)

    # ------------------------------------------------------------------
    # 2. Fetch + hash + diff GW 40K rules PDF documents registry
    # ------------------------------------------------------------------
    if watch_documents:
        old_docs: list[DocumentRecord] | None = None
        if documents_registry.exists():
            try:
                old_docs = load_documents_registry(documents_registry)
            except GWRulesConfigError as exc:
                result.source_warnings.append(
                    SourceWarning(
                        finding_key="gw-rules-source::documents-registry::corrupt",
                        source_type="documents-index",
                        faction="core-rules",
                        catalogue="(gw-documents)",
                        target=documents_registry.name,
                        source_url=GW_DOWNLOADS_API_URL,
                        error=str(exc),
                        message=f"Existing documents registry is unreadable: {exc}",
                    )
                )
                old_docs = []

        old_by_id = {d.id: d for d in (old_docs or [])}

        try:
            raw_items = index_fetcher()
        except (GWFetchError, OSError, RuntimeError) as exc:
            result.source_warnings.append(
                SourceWarning(
                    finding_key="gw-rules-source::documents-index",
                    source_type="documents-index",
                    faction="core-rules",
                    catalogue="(gw-documents)",
                    target="gw-downloads-index",
                    source_url=GW_DOWNLOADS_API_URL,
                    error=str(exc),
                    message=(
                        f"GW downloads/errata index failed to fetch "
                        f"(existing document registry preserved): {exc}"
                    ),
                )
            )
            result.documents_tracked = len(old_by_id)
        else:
            def _hash_item(
                item: RawDownloadItem,
            ) -> tuple[RawDownloadItem, DocumentRecord | None, str | None]:
                prev = old_by_id.get(item.id)
                try:
                    sha, etag, cl = fp_fetcher(item.url, prev, item.date)
                    return (
                        item,
                        DocumentRecord(
                            id=item.id,
                            name=item.name,
                            faction=item.faction,
                            category=item.category,
                            url=item.url,
                            date=item.date,
                            hash=sha,
                            etag=etag,
                            content_length=cl,
                        ),
                        None,
                    )
                except (GWFetchError, OSError, RuntimeError) as exc:
                    return item, None, str(exc)

            new_docs: list[DocumentRecord] = []
            doc_workers = max(1, min(max_workers, max(1, len(raw_items))))
            with ThreadPoolExecutor(max_workers=doc_workers) as pool:
                doc_futs = [pool.submit(_hash_item, item) for item in raw_items]
                for fut in as_completed(doc_futs):
                    item, rec, err = fut.result()
                    if err is not None or rec is None:
                        cat_label = SLUG_TO_PRIMARY_CATALOGUE.get(item.faction, item.faction)
                        result.source_warnings.append(
                            SourceWarning(
                                finding_key=f"gw-rules-source::document::{item.id}",
                                source_type="document-pdf",
                                faction=item.faction,
                                catalogue=cat_label,
                                target=item.name,
                                source_url=item.url,
                                error=err or "unknown fetch error",
                                message=(
                                    f"GW rules PDF {item.name!r} failed to fetch/hash "
                                    f"(existing registry entry preserved): {err}"
                                ),
                            )
                        )
                        # Preserve prior entry so transient fetch error never triggers bogus removal diff
                        if item.id in old_by_id:
                            new_docs.append(old_by_id[item.id])
                    else:
                        new_docs.append(rec)

            new_docs.sort(key=lambda d: d.sort_key())
            result.documents_tracked = len(new_docs)

            if old_docs is None:
                # Initial baseline seed of documents.json: zero candidates
                result.documents_seeded = True
                if update_snapshots:
                    save_documents_registry(new_docs, documents_registry)
            else:
                doc_candidates = diff_document_registries(old_docs, new_docs)
                result.documents_changed = len(doc_candidates)
                result.candidates.extend(doc_candidates)
                if update_snapshots and (
                    doc_candidates
                    or [d.to_dict() for d in old_docs] != [d.to_dict() for d in new_docs]
                ):
                    save_documents_registry(new_docs, documents_registry)

    result.candidates.sort(key=lambda c: c.sort_key())
    result.source_warnings.sort(key=lambda w: w.sort_key())

    proposals = draft_proposals(result.candidates, catalogue_dir=catalogue_dir)
    return result, proposals
