"""Mechanical proposal drafter for GW rules-update candidates (read-only; never mutates repo data)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools.errata_check.assertions import (
    CHECK_ABILITY_TEXT_CONTAINS,
    CHECK_ABILITY_TEXT_NOT_CONTAINS,
)
from tools.errata_check.config import IGNORED_CATALOGUE_FILES
from tools.gw_reconcile.matcher import (
    collect_catalogue_detachments,
    collect_catalogue_enhancements,
    normalize_name,
    pts_cost,
    size_children,
    tier_modifiers,
)
from tools.gw_reconcile.overlay import (
    KIND_ABILITY_TEXT_REPLACE,
    KIND_POINTS_SET,
)

from .config import catalogues_for_slug
from .models import ChangeCandidate, DraftProposal

_ABILITY_SUFFIX_RE = re.compile(
    r"\s*(?:\bdatasheet\s+ability\b|\bdetachment\s+rule\b|\bability\b|\brule\b)\s*$",
    re.IGNORECASE,
)

_FULL_REPLACE_PREFIX_RE = re.compile(
    r"^(?:replace(?:\s+(?:this\s+ability|the\s+text))?\s+with(?:\s+the\s+following)?|"
    r"change(?:\s+(?:this\s+ability|the\s+text))?\s+to(?:\s+read)?)\s*:\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)

_PARTIAL_EDIT_RE = re.compile(
    r"^(?:change|replace)\s+(?:the\s+)?(?:first|second|third|last|\d+(?:st|nd|rd|th))\s+"
    r"(?:sentence|paragraph|line|clause|word)",
    re.IGNORECASE,
)

_QUOTED_REPLACE_RE = re.compile(
    r"(?:replace|change)\s+['\"]([^'\"]{2,120})['\"]\s+(?:with|to)\s+['\"]([^'\"]{2,120})['\"]",
    re.IGNORECASE,
)

_DISTANCE_CHANGE_RE = re.compile(
    r"\bchange\s+(\d+\s*\"|\d+\s*\+|\d+\s*models?)\s+to\s+(\d+\s*\"|\d+\s*\+|\d+\s*models?)",
    re.IGNORECASE,
)

_REMOVE_PHRASE_RE = re.compile(
    r"\b(?:remove|delete)\s+(?:the\s+(?:phrase|text|words?|restriction)\s+)?['\"]([^'\"]{3,140})['\"]",
    re.IGNORECASE,
)

_ADD_PHRASE_RE = re.compile(
    r"\badd(?:\s+the\s+following(?:\s+(?:sentence|paragraph|text))?)?\s*:?\s*['\"]([^'\"]{3,160})['\"]",
    re.IGNORECASE,
)

_BAND_PTS_RE = re.compile(
    r"(?:^|[\n;|,])\s*(?:[-*]\s*)?(\d+)\s+models?\s*[:\-–—.\s]+(\d[\d,]*)\s*pts\b",
    re.IGNORECASE,
)

_SINGLE_PTS_RE = re.compile(
    r"(?:(?:change|set|update)\s+(?:points?\s+cost|cost|points?)\s+to|"
    r"(?:points?\s+cost|points?|cost)\s*[:\-–—]|"
    r"\b1\s+model\s*[:\-–—.\s]+)\s*(\d[\d,]*)\s*pts\b",
    re.IGNORECASE,
)

_SURCHARGE_RE = re.compile(
    r"(\d+)(?:st|nd|rd|th)\s*\+\s*(?:unit|copy|copies)\s*[:\-–—\s(]*\+\s*(\d[\d,]*)\s*(?:pts)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class IndexedAbility:
    """One ability/rule description found on a catalogue entry (read-only)."""

    name: str
    description: str
    source_kind: str  # "profile" | "inline-rule" | "shared-rule"


@dataclass(frozen=True)
class IndexedEntry:
    """One unit, detachment, or enhancement in a BSData JSON catalogue (read-only)."""

    catalogue: str
    name: str
    target_type: str  # "unit" | "detachment" | "enhancement"
    raw: dict[str, Any]
    abilities: tuple[IndexedAbility, ...]


def _extract_entry_abilities(entry: dict[str, Any], cat_obj: dict[str, Any]) -> tuple[IndexedAbility, ...]:
    """Extract abilities using the exact same lookup order as overlay.py:_apply_ability_text_replace."""
    out: list[IndexedAbility] = []
    seen_norm: set[str] = set()

    for prof in entry.get("profiles", []):
        if not isinstance(prof, dict):
            continue
        pname = str(prof.get("name", "")).strip()
        if not pname:
            continue
        desc = None
        for ch in prof.get("characteristics", []):
            if isinstance(ch, dict) and normalize_name(str(ch.get("name", ""))) in (
                "description",
                "descriptions",
            ):
                if isinstance(ch.get("$text"), str):
                    desc = ch["$text"]
                    break
        if desc is not None:
            norm = normalize_name(pname)
            if norm not in seen_norm:
                seen_norm.add(norm)
                out.append(IndexedAbility(name=pname, description=desc, source_kind="profile"))

    for rule in entry.get("rules", []):
        if isinstance(rule, dict) and isinstance(rule.get("name"), str) and isinstance(rule.get("description"), str):
            rname = rule["name"].strip()
            norm = normalize_name(rname)
            if rname and norm not in seen_norm:
                seen_norm.add(norm)
                out.append(IndexedAbility(name=rname, description=rule["description"], source_kind="inline-rule"))

    shared_by_id = {
        r["id"]: r
        for r in cat_obj.get("sharedRules", [])
        if isinstance(r, dict) and isinstance(r.get("id"), str)
    }
    for il in entry.get("infoLinks", []):
        if not isinstance(il, dict) or il.get("type") != "rule":
            continue
        sr = shared_by_id.get(str(il.get("targetId", "")))
        if sr is None or not isinstance(sr.get("description"), str):
            continue
        rname = str(il.get("name") or sr.get("name") or "").strip()
        norm = normalize_name(rname)
        if rname and norm not in seen_norm:
            seen_norm.add(norm)
            out.append(IndexedAbility(name=rname, description=sr["description"], source_kind="shared-rule"))

    return tuple(out)


class CatalogueIndex:
    """Read-only index of BSData catalogues for mechanical proposal drafting."""

    def __init__(self, entries_by_catalogue: dict[str, list[IndexedEntry]]) -> None:
        self.entries_by_catalogue = entries_by_catalogue

    @classmethod
    def from_directory(cls, catalogue_dir: Path | None) -> "CatalogueIndex":
        if catalogue_dir is None or not catalogue_dir.exists() or not catalogue_dir.is_dir():
            return cls({})
        by_cat: dict[str, list[IndexedEntry]] = {}
        for path in sorted(catalogue_dir.glob("*.json")):
            if path.name in IGNORED_CATALOGUE_FILES:
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict) or not isinstance(raw.get("catalogue"), dict):
                continue
            cat_obj = raw["catalogue"]
            items: list[IndexedEntry] = []

            for se in cat_obj.get("sharedSelectionEntries", []):
                if isinstance(se, dict) and se.get("type") in ("unit", "model"):
                    nm = str(se.get("name", "")).strip()
                    if nm:
                        items.append(
                            IndexedEntry(
                                catalogue=path.name,
                                name=nm,
                                target_type="unit",
                                raw=se,
                                abilities=_extract_entry_abilities(se, cat_obj),
                            )
                        )

            for det in collect_catalogue_detachments(cat_obj):
                nm = str(det.get("name", "")).strip()
                if nm:
                    items.append(
                        IndexedEntry(
                            catalogue=path.name,
                            name=nm,
                            target_type="detachment",
                            raw=det,
                            abilities=_extract_entry_abilities(det, cat_obj),
                        )
                    )

            for _det_grp, enh in collect_catalogue_enhancements(cat_obj):
                nm = str(enh.get("name", "")).strip()
                if nm:
                    items.append(
                        IndexedEntry(
                            catalogue=path.name,
                            name=nm,
                            target_type="enhancement",
                            raw=enh,
                            abilities=_extract_entry_abilities(enh, cat_obj),
                        )
                    )

            by_cat[path.name] = items
        return cls(by_cat)

    def entries_for_faction(self, faction: str) -> list[IndexedEntry]:
        """Return candidate entries for `faction` (mapped catalogues first; fallback to all in fixture dirs)."""
        mapped = [fn for fn in catalogues_for_slug(faction) if fn in self.entries_by_catalogue]
        if mapped:
            out: list[IndexedEntry] = []
            for fn in mapped:
                out.extend(self.entries_by_catalogue[fn])
            return out
        # Synthetic fixture directories may use arbitrary catalogue filenames not in CATALOGUE_SLUG_MAP
        out = []
        for fn in sorted(self.entries_by_catalogue):
            out.extend(self.entries_by_catalogue[fn])
        return out


def _phrase_in_text(needle: str, haystack: str) -> bool:
    """Word-boundary normalized substring check so short names don't falsely match longer words."""
    n = normalize_name(needle)
    h = normalize_name(haystack)
    if not n or not h:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", h))


