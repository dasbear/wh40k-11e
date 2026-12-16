"""Catalogue corpus loading, optional in-memory overlay, and BSData JSON extractors."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.gw_reconcile.matcher import (
    collect_catalogue_detachments,
    normalize_name,
    pts_cost,
    tier_modifiers,
)
from tools.gw_reconcile.overlay import (
    OverlayConfigError,
    OverlayOutcome,
    apply_overlay_entry,
    load_gs_categories,
    load_overlay,
)
from tools.wahapedia_sync.config import CATALOGUE_SPECS

from .config import CHECK_INPUT_INTEGRITY, IGNORED_CATALOGUE_FILES
from .models import Finding

SIZE_NAME_RE = re.compile(r"^(\d+)\s+models?$", re.IGNORECASE)
RANGE_SIZE_RE = re.compile(r"^(\d+)\s*[-–]\s*(\d+)\s+models?$", re.IGNORECASE)
LEADER_BULLET_RE = re.compile(r"^\s*[-•*■▪]\s*(.+?)\s*$")
WHITESPACE_RE = re.compile(r"\s+")

_TEXT_TRANS = str.maketrans(
    {
        "\u2019": "'",
        "\u2018": "'",
        "\u02bc": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
        "\u00a0": " ",
    }
)


def normalize_text(text: str) -> str:
    """Normalize punctuation, unicode dashes/quotes, and whitespace for text matching."""
    return WHITESPACE_RE.sub(" ", text.translate(_TEXT_TRANS)).strip()


@dataclass
class LoadedCatalogue:
    filename: str
    data: dict[str, Any]
    catalogue: dict[str, Any]
    catalogue_id: str
    name: str
    library: bool
    faction_ids: tuple[str, ...] = ()
    sm_chapter: str | None = None
    linked_catalogue_ids: tuple[str, ...] = ()


@dataclass
class LoadedCorpus:
    catalogue_dir: Path
    catalogues: dict[str, LoadedCatalogue] = field(default_factory=dict)
    by_id: dict[str, LoadedCatalogue] = field(default_factory=dict)
    game_system_rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    load_findings: list[Finding] = field(default_factory=list)
    overlay_outcomes: list[OverlayOutcome] = field(default_factory=list)
    overlay_applied_in_memory: bool = False

    def playable_catalogues(self) -> list[LoadedCatalogue]:
        return [
            self.catalogues[fn]
            for fn in sorted(self.catalogues)
            if not self.catalogues[fn].library
        ]

    def library_catalogues(self) -> list[LoadedCatalogue]:
        return [
            self.catalogues[fn]
            for fn in sorted(self.catalogues)
            if self.catalogues[fn].library
        ]

    def all_catalogues(self) -> list[LoadedCatalogue]:
        return [self.catalogues[fn] for fn in sorted(self.catalogues)]

    def linked_catalogues(self, cat: LoadedCatalogue) -> list[LoadedCatalogue]:
        out: list[LoadedCatalogue] = []
        for tid in cat.linked_catalogue_ids:
            linked = self.by_id.get(tid)
            if linked is not None:
                out.append(linked)
        return out


def _load_game_system_rules(catalogue_dir: Path) -> dict[str, dict[str, Any]]:
    gs_path = catalogue_dir / "Warhammer 40,000.json"
    if not gs_path.exists():
        return {}
    try:
        raw = json.loads(gs_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    gs = raw.get("gameSystem") if isinstance(raw, dict) else None
    if not isinstance(gs, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for rule in gs.get("sharedRules", []):
        if isinstance(rule, dict) and isinstance(rule.get("id"), str):
            out[rule["id"]] = rule
    return out


def load_corpus(
    catalogue_dir: Path,
    *,
    apply_overlay: bool = False,
    overlay_path: Path | None = None,
    ignored_files: frozenset[str] = IGNORED_CATALOGUE_FILES,
) -> LoadedCorpus:
    """Load all BSData catalogues in `catalogue_dir` strictly without silent skips."""
    catalogue_dir = catalogue_dir.resolve()
    corpus = LoadedCorpus(
        catalogue_dir=catalogue_dir,
        game_system_rules=_load_game_system_rules(catalogue_dir),
        overlay_applied_in_memory=apply_overlay,
    )

    if not catalogue_dir.exists() or not catalogue_dir.is_dir():
        corpus.load_findings.append(
            Finding(
                key=f"{CHECK_INPUT_INTEGRITY}::(corpus)::missing-catalogue-dir",
                check=CHECK_INPUT_INTEGRITY,
                severity="error",
                catalogue="(corpus)",
                target=str(catalogue_dir),
                message=f"Catalogue directory does not exist: {catalogue_dir}",
            )
        )
        return corpus

    spec_by_fn = {s.filename: s for s in CATALOGUE_SPECS}
    exclude_resolved = {overlay_path.resolve()} if overlay_path is not None else set()

    json_files = sorted(catalogue_dir.glob("*.json"))
    for p in json_files:
        if not p.is_file() or p.name.startswith(".") or p.name in ignored_files:
            continue
        if p.resolve() in exclude_resolved:
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            corpus.load_findings.append(
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::{p.name}::invalid-json",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue=p.name,
                    target=p.name,
                    message=f"Malformed JSON in catalogue file: {exc}",
                )
            )
            continue

        if not isinstance(raw, dict) or not isinstance(raw.get("catalogue"), dict):
            corpus.load_findings.append(
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::{p.name}::missing-catalogue-root",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue=p.name,
                    target=p.name,
                    message="JSON file missing top-level 'catalogue' object",
                )
            )
            continue

        cat_obj = raw["catalogue"]
        spec = spec_by_fn.get(p.name)
        cid = str(cat_obj.get("id", ""))
        linked_ids = tuple(
            str(cl["targetId"])
            for cl in cat_obj.get("catalogueLinks", [])
            if isinstance(cl, dict) and isinstance(cl.get("targetId"), str)
        )
        loaded = LoadedCatalogue(
            filename=p.name,
            data=raw,
            catalogue=cat_obj,
            catalogue_id=cid,
            name=str(cat_obj.get("name", p.name)),
            library=bool(cat_obj.get("library", spec.library if spec else False)),
            faction_ids=spec.faction_ids if spec else (),
            sm_chapter=spec.sm_chapter if spec else None,
            linked_catalogue_ids=linked_ids,
        )
        corpus.catalogues[p.name] = loaded
        if cid:
            corpus.by_id[cid] = loaded

    if not corpus.catalogues:
        corpus.load_findings.append(
            Finding(
                key=f"{CHECK_INPUT_INTEGRITY}::(corpus)::no-catalogues-found",
                check=CHECK_INPUT_INTEGRITY,
                severity="error",
                catalogue="(corpus)",
                target=str(catalogue_dir),
                message=f"No BSData catalogue files found in {catalogue_dir}",
            )
        )
        return corpus

    if apply_overlay:
        if overlay_path is None:
            corpus.load_findings.append(
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(overlay)::missing-overlay-path",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(overlay)",
                    target="overlay.json",
                    message="--apply-overlay requested without an overlay path",
                )
            )
            return corpus
        try:
            entries = load_overlay(overlay_path)
        except OverlayConfigError as exc:
            corpus.load_findings.append(
                Finding(
                    key=f"{CHECK_INPUT_INTEGRITY}::(overlay)::invalid-overlay",
                    check=CHECK_INPUT_INTEGRITY,
                    severity="error",
                    catalogue="(overlay)",
                    target=str(overlay_path),
                    message=f"Failed to load overlay: {exc}",
                )
            )
            return corpus

        gs_categories = load_gs_categories(catalogue_dir)
        for ov in entries:
            target_cat = corpus.catalogues.get(ov.catalogue)
            if target_cat is None:
                corpus.load_findings.append(
                    Finding(
                        key=f"{CHECK_INPUT_INTEGRITY}::{ov.catalogue}::overlay-missing-catalogue",
                        check=CHECK_INPUT_INTEGRITY,
                        severity="error",
                        catalogue=ov.catalogue,
                        target=ov.entry,
                        message=f"Overlay target catalogue {ov.catalogue!r} not found in {catalogue_dir}",
                    )
                )
                continue
            # Mutate in-memory copy only (never written to disk).
            outcome, _changed = apply_overlay_entry(
                ov, target_cat.data, gs_categories=gs_categories
            )
            corpus.overlay_outcomes.append(outcome)

    return corpus


# ---------------------------------------------------------------------------
# BSData catalogue extraction helpers
# ---------------------------------------------------------------------------


def iter_units(catalogue: dict[str, Any]) -> list[dict[str, Any]]:
    """Return all top-level unit/model sharedSelectionEntries (with or without pts)."""
    return [
        se
        for se in catalogue.get("sharedSelectionEntries", [])
        if isinstance(se, dict) and se.get("type") in ("unit", "model")
    ]


def collect_all_enhancements(catalogue: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return all (detachment_group_name, enhancement_entry) pairs, with or without pts."""
    out: list[tuple[str, dict[str, Any]]] = []
    for seg in catalogue.get("sharedSelectionEntryGroups", []):
        if not isinstance(seg, dict):
            continue
        if normalize_name(str(seg.get("name", ""))) != "enhancements":
            continue
        for sub in seg.get("selectionEntryGroups", []):
            if not isinstance(sub, dict):
                continue
            det_group_name = str(sub.get("name", ""))
            for entry in sub.get("selectionEntries", []):
                if isinstance(entry, dict):
                    out.append((det_group_name, entry))
        for entry in seg.get("selectionEntries", []):
            if isinstance(entry, dict):
                out.append(("", entry))
    return out


