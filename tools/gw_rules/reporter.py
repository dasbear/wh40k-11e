"""Diff and proposal artifact writers (JSON + Markdown) for tools/gw_rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import PDF_TEXT_EXTRACTION_MODE, PDF_TEXT_EXTRACTION_NOTE
from .models import DraftProposal, WatchDiffResult

DIFF_JSON_FILENAME = "gw-rules-diff.json"
DIFF_MD_FILENAME = "gw-rules-diff.md"
PROPOSALS_JSON_FILENAME = "gw-proposals.json"
PROPOSALS_MD_FILENAME = "gw-proposals.md"


def proposals_to_dict(proposals: list[DraftProposal]) -> dict[str, Any]:
    """Serialize drafted proposals to deterministic JSON dict."""
    overlay_drafts = sum(1 for p in proposals if p.overlay_entry is not None)
    assertion_drafts = sum(1 for p in proposals if p.assertion_entry is not None)
    needs_manual_guard = sum(1 for p in proposals if p.status == "needs-manual-guard")
    manual_review = sum(1 for p in proposals if p.status == "manual-review")

    return {
        "schemaVersion": 1,
        "pdf_text_mode": PDF_TEXT_EXTRACTION_MODE,
        "pdf_text_note": PDF_TEXT_EXTRACTION_NOTE,
        "summary": {
            "total_candidates": len(proposals),
            "overlay_drafts": overlay_drafts,
            "assertion_drafts": assertion_drafts,
            "needs_manual_guard": needs_manual_guard,
            "manual_review": manual_review,
        },
        "proposals": [p.to_dict() for p in proposals],
    }


def render_diff_markdown(result: WatchDiffResult) -> str:
    """Render a concise Markdown summary of GW rules snapshot + document diffs."""
    lines: list[str] = [
        "# GW Rules Watch & Diff Report",
        "",
        f"- **Factions watched:** {result.factions_watched} "
        f"({result.factions_succeeded} ok, {result.factions_failed} failed)",
        f"- **Factions seeded (first run):** {len(result.factions_seeded)}",
        f"- **Factions with changes:** {len(result.factions_changed)}",
        f"- **Documents tracked:** {result.documents_tracked} "
        f"(seeded={result.documents_seeded}, changed={result.documents_changed})",
        f"- **PDF text extraction mode:** `{result.pdf_text_mode}`",
        f"- **Candidate findings:** {len(result.candidates)}",
        f"- **Source warnings:** {len(result.source_warnings)}",
        f"- **Snapshots updated on disk:** `{result.snapshots_updated}`",
        "",
    ]

    if result.source_warnings:
        lines.append(f"## Source Warnings ({len(result.source_warnings)})")
        lines.append("")
        lines.append("| Faction | Type | Target | Error |")
        lines.append("| --- | --- | --- | --- |")
        for w in sorted(result.source_warnings, key=lambda x: x.sort_key()):
            err = w.error.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{w.faction}` | `{w.source_type}` | {w.target} | {err} |")
        lines.append("")

    lines.append(f"## Candidate Changes ({len(result.candidates)})")
    lines.append("")
    if not result.candidates:
        if result.factions_seeded or result.documents_seeded:
            lines.append("Snapshots seeded; zero candidate changes.")
        else:
            lines.append("No GW rules changes detected against committed snapshots.")
        lines.append("")
    else:
        lines.append("| Faction | Change | Source Type | Date | Section Heading | Note |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for c in sorted(result.candidates, key=lambda x: x.sort_key()):
            heading = c.section_heading.replace("|", "\\|")
            note = c.note.replace("|", "\\|")
            lines.append(
                f"| `{c.faction}` | `{c.change_type}` | `{c.source_type}` | "
                f"{c.document_date or '-'} | {heading} | {note} |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_proposals_markdown(proposals: list[DraftProposal]) -> str:
    """Render an item-by-item human approval Markdown document for drafted proposals."""
    data = proposals_to_dict(proposals)
    summary = data["summary"]
    lines: list[str] = [
        "# GW Rules Update Proposals (For Human Approval)",
        "",
        "> **Drafts only:** Nothing in `tools/gw_rules` modifies `overlay.json`, `assertions/`, "
        "or catalogue files. Review and approve item-by-item below.",
        "",
        f"- **Total candidates:** {summary['total_candidates']}",
        f"- **Ready overlay drafts:** {summary['overlay_drafts']}",
        f"- **Ready assertion drafts:** {summary['assertion_drafts']}",
        f"- **Needs manual guard:** {summary['needs_manual_guard']}",
        f"- **Manual review (no mechanical draft):** {summary['manual_review']}",
        f"- **PDF mode:** `{PDF_TEXT_EXTRACTION_MODE}`",
        "",
    ]

    if not proposals:
        lines.append("No proposals drafted — zero GW rules change candidates.")
        lines.append("")
        return "\n".join(lines)

    for idx, p in enumerate(proposals, start=1):
        lines.append(f"## {idx}. [{p.status}] `{p.faction}` — {p.section_heading}")
        lines.append("")
        lines.append(f"- [ ] Approve `{p.proposal_id}` (`{p.draft_kind}`)")
        lines.append(f"- **Finding key:** `{p.finding_key}`")
        lines.append(f"- **Catalogue:** `{p.catalogue}`")
        lines.append(f"- **Change type:** `{p.change_type}` | **Document date:** `{p.document_date or 'unknown'}`")
        lines.append(f"- **Source URL:** {p.source_url}")
        lines.append(f"- **Assessment:** {p.reason}")
        if p.before_excerpt:
            lines.append(f"- **Before excerpt:** {p.before_excerpt}")
        if p.after_excerpt:
            lines.append(f"- **After excerpt:** {p.after_excerpt}")
        lines.append("")

        if p.overlay_entry is not None:
            lines.append("Proposed `tools/gw_reconcile/overlay.json` entry:")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(p.overlay_entry, indent=2, ensure_ascii=False))
            lines.append("```")
            lines.append("")
        elif p.assertion_entry is not None:
            lines.append(f"Proposed `tools/errata_check/assertions/{p.faction}.json` assertion:")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(p.assertion_entry, indent=2, ensure_ascii=False))
            lines.append("```")
            lines.append("")
        elif p.partial_draft is not None:
            lines.append("Incomplete overlay draft (**needs manual guard** before applying):")
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(p.partial_draft, indent=2, ensure_ascii=False))
            lines.append("```")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_watch_reports(
    result: WatchDiffResult,
    proposals: list[DraftProposal],
    report_dir: Path,
) -> dict[str, Path]:
    """Write diff and proposal artifacts (JSON + Markdown) into `report_dir`."""
    report_dir.mkdir(parents=True, exist_ok=True)
    diff_json = report_dir / DIFF_JSON_FILENAME
    diff_md = report_dir / DIFF_MD_FILENAME
    prop_json = report_dir / PROPOSALS_JSON_FILENAME
    prop_md = report_dir / PROPOSALS_MD_FILENAME

    diff_json.write_text(
        json.dumps(result.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    diff_md.write_text(render_diff_markdown(result), encoding="utf-8")
    prop_json.write_text(
        json.dumps(proposals_to_dict(proposals), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    prop_md.write_text(render_proposals_markdown(proposals), encoding="utf-8")

    return {
        "diff_json": diff_json,
        "diff_md": diff_md,
        "proposals_json": prop_json,
        "proposals_md": prop_md,
    }


def format_watch_stdout_summary(
    result: WatchDiffResult, proposals: list[DraftProposal]
) -> str:
    """Format concise stdout summary for CLI and CI logs."""
    p_sum = proposals_to_dict(proposals)["summary"]
    lines = [
        "GW Rules Watch Summary:",
        f"  Factions watched         : {result.factions_watched} "
        f"({result.factions_succeeded} ok, {result.factions_failed} failed)",
        f"  Factions seeded / changed: {len(result.factions_seeded)} seeded, {len(result.factions_changed)} changed",
        f"  Documents tracked        : {result.documents_tracked} "
        f"(seeded={result.documents_seeded}, changed={result.documents_changed}, pdf_mode={result.pdf_text_mode})",
        f"  Candidates / warnings    : {len(result.candidates)} candidate(s), {len(result.source_warnings)} source warning(s)",
        f"  Proposals drafted        : {p_sum['overlay_drafts']} overlay, {p_sum['assertion_drafts']} assertion, "
        f"{p_sum['needs_manual_guard']} needs-manual-guard, {p_sum['manual_review']} manual-review",
    ]
    if result.source_warnings:
        lines.append("  Source warnings:")
        for w in sorted(result.source_warnings, key=lambda x: x.sort_key()):
            lines.append(f"    - [{w.faction}] {w.message}")
    return "\n".join(lines)