def _match_ability_on_entry(entry: IndexedEntry, ability_hint: str) -> IndexedAbility | None:
    clean_hint = _ABILITY_SUFFIX_RE.sub("", ability_hint).strip()
    want = normalize_name(clean_hint)
    if not want:
        return None
    want_no_paren = normalize_name(re.sub(r"\s*\([^)]*\)\s*$", "", clean_hint))

    for ab in entry.abilities:
        an = normalize_name(ab.name)
        if an == want:
            return ab
    for ab in entry.abilities:
        an_no_paren = normalize_name(re.sub(r"\s*\([^)]*\)\s*$", "", ab.name))
        if want_no_paren and an_no_paren == want_no_paren:
            return ab
    return None


def _identify_target_and_ability(
    candidate: ChangeCandidate,
    index: CatalogueIndex,
) -> tuple[IndexedEntry | None, IndexedAbility | None, str]:
    """Identify (entry, ability_or_none, ability_hint) from candidate heading/text against loaded catalogues."""
    entries = index.entries_for_faction(candidate.faction)
    title = candidate.section_title or candidate.section_heading
    body = candidate.after_text or candidate.after_excerpt

    # 1. Try matching explicit unit/detachment/enhancement names in the section title (prefer longest match)
    matched_entries: list[IndexedEntry] = [
        e for e in entries if len(normalize_name(e.name)) >= 3 and _phrase_in_text(e.name, title)
    ]
    # Sort by name length descending, then unit > detachment > enhancement, then catalogue order
    type_rank = {"unit": 0, "detachment": 1, "enhancement": 2}
    matched_entries.sort(key=lambda e: (-len(normalize_name(e.name)), type_rank.get(e.target_type, 9), e.catalogue))

    # Deduplicate by (catalogue, name) while checking if multiple distinct units are listed in title
    distinct_top_names: list[IndexedEntry] = []
    seen_names: set[str] = set()
    for e in matched_entries:
        nn = normalize_name(e.name)
        # Skip shorter names that are substrings of an already-matched longer name (e.g. "Inquisitor" inside "Inquisitor Coteaz")
        if any(nn in prev for prev in seen_names):
            continue
        seen_names.add(nn)
        distinct_top_names.append(e)

    # Extract potential ability hint from title segments split by ',', ' - ', ' — ', ':'
    segments = [
        seg.strip()
        for seg in re.split(r"[,:|]|\s+[-–—]\s+", title)
        if seg.strip()
    ]
    ability_hint = ""
    if segments:
        last_seg = _ABILITY_SUFFIX_RE.sub("", segments[-1]).strip()
        if last_seg:
            ability_hint = last_seg

    # If exactly one distinct target entry is named in the title:
    if len(distinct_top_names) == 1:
        entry = distinct_top_names[0]
        # Try matching any segment of title against the entry's abilities
        for seg in reversed(segments):
            ab = _match_ability_on_entry(entry, seg)
            if ab is not None:
                return entry, ab, ab.name
        # Also check if body starts with "<Ability Name>:"
        m_lead = re.match(r"^([A-Za-z0-9'() \-]{3,60})\s*:\s+", body.strip())
        if m_lead:
            ab = _match_ability_on_entry(entry, m_lead.group(1))
            if ab is not None:
                return entry, ab, ab.name
        # Check if title mentions an ability even though it wasn't found on the entry (e.g. needs manual guard)
        if len(segments) >= 2 and normalize_name(ability_hint) != normalize_name(entry.name):
            return entry, None, ability_hint
        return entry, None, ""

    # 2. If NO entry name matched in title (e.g. "Unleash Wrath Ability"), search for a unique ability owner
    if not distinct_top_names and ability_hint:
        ab_hits: list[tuple[IndexedEntry, IndexedAbility]] = []
        for e in entries:
            ab = _match_ability_on_entry(e, ability_hint)
            if ab is not None:
                ab_hits.append((e, ab))
        # Deduplicate across library copies by normalized entry name
        unique_unit_names = {normalize_name(e.name) for e, _ in ab_hits}
        if len(unique_unit_names) == 1 and ab_hits:
            return ab_hits[0][0], ab_hits[0][1], ab_hits[0][1].name

    return None, None, ability_hint