def extract_eligible_enh_ids(unit: dict[str, Any]) -> list[str]:
    """Parse ELIGIBLE_ENH:... IDs from a unit's comment field."""
    comment = unit.get("comment")
    if not isinstance(comment, str) or "ELIGIBLE_ENH:" not in comment:
        return []
    ids: list[str] = []
    for line in comment.splitlines():
        if line.startswith("ELIGIBLE_ENH:"):
            raw = line.split(":", 1)[1]
            for tok in raw.split(","):
                tok = tok.strip()
                if tok:
                    ids.append(tok)
    return ids


def has_enhancements_link_or_group(unit: dict[str, Any], catalogue: dict[str, Any]) -> bool:
    """Return True if a unit carries an Enhancements entryLink or inline Enhancements group."""
    enh_group_ids = {
        seg["id"]
        for seg in catalogue.get("sharedSelectionEntryGroups", [])
        if isinstance(seg, dict)
        and normalize_name(str(seg.get("name", ""))) == "enhancements"
        and isinstance(seg.get("id"), str)
    }
    for el in unit.get("entryLinks", []):
        if not isinstance(el, dict):
            continue
        if normalize_name(str(el.get("name", ""))) == "enhancements":
            return True
        tid = el.get("targetId")
        if isinstance(tid, str) and tid in enh_group_ids:
            return True
    for seg in unit.get("selectionEntryGroups", []):
        if isinstance(seg, dict) and normalize_name(str(seg.get("name", ""))) == "enhancements":
            return True
    return False


