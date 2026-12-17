"""Snapshot/document registry persistence and heading-anchored diffing for tools/gw_rules."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .config import (
    MAX_EXCERPT_CHARS,
    PDF_TEXT_EXTRACTION_MODE,
    PDF_TEXT_EXTRACTION_NOTE,
    SLUG_TO_PRIMARY_CATALOGUE,
)
from .models import (
    ChangeCandidate,
    DocumentRecord,
    FactionSnapshot,
    GWRulesConfigError,
    RulesSection,
)


def _short_hash(text: str, length: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def bounded_excerpt(text: str, *, max_chars: int = MAX_EXCERPT_CHARS) -> str:
    """Return a single-line bounded excerpt of `text`."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 3)].rstrip() + "..."


def focused_diff_excerpts(
    before: str, after: str, *, max_chars: int = MAX_EXCERPT_CHARS
) -> tuple[str, str]:
    """Return bounded (before_excerpt, after_excerpt), centering near the first diverging offset."""
    b_clean = " ".join(before.split())
    a_clean = " ".join(after.split())
    if len(b_clean) <= max_chars and len(a_clean) <= max_chars:
        return b_clean, a_clean

    # Locate first differing character so long rules still show the actual changed clause
    min_len = min(len(b_clean), len(a_clean))
    diff_at = min_len
    for i in range(min_len):
        if b_clean[i] != a_clean[i]:
            diff_at = i
            break

    context_before = min(60, max_chars // 4)
    start = max(0, diff_at - context_before)
    if start > 0:
        # Snap back slightly to whitespace boundary for readability
        ws = b_clean.rfind(" ", 0, start + 1)
        if ws != -1 and start - ws <= 20:
            start = ws + 1

    def _slice(s: str) -> str:
        if len(s) <= max_chars:
            return s
        prefix = "..." if start > 0 else ""
        avail = max_chars - len(prefix)
        chunk = s[start : start + avail]
        if start + avail < len(s):
            chunk = chunk[: max(0, avail - 3)].rstrip() + "..."
        return prefix + chunk

    return _slice(b_clean), _slice(a_clean)


def load_faction_snapshot(path: Path) -> FactionSnapshot:
    """Load and validate a committed faction snapshot JSON file."""
    if not path.exists():
        raise GWRulesConfigError(f"Snapshot file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GWRulesConfigError(f"Malformed snapshot JSON in {path}: {exc}") from exc
    return FactionSnapshot.from_dict(raw, ctx=path.name)


def save_faction_snapshot(snapshot: FactionSnapshot, path: Path) -> None:
    """Write a canonical, deterministically ordered faction snapshot JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(snapshot.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def load_documents_registry(path: Path) -> list[DocumentRecord]:
    """Load and validate tools/gw_rules/documents.json."""
    if not path.exists():
        raise GWRulesConfigError(f"Documents registry not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GWRulesConfigError(f"Malformed documents registry JSON in {path}: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
        raise GWRulesConfigError(f"{path}: expected object with schemaVersion == 1")
    docs = raw.get("documents")
    if not isinstance(docs, list):
        raise GWRulesConfigError(f"{path}: 'documents' must be a list")
    out: list[DocumentRecord] = []
    seen_ids: set[str] = set()
    for i, item in enumerate(docs):
        rec = DocumentRecord.from_dict(item, ctx=f"{path.name}#documents[{i}]")
        if rec.id in seen_ids:
            raise GWRulesConfigError(f"{path.name}: duplicate document id {rec.id!r}")
        seen_ids.add(rec.id)
        out.append(rec)
    out.sort(key=lambda d: d.sort_key())
    return out


def save_documents_registry(documents: list[DocumentRecord], path: Path) -> None:
    """Write canonical sorted tools/gw_rules/documents.json."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(documents, key=lambda d: d.sort_key())
    payload: dict[str, Any] = {
        "schemaVersion": 1,
        "pdf_text_mode": PDF_TEXT_EXTRACTION_MODE,
        "pdf_text_note": PDF_TEXT_EXTRACTION_NOTE,
        "documents": [d.to_dict() for d in ordered],
    }
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _catalogue_for_faction(faction: str) -> str:
    return SLUG_TO_PRIMARY_CATALOGUE.get(faction, faction)


def _section_finding_key(faction: str, section_key: str, change_type: str, after_text: str) -> str:
    """Build a deterministic, stable finding key for baseline diffing."""
    key_tag = section_key[:64] if len(section_key) <= 64 else f"{section_key[:51]}-{_short_hash(section_key, 12)}"
    fp = "removed" if change_type == "removed" else _short_hash(after_text, 12)
    return f"gw-rules-changes::{faction}::{key_tag}::{fp}"


def diff_faction_snapshots(
    old_snapshot: FactionSnapshot,
    new_snapshot: FactionSnapshot,
) -> list[ChangeCandidate]:
    """Compare two canonical FactionSnapshots anchored on section headings."""
    old_by_key: dict[str, RulesSection] = {s.key: s for s in old_snapshot.sections}
    new_by_key: dict[str, RulesSection] = {s.key: s for s in new_snapshot.sections}

    faction = new_snapshot.faction
    catalogue = _catalogue_for_faction(faction)
    candidates: list[ChangeCandidate] = []

    all_keys = sorted(set(old_by_key) | set(new_by_key))
    for key in all_keys:
        old_sec = old_by_key.get(key)
        new_sec = new_by_key.get(key)

        if old_sec is None and new_sec is not None:
            candidates.append(
                ChangeCandidate(
                    finding_key=_section_finding_key(faction, key, "added", new_sec.text),
                    source_type="faction-updates",
                    change_type="added",
                    faction=faction,
                    catalogue=catalogue,
                    section_heading=new_sec.heading,
                    source_url=new_snapshot.source_url,
                    document_date=new_sec.date or new_snapshot.document_date,
                    before_excerpt="",
                    after_excerpt=bounded_excerpt(new_sec.text),
                    before_text="",
                    after_text=new_sec.text,
                    section_title=new_sec.title or new_sec.heading,
                    publication=new_sec.publication,
                    category=new_sec.category,
                )
            )
        elif old_sec is not None and new_sec is None:
            candidates.append(
                ChangeCandidate(
                    finding_key=_section_finding_key(faction, key, "removed", ""),
                    source_type="faction-updates",
                    change_type="removed",
                    faction=faction,
                    catalogue=catalogue,
                    section_heading=old_sec.heading,
                    source_url=new_snapshot.source_url,
                    document_date=new_snapshot.document_date or old_sec.date,
                    before_excerpt=bounded_excerpt(old_sec.text),
                    after_excerpt="",
                    before_text=old_sec.text,
                    after_text="",
                    section_title=old_sec.title or old_sec.heading,
                    publication=old_sec.publication,
                    category=old_sec.category,
                )
            )
        elif old_sec is not None and new_sec is not None:
            if old_sec.text != new_sec.text:
                b_ex, a_ex = focused_diff_excerpts(old_sec.text, new_sec.text)
                candidates.append(
                    ChangeCandidate(
                        finding_key=_section_finding_key(faction, key, "modified", new_sec.text),
                        source_type="faction-updates",
                        change_type="modified",
                        faction=faction,
                        catalogue=catalogue,
                        section_heading=new_sec.heading,
                        source_url=new_snapshot.source_url,
                        document_date=new_sec.date or new_snapshot.document_date,
                        before_excerpt=b_ex,
                        after_excerpt=a_ex,
                        before_text=old_sec.text,
                        after_text=new_sec.text,
                        section_title=new_sec.title or new_sec.heading,
                        publication=new_sec.publication,
                        category=new_sec.category,
                    )
                )

    candidates.sort(key=lambda c: c.sort_key())
    return candidates


def _doc_summary_excerpt(doc: DocumentRecord) -> str:
    return bounded_excerpt(f"{doc.name} | date={doc.date or 'unknown'} | hash={doc.hash} | url={doc.url}")


def diff_document_registries(
    old_docs: list[DocumentRecord],
    new_docs: list[DocumentRecord],
) -> list[ChangeCandidate]:
    """Diff two tracked GW PDF document registries (detect-only in v1)."""
    old_by_id = {d.id: d for d in old_docs}
    new_by_id = {d.id: d for d in new_docs}
    candidates: list[ChangeCandidate] = []

    for doc_id in sorted(set(old_by_id) | set(new_by_id)):
        old_d = old_by_id.get(doc_id)
        new_d = new_by_id.get(doc_id)

        if old_d is None and new_d is not None:
            hash_tag = _short_hash(f"{new_d.url}|{new_d.date}|{new_d.hash}", 12)
            candidates.append(
                ChangeCandidate(
                    finding_key=f"gw-rules-changes::document::{doc_id}::{hash_tag}",
                    source_type="document-pdf",
                    change_type="added",
                    faction=new_d.faction,
                    catalogue=_catalogue_for_faction(new_d.faction),
                    section_heading=new_d.name,
                    source_url=new_d.url,
                    document_date=new_d.date,
                    before_excerpt="",
                    after_excerpt=_doc_summary_excerpt(new_d),
                    note="document changed — manual text review",
                )
            )
        elif old_d is not None and new_d is None:
            candidates.append(
                ChangeCandidate(
                    finding_key=f"gw-rules-changes::document::{doc_id}::removed",
                    source_type="document-pdf",
                    change_type="removed",
                    faction=old_d.faction,
                    catalogue=_catalogue_for_faction(old_d.faction),
                    section_heading=old_d.name,
                    source_url=old_d.url,
                    document_date=old_d.date,
                    before_excerpt=_doc_summary_excerpt(old_d),
                    after_excerpt="",
                    note="document changed — manual text review",
                )
            )
        elif old_d is not None and new_d is not None:
            if (old_d.url, old_d.date, old_d.hash) != (new_d.url, new_d.date, new_d.hash):
                hash_tag = _short_hash(f"{new_d.url}|{new_d.date}|{new_d.hash}", 12)
                candidates.append(
                    ChangeCandidate(
                        finding_key=f"gw-rules-changes::document::{doc_id}::{hash_tag}",
                        source_type="document-pdf",
                        change_type="modified",
                        faction=new_d.faction,
                        catalogue=_catalogue_for_faction(new_d.faction),
                        section_heading=new_d.name,
                        source_url=new_d.url,
                        document_date=new_d.date,
                        before_excerpt=_doc_summary_excerpt(old_d),
                        after_excerpt=_doc_summary_excerpt(new_d),
                        note="document changed — manual text review",
                    )
                )

    candidates.sort(key=lambda c: c.sort_key())
    return candidates