def _strip_outer_quotes(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and ((s[0] == "'" and s[-1] == "'") or (s[0] == '"' and s[-1] == '"')):
        return s[1:-1].strip()
    return s


def _extract_replacement_text(body: str, ability_name: str) -> str | None:
    """Extract full replacement ability description text, or None if not a full replacement."""
    cleaned = body.strip()
    if not cleaned:
        return None
    if _PARTIAL_EDIT_RE.match(cleaned):
        return None

    m = _FULL_REPLACE_PREFIX_RE.match(cleaned)
    if m:
        rep = _strip_outer_quotes(m.group(1))
        # Reject short quoted token swaps like "Change '9\"' to '8\"'"
        if len(rep) >= 20:
            return rep
        return None

    # GW often states the full new text directly as "<Ability Name>: <full description>"
    if ability_name:
        ab_norm = normalize_name(ability_name)
        m_lead = re.match(r"^([^:\n]{2,80}):\s*(.+)$", cleaned, re.DOTALL)
        if m_lead:
            lead_norm = normalize_name(m_lead.group(1))
            ab_no_paren = normalize_name(re.sub(r"\s*\([^)]*\)\s*$", "", ability_name))
            if lead_norm in (ab_norm, ab_no_paren):
                rep = _strip_outer_quotes(m_lead.group(2))
                if len(rep) >= 20:
                    return rep

    return None


def derive_distinctive_guard(current_text: str, replacement_text: str) -> str | None:
    """Derive a distinctive substring present verbatim in `current_text` for ability-text-replace.

    Prefers a clause/phrase present in `current_text` and absent from `replacement_text`.
    Falls back to a distinctive clause of `current_text` if `current_text` is a substring
    of `replacement_text` (e.g. appended clarification), because overlay.py checks idempotency
    (`current_text == replacement_text`) before guard matching.
    Returns None if no safe, non-trivial guard can be derived from `current_text`.
    """
    if not current_text or len(current_text.strip()) < 8:
        return None

    # Split current_text into candidate clauses/sentences while preserving exact substrings
    raw_clauses = re.split(r"(?<=[.;:!?\n])\s+|,\s+", current_text.strip())
    clauses = [c.strip() for c in raw_clauses if c.strip() and c.strip() in current_text]

    def _trim_phrase(clause: str, max_len: int = 72) -> str:
        if len(clause) <= max_len:
            return clause
        cut = clause[:max_len]
        sp = cut.rfind(" ")
        if sp >= 16:
            cut = cut[:sp]
        return cut.strip()

    # Pass 1: Distinctive clause present in current_text and NOT in replacement_text
    for clause in clauses:
        cand = _trim_phrase(clause)
        if len(cand) >= 12 and cand in current_text and cand not in replacement_text:
            return cand

    # Pass 2: Shorter differing segment (e.g. "(excluding Monster units)")
    paren_hits = re.findall(r"\([^()]{6,60}\)", current_text)
    for ph in paren_hits:
        if ph in current_text and ph not in replacement_text:
            return ph

    # Pass 3: Find a differing word window between current_text and replacement_text
    cur_words = current_text.split()
    for win in (6, 5, 4, 3):
        if len(cur_words) < win:
            continue
        for i in range(len(cur_words) - win + 1):
            phrase = " ".join(cur_words[i : i + win])
            if len(phrase) >= 12 and phrase in current_text and phrase not in replacement_text:
                return phrase

    # Pass 4: If current_text is a prefix/substring of replacement_text (e.g. appended sentence),
    # use a distinctive verbatim clause from current_text itself.
    if current_text.strip() in replacement_text:
        for clause in clauses:
            cand = _trim_phrase(clause)
            if len(cand) >= 12 and cand in current_text:
                return cand
        trimmed = _trim_phrase(current_text.strip())
        if len(trimmed) >= 12 and trimmed in current_text:
            return trimmed

    return None


def _parse_points_from_text(text: str) -> dict[str, Any] | None:
    """Parse points-table values (base, optional bands, optional surcharges) from update text."""
    bands: dict[int, int] = {}
    for m in _BAND_PTS_RE.finditer(text):
        sz = int(m.group(1))
        pts = int(m.group(2).replace(",", ""))
        if sz >= 1 and pts >= 0:
            bands[sz] = pts

    surcharges: dict[int, int] = {}
    for m in _SURCHARGE_RE.finditer(text):
        copy_n = int(m.group(1))
        inc = int(m.group(2).replace(",", ""))
        if copy_n >= 2 and inc >= 0:
            surcharges[copy_n - 1] = inc

    if len(bands) >= 2:
        smallest = min(bands)
        spec: dict[str, Any] = {
            "base": bands[smallest],
            "bands": {str(sz): bands[sz] for sz in sorted(bands)},
        }
        if surcharges:
            spec["surcharges"] = [
                {"copiesBefore": cb, "increment": surcharges[cb]}
                for cb in sorted(surcharges)
            ]
        return spec

    if len(bands) == 1:
        sole_sz, sole_pts = next(iter(bands.items()))
        spec = {"base": sole_pts, "_single_band_size": sole_sz}
        if surcharges:
            spec["surcharges"] = [
                {"copiesBefore": cb, "increment": surcharges[cb]}
                for cb in sorted(surcharges)
            ]
        return spec

    m_single = _SINGLE_PTS_RE.search(text)
    if m_single:
        pts = int(m_single.group(1).replace(",", ""))
        spec = {"base": pts}
        if surcharges:
            spec["surcharges"] = [
                {"copiesBefore": cb, "increment": surcharges[cb]}
                for cb in sorted(surcharges)
            ]
        return spec

    return None


def _current_unit_points_spec(unit_raw: dict[str, Any]) -> dict[str, Any] | None:
    """Inspect a catalogue unit's current points structure for comparison."""
    bc = pts_cost(unit_raw)
    if bc is None or not isinstance(bc.get("value"), (int, float)):
        return None
    base = bc["value"]
    out: dict[str, Any] = {"base": base}
    children = size_children(unit_raw)
    if children:
        bands: dict[str, int | float] = {}
        for sz, child in sorted(children.items()):
            cc = pts_cost(child)
            if cc is not None and isinstance(cc.get("value"), (int, float)):
                bands[str(sz)] = base + cc["value"]
        if bands:
            out["bands"] = bands
    tiers = [(t, m.get("value")) for t, m in tier_modifiers(unit_raw) if t is not None and isinstance(m.get("value"), (int, float))]
    if tiers:
        out["surcharges"] = [
            {"copiesBefore": t, "increment": inc}
            for t, inc in sorted(tiers)
        ]
    return out


def _proposal_id(candidate: ChangeCandidate) -> str:
    digest = hashlib.sha256(candidate.finding_key.encode("utf-8")).hexdigest()[:10]
    return f"prop-{candidate.faction}-{digest}"


def _assertion_id(candidate: ChangeCandidate) -> str:
    digest = hashlib.sha256(candidate.finding_key.encode("utf-8")).hexdigest()[:10]
    return f"gw-draft-{candidate.faction}-{digest}"


def draft_proposal_for_candidate(
    candidate: ChangeCandidate,
    index: CatalogueIndex,
) -> DraftProposal:
    """Classify one ChangeCandidate and draft a schema-valid overlay/assertion proposal if mechanical."""
    pid = _proposal_id(candidate)
    source_str = f"{candidate.source_url} ({candidate.section_heading})"
    date_str = candidate.document_date or "unknown"

    # 0. PDF detect-only candidates always require manual review
    if candidate.source_type == "document-pdf":
        return DraftProposal(
            proposal_id=pid,
            finding_key=candidate.finding_key,
            faction=candidate.faction,
            catalogue=candidate.catalogue,
            section_heading=candidate.section_heading,
            source_url=candidate.source_url,
            document_date=candidate.document_date,
            change_type=candidate.change_type,
            before_excerpt=candidate.before_excerpt,
            after_excerpt=candidate.after_excerpt,
            draft_kind="manual-review",
            status="manual-review",
            reason="document changed — manual text review (PDFs are detect-only in v1)",
        )

    # Removed sections cannot be mechanically mapped to an overlay entry
    body = candidate.after_text or candidate.after_excerpt
    if candidate.change_type == "removed" or not body.strip():
        return DraftProposal(
            proposal_id=pid,
            finding_key=candidate.finding_key,
            faction=candidate.faction,
            catalogue=candidate.catalogue,
            section_heading=candidate.section_heading,
            source_url=candidate.source_url,
            document_date=candidate.document_date,
            change_type=candidate.change_type,
            before_excerpt=candidate.before_excerpt,
            after_excerpt=candidate.after_excerpt,
            draft_kind="manual-review",
            status="manual-review",
            reason="manual review — no mechanical draft (section removed or empty body)",
        )

    # FAQs are Q&A clarifications, not mechanical mutations
    if candidate.category.strip().lower() in ("faq", "faqs"):
        return DraftProposal(
            proposal_id=pid,
            finding_key=candidate.finding_key,
            faction=candidate.faction,
            catalogue=candidate.catalogue,
            section_heading=candidate.section_heading,
            source_url=candidate.source_url,
            document_date=candidate.document_date,
            change_type=candidate.change_type,
            before_excerpt=candidate.before_excerpt,
            after_excerpt=candidate.after_excerpt,
            draft_kind="manual-review",
            status="manual-review",
            reason="manual review — no mechanical draft (FAQ clarification)",
        )

    entry, ability, ability_hint = _identify_target_and_ability(candidate, index)

    # 1. Points-table change not already handled by reconciler -> points-set overlay entry
    if entry is not None and entry.target_type == "unit":
        parsed_pts = _parse_points_from_text(body)
        if parsed_pts is not None:
            single_sz = parsed_pts.pop("_single_band_size", None)
            cat_children = size_children(entry.raw)
            # Align bands schema with target unit's catalogue structure (required by overlay.py)
            pts_payload: dict[str, Any] | None = None
            if cat_children:
                if "bands" in parsed_pts and set(int(k) for k in parsed_pts["bands"]) == set(cat_children.keys()):
                    pts_payload = parsed_pts
                elif single_sz is not None and set(cat_children.keys()) == {single_sz}:
                    pts_payload = {
                        "base": parsed_pts["base"],
                        "bands": {str(single_sz): parsed_pts["base"]},
                    }
                    if "surcharges" in parsed_pts:
                        pts_payload["surcharges"] = parsed_pts["surcharges"]
            else:
                if "bands" not in parsed_pts:
                    pts_payload = parsed_pts

            if pts_payload is not None:
                cur_pts = _current_unit_points_spec(entry.raw)
                if cur_pts == pts_payload:
                    return DraftProposal(
                        proposal_id=pid,
                        finding_key=candidate.finding_key,
                        faction=candidate.faction,
                        catalogue=entry.catalogue,
                        section_heading=candidate.section_heading,
                        source_url=candidate.source_url,
                        document_date=candidate.document_date,
                        change_type=candidate.change_type,
                        before_excerpt=candidate.before_excerpt,
                        after_excerpt=candidate.after_excerpt,
                        draft_kind="manual-review",
                        status="manual-review",
                        reason="manual review — points already match current catalogue (handled by reconciler)",
                    )
                overlay_entry: dict[str, Any] = {
                    "kind": KIND_POINTS_SET,
                    "catalogue": entry.catalogue,
                    "entry": entry.name,
                    "points": pts_payload,
                    "source": source_str,
                    "date": date_str,
                    "note": f"Draft from GW rules update: {candidate.section_heading}",
                }
                return DraftProposal(
                    proposal_id=pid,
                    finding_key=candidate.finding_key,
                    faction=candidate.faction,
                    catalogue=entry.catalogue,
                    section_heading=candidate.section_heading,
                    source_url=candidate.source_url,
                    document_date=candidate.document_date,
                    change_type=candidate.change_type,
                    before_excerpt=candidate.before_excerpt,
                    after_excerpt=candidate.after_excerpt,
                    draft_kind=f"overlay:{KIND_POINTS_SET}",
                    status="ready",
                    reason=f"Points-table change for {entry.name!r} differs from current catalogue {entry.catalogue!r}",
                    overlay_entry=overlay_entry,
                )

    # 2. Text replacement naming an identifiable datasheet ability -> guarded ability-text-replace
    ab_name_for_parse = ability.name if ability is not None else ability_hint
    replacement = _extract_replacement_text(body, ab_name_for_parse)
    if entry is not None and replacement is not None and (ability is not None or ability_hint):
        target_ab_name = ability.name if ability is not None else ability_hint
        if ability is not None and ability.description == replacement:
            return DraftProposal(
                proposal_id=pid,
                finding_key=candidate.finding_key,
                faction=candidate.faction,
                catalogue=entry.catalogue,
                section_heading=candidate.section_heading,
                source_url=candidate.source_url,
                document_date=candidate.document_date,
                change_type=candidate.change_type,
                before_excerpt=candidate.before_excerpt,
                after_excerpt=candidate.after_excerpt,
                draft_kind="manual-review",
                status="manual-review",
                reason=f"manual review — ability {target_ab_name!r} on {entry.name!r} already matches replacement text",
            )

        guard = (
            derive_distinctive_guard(ability.description, replacement)
            if ability is not None
            else None
        )
        if guard is None:
            partial = {
                "kind": KIND_ABILITY_TEXT_REPLACE,
                "catalogue": entry.catalogue,
                "entry": entry.name,
                "ability": target_ab_name,
                "guard": None,
                "value": replacement,
                "source": source_str,
                "date": date_str,
                "note": f"Draft from GW rules update (needs manual guard): {candidate.section_heading}",
            }
            return DraftProposal(
                proposal_id=pid,
                finding_key=candidate.finding_key,
                faction=candidate.faction,
                catalogue=entry.catalogue,
                section_heading=candidate.section_heading,
                source_url=candidate.source_url,
                document_date=candidate.document_date,
                change_type=candidate.change_type,
                before_excerpt=candidate.before_excerpt,
                after_excerpt=candidate.after_excerpt,
                draft_kind=f"overlay:{KIND_ABILITY_TEXT_REPLACE}",
                status="needs-manual-guard",
                reason=(
                    f"needs manual guard — could not derive a distinctive guard substring "
                    f"for ability {target_ab_name!r} on {entry.name!r} from current catalogue data"
                ),
                overlay_entry=None,
                partial_draft=partial,
            )

        overlay_entry = {
            "kind": KIND_ABILITY_TEXT_REPLACE,
            "catalogue": entry.catalogue,
            "entry": entry.name,
            "ability": target_ab_name,
            "guard": guard,
            "value": replacement,
            "source": source_str,
            "date": date_str,
            "note": f"Draft from GW rules update: {candidate.section_heading}",
        }
        return DraftProposal(
            proposal_id=pid,
            finding_key=candidate.finding_key,
            faction=candidate.faction,
            catalogue=entry.catalogue,
            section_heading=candidate.section_heading,
            source_url=candidate.source_url,
            document_date=candidate.document_date,
            change_type=candidate.change_type,
            before_excerpt=candidate.before_excerpt,
            after_excerpt=candidate.after_excerpt,
            draft_kind=f"overlay:{KIND_ABILITY_TEXT_REPLACE}",
            status="ready",
            reason=(
                f"Guarded ability text replacement for {entry.name!r} / {target_ab_name!r} "
                f"(guard derived verbatim from current catalogue text)"
            ),
            overlay_entry=overlay_entry,
        )

    # 3. Mechanical checker assertion (ability-text-contains / ability-text-not-contains)
    if entry is not None:
        ab_target = ability.name if ability is not None else (ability_hint or "*")

        m_rem = _REMOVE_PHRASE_RE.search(body)
        if m_rem:
            forbidden = m_rem.group(1).strip()
            assertion_entry: dict[str, Any] = {
                "id": _assertion_id(candidate),
                "catalogue": entry.catalogue,
                "target": entry.name,
                "targetType": entry.target_type,
                "check": CHECK_ABILITY_TEXT_NOT_CONTAINS,
                "ability": ab_target,
                "expected": forbidden,
                "source": source_str,
                "date": date_str,
                "note": f"Draft from GW rules update: {candidate.section_heading}",
            }
            return DraftProposal(
                proposal_id=pid,
                finding_key=candidate.finding_key,
                faction=candidate.faction,
                catalogue=entry.catalogue,
                section_heading=candidate.section_heading,
                source_url=candidate.source_url,
                document_date=candidate.document_date,
                change_type=candidate.change_type,
                before_excerpt=candidate.before_excerpt,
                after_excerpt=candidate.after_excerpt,
                draft_kind=f"assertion:{CHECK_ABILITY_TEXT_NOT_CONTAINS}",
                status="ready",
                reason=f"Draft assertion verifying removed phrase {forbidden!r} is absent on {entry.name!r}",
                assertion_entry=assertion_entry,
            )

        m_qrep = _QUOTED_REPLACE_RE.search(body)
        m_dist = _DISTANCE_CHANGE_RE.search(body) if not m_qrep else None
        m_add = _ADD_PHRASE_RE.search(body) if (not m_qrep and not m_dist) else None

        expected_contains: str | None = None
        if m_qrep:
            expected_contains = m_qrep.group(2).strip()
        elif m_dist:
            expected_contains = m_dist.group(2).strip()
        elif m_add:
            expected_contains = m_add.group(1).strip()

        if expected_contains:
            assertion_entry = {
                "id": _assertion_id(candidate),
                "catalogue": entry.catalogue,
                "target": entry.name,
                "targetType": entry.target_type,
                "check": CHECK_ABILITY_TEXT_CONTAINS,
                "ability": ab_target,
                "expected": expected_contains,
                "source": source_str,
                "date": date_str,
                "note": f"Draft from GW rules update: {candidate.section_heading}",
            }
            return DraftProposal(
                proposal_id=pid,
                finding_key=candidate.finding_key,
                faction=candidate.faction,
                catalogue=entry.catalogue,
                section_heading=candidate.section_heading,
                source_url=candidate.source_url,
                document_date=candidate.document_date,
                change_type=candidate.change_type,
                before_excerpt=candidate.before_excerpt,
                after_excerpt=candidate.after_excerpt,
                draft_kind=f"assertion:{CHECK_ABILITY_TEXT_CONTAINS}",
                status="ready",
                reason=f"Draft assertion verifying updated phrase {expected_contains!r} is present on {entry.name!r}",
                assertion_entry=assertion_entry,
            )

    # 4. Fallback: unmappable change -> manual review
    return DraftProposal(
        proposal_id=pid,
        finding_key=candidate.finding_key,
        faction=candidate.faction,
        catalogue=candidate.catalogue,
        section_heading=candidate.section_heading,
        source_url=candidate.source_url,
        document_date=candidate.document_date,
        change_type=candidate.change_type,
        before_excerpt=candidate.before_excerpt,
        after_excerpt=candidate.after_excerpt,
        draft_kind="manual-review",
        status="manual-review",
        reason="manual review — no mechanical draft",
    )


def draft_proposals(
    candidates: list[ChangeCandidate],
    *,
    catalogue_dir: Path | None = None,
) -> list[DraftProposal]:
    """Draft human-reviewable proposals for all GW rules ChangeCandidates (strictly read-only)."""
    index = CatalogueIndex.from_directory(catalogue_dir)
    return [draft_proposal_for_candidate(c, index) for c in sorted(candidates, key=lambda x: x.sort_key())]