def collect_size_options(unit: dict[str, Any]) -> list[tuple[str, int | None, dict[str, Any]]]:
    """Collect all size-band option nodes on a unit, INCLUDING ones missing a pts cost.

    Returns list of (display_label, parsed_int_size_or_none, entry_dict).
    """
    found: list[tuple[str, int | None, dict[str, Any]]] = []
    seen_ids: set[int] = set()

    def _add(node: dict[str, Any]) -> None:
        oid = id(node)
        if oid in seen_ids:
            return
        seen_ids.add(oid)
        nm = str(node.get("name") or "").strip()
        m = SIZE_NAME_RE.match(nm)
        parsed = int(m.group(1)) if m else None
        found.append((nm, parsed, node))

    def _walk(node: Any, is_root: bool = False) -> None:
        if isinstance(node, dict):
            if not is_root and node.get("type") in ("unit", "model") and pts_cost(node):
                return
            nm = str(node.get("name") or "").strip()
            is_size_group = (
                "selectionEntries" in node
                and normalize_name(nm) == "unit size"
            )
            if is_size_group:
                for child in node.get("selectionEntries", []):
                    if isinstance(child, dict):
                        _add(child)
                return
            if not is_root and (SIZE_NAME_RE.match(nm) or RANGE_SIZE_RE.match(nm)):
                if node.get("type") in ("upgrade", "model", "unit"):
                    _add(node)

            for v in node.values():
                _walk(v, is_root=False)
        elif isinstance(node, list):
            for item in node:
                _walk(item, is_root=False)

    _walk(unit, is_root=True)
    return found


