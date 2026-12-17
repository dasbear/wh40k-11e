"""Core data structures for tools/gw_rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class GWRulesConfigError(ValueError):
    """Raised on malformed snapshot JSON, document registry JSON, or diff artifact JSON."""


class GWRulesParseError(RuntimeError):
    """Raised when a GW rules-updates HTML page cannot be parsed."""


@dataclass(frozen=True)
class RulesSection:
    """One canonicalized, heading-anchored section from a GW faction updates page."""

    key: str
    heading: str
    text: str
    release: str = ""
    date: str = ""
    publication: str = ""
    category: str = ""
    title: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "heading": self.heading,
            "release": self.release,
            "date": self.date,
            "publication": self.publication,
            "category": self.category,
            "title": self.title,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], ctx: str = "section") -> "RulesSection":
        if not isinstance(raw, dict):
            raise GWRulesConfigError(f"{ctx}: must be an object")
        key = raw.get("key")
        heading = raw.get("heading")
        text = raw.get("text")
        if not isinstance(key, str) or not key.strip():
            raise GWRulesConfigError(f"{ctx}: 'key' must be a non-empty string")
        if not isinstance(heading, str) or not heading.strip():
            raise GWRulesConfigError(f"{ctx}: 'heading' must be a non-empty string")
        if not isinstance(text, str):
            raise GWRulesConfigError(f"{ctx}: 'text' must be a string")
        return cls(
            key=key.strip(),
            heading=heading.strip(),
            text=text,
            release=str(raw.get("release", "")),
            date=str(raw.get("date", "")),
            publication=str(raw.get("publication", "")),
            category=str(raw.get("category", "")),
            title=str(raw.get("title", "")),
        )


@dataclass(frozen=True)
class FactionSnapshot:
    """Canonical rules-update snapshot for one GW faction."""

    faction: str
    source_url: str
    document_date: str
    sections: tuple[RulesSection, ...]

    def to_dict(self) -> dict[str, Any]:
        ordered = sorted(self.sections, key=lambda s: (s.key, s.heading))
        return {
            "schemaVersion": 1,
            "faction": self.faction,
            "source_url": self.source_url,
            "document_date": self.document_date,
            "sections": [s.to_dict() for s in ordered],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], ctx: str = "snapshot") -> "FactionSnapshot":
        if not isinstance(raw, dict):
            raise GWRulesConfigError(f"{ctx}: top-level JSON must be an object")
        if raw.get("schemaVersion") != 1:
            raise GWRulesConfigError(f"{ctx}: 'schemaVersion' must be 1")
        faction = raw.get("faction")
        source_url = raw.get("source_url")
        doc_date = raw.get("document_date", "")
        raw_sections = raw.get("sections")
        if not isinstance(faction, str) or not faction.strip():
            raise GWRulesConfigError(f"{ctx}: 'faction' must be a non-empty string")
        if not isinstance(source_url, str) or not source_url.strip():
            raise GWRulesConfigError(f"{ctx}: 'source_url' must be a non-empty string")
        if not isinstance(doc_date, str):
            raise GWRulesConfigError(f"{ctx}: 'document_date' must be a string")
        if not isinstance(raw_sections, list):
            raise GWRulesConfigError(f"{ctx}: 'sections' must be a list")
        sections = tuple(
            RulesSection.from_dict(item, f"{ctx}#sections[{i}]")
            for i, item in enumerate(raw_sections)
        )
        return cls(
            faction=faction.strip(),
            source_url=source_url.strip(),
            document_date=doc_date.strip(),
            sections=sections,
        )


@dataclass(frozen=True)
class DocumentRecord:
    """One tracked GW rules/errata/balance PDF document in documents.json."""

    id: str
    name: str
    faction: str
    category: str
    url: str
    date: str
    hash: str
    etag: str = ""
    content_length: int | None = None

    def sort_key(self) -> tuple[str, str, str]:
        return (self.faction, self.id, self.name)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "faction": self.faction,
            "category": self.category,
            "url": self.url,
            "date": self.date,
            "hash": self.hash,
        }
        if self.etag:
            out["etag"] = self.etag
        if self.content_length is not None:
            out["content_length"] = self.content_length
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any], ctx: str = "document") -> "DocumentRecord":
        if not isinstance(raw, dict):
            raise GWRulesConfigError(f"{ctx}: must be an object")
        for req in ("id", "name", "faction", "url", "date", "hash"):
            val = raw.get(req)
            if not isinstance(val, str) or (req != "date" and not val.strip()):
                raise GWRulesConfigError(f"{ctx}: field {req!r} must be a non-empty string")
        cl = raw.get("content_length")
        if cl is not None and (isinstance(cl, bool) or not isinstance(cl, int) or cl < 0):
            raise GWRulesConfigError(f"{ctx}: 'content_length' must be a non-negative integer")
        return cls(
            id=raw["id"].strip(),
            name=raw["name"].strip(),
            faction=raw["faction"].strip(),
            category=str(raw.get("category", "")).strip(),
            url=raw["url"].strip(),
            date=raw["date"].strip(),
            hash=raw["hash"].strip(),
            etag=str(raw.get("etag", "")).strip(),
            content_length=cl,
        )


@dataclass(frozen=True)
class ChangeCandidate:
    """One candidate finding raised by diffing GW rules pages or PDF documents."""

    finding_key: str
    source_type: str  # "faction-updates" | "document-pdf"
    change_type: str  # "added" | "modified" | "removed"
    faction: str
    catalogue: str
    section_heading: str
    source_url: str
    document_date: str
    before_excerpt: str
    after_excerpt: str
    before_text: str = ""
    after_text: str = ""
    section_title: str = ""
    publication: str = ""
    category: str = ""
    note: str = ""

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.faction, self.source_type, self.section_heading, self.finding_key)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "finding_key": self.finding_key,
            "source_type": self.source_type,
            "change_type": self.change_type,
            "faction": self.faction,
            "catalogue": self.catalogue,
            "section_heading": self.section_heading,
            "source_url": self.source_url,
            "document_date": self.document_date,
            "before_excerpt": self.before_excerpt,
            "after_excerpt": self.after_excerpt,
        }
        if self.before_text:
            payload["before_text"] = self.before_text
        if self.after_text:
            payload["after_text"] = self.after_text
        if self.section_title:
            payload["section_title"] = self.section_title
        if self.publication:
            payload["publication"] = self.publication
        if self.category:
            payload["category"] = self.category
        if self.note:
            payload["note"] = self.note
        return payload


@dataclass(frozen=True)
class SourceWarning:
    """Warning emitted when a GW source fails to fetch, disappears, or fails to parse."""

    finding_key: str
    source_type: str  # "faction-updates" | "documents-index" | "document-pdf"
    faction: str
    catalogue: str
    target: str
    source_url: str
    error: str
    message: str

    def sort_key(self) -> tuple[str, str, str]:
        return (self.faction, self.source_type, self.finding_key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_key": self.finding_key,
            "source_type": self.source_type,
            "faction": self.faction,
            "catalogue": self.catalogue,
            "target": self.target,
            "source_url": self.source_url,
            "error": self.error,
            "message": self.message,
        }


@dataclass
class WatchDiffResult:
    """Complete result of a GW rules watch + snapshot + diff cycle."""

    pdf_text_mode: str
    factions_watched: int = 0
    factions_succeeded: int = 0
    factions_failed: int = 0
    factions_seeded: list[str] = field(default_factory=list)
    factions_changed: list[str] = field(default_factory=list)
    documents_tracked: int = 0
    documents_seeded: bool = False
    documents_changed: int = 0
    candidates: list[ChangeCandidate] = field(default_factory=list)
    source_warnings: list[SourceWarning] = field(default_factory=list)
    snapshots_updated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": 1,
            "pdf_text_mode": self.pdf_text_mode,
            "summary": {
                "factions_watched": self.factions_watched,
                "factions_succeeded": self.factions_succeeded,
                "factions_failed": self.factions_failed,
                "factions_seeded": len(self.factions_seeded),
                "factions_changed": len(self.factions_changed),
                "documents_tracked": self.documents_tracked,
                "documents_seeded": self.documents_seeded,
                "documents_changed": self.documents_changed,
                "candidates_count": len(self.candidates),
                "source_warnings_count": len(self.source_warnings),
                "snapshots_updated": self.snapshots_updated,
            },
            "factions_seeded": sorted(self.factions_seeded),
            "factions_changed": sorted(self.factions_changed),
            "candidates": [c.to_dict() for c in sorted(self.candidates, key=lambda x: x.sort_key())],
            "source_warnings": [
                w.to_dict() for w in sorted(self.source_warnings, key=lambda x: x.sort_key())
            ],
        }


@dataclass(frozen=True)
class DraftProposal:
    """One human-reviewable proposal drafted from a GW rules ChangeCandidate."""

    proposal_id: str
    finding_key: str
    faction: str
    catalogue: str
    section_heading: str
    source_url: str
    document_date: str
    change_type: str
    before_excerpt: str
    after_excerpt: str
    draft_kind: str  # "overlay:points-set" | "overlay:ability-text-replace" | "assertion:ability-text-contains" | "assertion:ability-text-not-contains" | "manual-review"
    status: str  # "ready" | "needs-manual-guard" | "manual-review"
    reason: str
    overlay_entry: dict[str, Any] | None = None
    assertion_entry: dict[str, Any] | None = None
    partial_draft: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "proposal_id": self.proposal_id,
            "finding_key": self.finding_key,
            "faction": self.faction,
            "catalogue": self.catalogue,
            "section_heading": self.section_heading,
            "source_url": self.source_url,
            "document_date": self.document_date,
            "change_type": self.change_type,
            "before_excerpt": self.before_excerpt,
            "after_excerpt": self.after_excerpt,
            "draft_kind": self.draft_kind,
            "status": self.status,
            "reason": self.reason,
            "overlay_entry": self.overlay_entry,
            "assertion_entry": self.assertion_entry,
        }
        if self.partial_draft is not None:
            out["partial_draft"] = self.partial_draft
        return out
