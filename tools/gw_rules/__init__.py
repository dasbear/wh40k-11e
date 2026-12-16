"""GW rules-updates watcher, snapshot differ, and human-review proposal drafter."""

from __future__ import annotations

from .config import (
    DEFAULT_DOCUMENTS_REGISTRY,
    DEFAULT_SNAPSHOTS_DIR,
    FACTION_SLUGS,
    PDF_TEXT_EXTRACTION_MODE,
    PDF_TEXT_EXTRACTION_NOTE,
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
from .drafter import CatalogueIndex, derive_distinctive_guard, draft_proposal_for_candidate, draft_proposals
from .models import (
    ChangeCandidate,
    DocumentRecord,
    DraftProposal,
    FactionSnapshot,
    GWRulesConfigError,
    GWRulesParseError,
    RulesSection,
    SourceWarning,
    WatchDiffResult,
)
from .parser import parse_faction_updates_html
from .reporter import (
    DIFF_JSON_FILENAME,
    DIFF_MD_FILENAME,
    PROPOSALS_JSON_FILENAME,
    PROPOSALS_MD_FILENAME,
    format_watch_stdout_summary,
    proposals_to_dict,
    render_diff_markdown,
    render_proposals_markdown,
    write_watch_reports,
)
from .watcher import run_watch

__all__ = [
    "CatalogueIndex",
    "ChangeCandidate",
    "DEFAULT_DOCUMENTS_REGISTRY",
    "DEFAULT_SNAPSHOTS_DIR",
    "DIFF_JSON_FILENAME",
    "DIFF_MD_FILENAME",
    "DocumentRecord",
    "DraftProposal",
    "FACTION_SLUGS",
    "FactionSnapshot",
    "GWRulesConfigError",
    "GWRulesParseError",
    "PDF_TEXT_EXTRACTION_MODE",
    "PDF_TEXT_EXTRACTION_NOTE",
    "PROPOSALS_JSON_FILENAME",
    "PROPOSALS_MD_FILENAME",
    "RulesSection",
    "SLUG_TO_PRIMARY_CATALOGUE",
    "SourceWarning",
    "WatchDiffResult",
    "derive_distinctive_guard",
    "diff_document_registries",
    "diff_faction_snapshots",
    "draft_proposal_for_candidate",
    "draft_proposals",
    "format_watch_stdout_summary",
    "load_documents_registry",
    "load_faction_snapshot",
    "parse_faction_updates_html",
    "proposals_to_dict",
    "render_diff_markdown",
    "render_proposals_markdown",
    "run_watch",
    "save_documents_registry",
    "save_faction_snapshot",
    "write_watch_reports",
]