def unit_pricing_signature(unit: dict[str, Any]) -> dict[str, Any]:
    """Return normalized pricing signature (base, bands, surcharges) for comparison."""
    bc = pts_cost(unit)
    base = bc.get("value") if bc is not None else None
    bands: dict[str, int | float | None] = {}
    for label, parsed_sz, child in collect_size_options(unit):
        key = str(parsed_sz) if parsed_sz is not None else normalize_name(label)
        cc = pts_cost(child)
        if cc is None or base is None:
            bands[key] = None
        else:
            delta = cc.get("value")
            bands[key] = (base + delta) if isinstance(delta, (int, float)) else None
    tiers = [
        {"copiesBefore": thresh, "increment": mod.get("value")}
        for thresh, mod in tier_modifiers(unit)
    ]
    return {
        "base": base,
        "bands": dict(sorted(bands.items(), key=lambda kv: (not kv[0].isdigit(), int(kv[0]) if kv[0].isdigit() else 0, kv[0]))),
        "surcharges": tiers,
    }


def extract_unit_faction_keywords(unit: dict[str, Any]) -> list[str]:
    """Return normalized Faction: <X> keyword names (without 'Faction: ' prefix)."""
    out: list[str] = []
    for cl in unit.get("categoryLinks", []):
        if not isinstance(cl, dict):
            continue
        nm = str(cl.get("name", ""))
        if nm.lower().startswith("faction:"):
            kw = normalize_name(nm.split(":", 1)[1])
            if kw and kw not in out:
                out.append(kw)
    return sorted(out)


def collect_entry_texts(
    entry: dict[str, Any],
    catalogue: dict[str, Any],
    *,
    gs_rules: dict[str, dict[str, Any]] | None = None,
    recursive: bool = True,
) -> list[tuple[str, str, str]]:
    """Collect (source_kind, name, text) tuples from profiles, rules, and sharedRules."""
    shared_rules = {
        r["id"]: r
        for r in catalogue.get("sharedRules", [])
        if isinstance(r, dict) and isinstance(r.get("id"), str)
    }
    gs_map = gs_rules or {}
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    def _record(kind: str, name: str, text: str) -> None:
        item = (kind, name, text)
        if item not in seen:
            seen.add(item)
            out.append(item)

    def _inspect_node(node: dict[str, Any]) -> None:
        for prof in node.get("profiles", []):
            if not isinstance(prof, dict):
                continue
            pname = str(prof.get("name", ""))
            ptype = str(prof.get("typeName", ""))
            for ch in prof.get("characteristics", []):
                if isinstance(ch, dict) and isinstance(ch.get("$text"), str):
                    cname = normalize_name(str(ch.get("name", "")))
                    if cname in ("description", "descriptions", "capacity") or ptype in (
                        "Abilities",
                        "Transport",
                    ):
                        _record("profile", pname, ch["$text"])
        for rule in node.get("rules", []):
            if isinstance(rule, dict) and isinstance(rule.get("description"), str):
                _record("rule", str(rule.get("name", "")), rule["description"])
        for il in node.get("infoLinks", []):
            if not isinstance(il, dict) or il.get("type") != "rule":
                continue
            tid = str(il.get("targetId", ""))
            sr = shared_rules.get(tid) or gs_map.get(tid)
            if sr is not None and isinstance(sr.get("description"), str):
                rname = str(il.get("name") or sr.get("name") or "")
                _record("shared-rule", rname, sr["description"])
        if recursive:
            for child in node.get("selectionEntries", []):
                if isinstance(child, dict):
                    _inspect_node(child)
            for grp in node.get("selectionEntryGroups", []):
                if isinstance(grp, dict):
                    _inspect_node(grp)

    _inspect_node(entry)
    return out


def extract_leader_associations(unit: dict[str, Any]) -> tuple[set[str], dict[str, str], set[str]]:
    """Extract (normalized_targets, norm_to_raw_name, role_labels) from unit.associations."""
    targets: set[str] = set()
    raw_names: dict[str, str] = {}
    labels: set[str] = set()
    for assoc in unit.get("associations", []):
        if not isinstance(assoc, dict):
            continue
        lbl = str(assoc.get("label") or assoc.get("name") or "").strip()
        if lbl:
            labels.add(lbl)
        for cg in assoc.get("conditionGroups", []):
            if not isinstance(cg, dict):
                continue
            for cond in cg.get("conditions", []):
                if isinstance(cond, dict) and isinstance(cond.get("childName"), str):
                    raw = cond["childName"].strip()
                    norm = normalize_name(raw)
                    if norm:
                        targets.add(norm)
                        raw_names.setdefault(norm, raw)
        for cond in assoc.get("conditions", []):
            if isinstance(cond, dict) and isinstance(cond.get("childName"), str):
                raw = cond["childName"].strip()
                norm = normalize_name(raw)
                if norm:
                    targets.add(norm)
                    raw_names.setdefault(norm, raw)
    return targets, raw_names, labels


def extract_leader_profile_targets(unit: dict[str, Any]) -> tuple[bool, set[str], dict[str, str]]:
    """Extract (has_leader_profile, normalized_targets, norm_to_raw) from Leader/Support profiles."""
    has_profile = False
    targets: set[str] = set()
    raw_names: dict[str, str] = {}
    for prof in unit.get("profiles", []):
        if not isinstance(prof, dict):
            continue
        if prof.get("typeName") != "Abilities":
            continue
        if normalize_name(str(prof.get("name", ""))) not in ("leader", "support"):
            continue
        has_profile = True
        for ch in prof.get("characteristics", []):
            if (
                isinstance(ch, dict)
                and normalize_name(str(ch.get("name", ""))) in ("description", "descriptions")
                and isinstance(ch.get("$text"), str)
            ):
                for line in ch["$text"].splitlines():
                    m = LEADER_BULLET_RE.match(line)
                    if m:
                        raw = m.group(1).strip()
                        norm = normalize_name(raw)
                        if norm:
                            targets.add(norm)
                            raw_names.setdefault(norm, raw)
    return has_profile, targets, raw_names


def is_detachment_visible_to_catalogue(
    det_entry: dict[str, Any], primary_cat_id: str
) -> bool:
    """Return True if a detachment entry is NOT hidden when `primary_cat_id` is selected."""
    for mod in det_entry.get("modifiers") or []:
        if not isinstance(mod, dict):
            continue
        if mod.get("field") != "hidden" or mod.get("type") != "set" or mod.get("value") is not True:
            continue
        conds = mod.get("conditions") or []
        if not conds:
            continue
        all_met = True
        for cond in conds:
            if not isinstance(cond, dict):
                all_met = False
                break
            if cond.get("scope") == "primary-catalogue" and cond.get("type") == "notInstanceOf":
                want_id = str(cond.get("childId", ""))
                if primary_cat_id == want_id:
                    all_met = False
                    break
            else:
                all_met = False
                break
        if all_met:
            return False
    return True


def collect_visible_detachments(
    corpus: LoadedCorpus, cat: LoadedCatalogue
) -> list[tuple[str, dict[str, Any]]]:
    """Return (source_catalogue_filename, detachment_entry) visible when `cat` is primary."""
    out: list[tuple[str, dict[str, Any]]] = []
    for det in collect_catalogue_detachments(cat.catalogue):
        if is_detachment_visible_to_catalogue(det, cat.catalogue_id):
            out.append((cat.filename, det))
    for linked in corpus.linked_catalogues(cat):
        for det in collect_catalogue_detachments(linked.catalogue):
            if is_detachment_visible_to_catalogue(det, cat.catalogue_id):
                out.append((linked.filename, det))
    return out


def clone_data(obj: Any) -> Any:
    return copy.deepcopy(obj)
