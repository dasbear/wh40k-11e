"""Parsers for Wahapedia 11th Edition costs, unit compositions, loadouts, and wargear options."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .ids import normalize_key
from .text_utils import extract_li_items, html_to_inline, normalize_quotes


@dataclass(frozen=True)
class SizeCostTier:
    label: str
    model_count: int | None
    cost: int


@dataclass(frozen=True)
class CopySurcharge:
    """11th Edition tiered unit cost surcharge for repeated copies of a datasheet."""

    copies_before: int  # e.g. 1 => 2nd+, 2 => 3rd+, 3 => 4th+
    delta_by_size: dict[str, int]  # tier label -> surcharge pts
    uniform_delta: int | None  # non-None when every size has the exact same surcharge


@dataclass
class UnitCostPlan:
    base_cost: int
    size_tiers: list[SizeCostTier] = field(default_factory=list)
    copy_surcharges: list[CopySurcharge] = field(default_factory=list)
    wargear_costs: dict[str, int] = field(default_factory=dict)  # norm weapon name -> pts
    wargear_cost_labels: dict[str, str] = field(default_factory=dict)  # norm -> display name
    raw_summary: str = ""


@dataclass(frozen=True)
class CompositionSlot:
    min_models: int
    max_models: int
    model_name: str
    raw: str


@dataclass(frozen=True)
class WargearChoiceItem:
    raw: str
    quantity: int
    weapon_names: tuple[str, ...]  # e.g. ("Big Skorcha", "Kustom Choppa")


@dataclass(frozen=True)
class ParsedWargearOption:
    kind: str  # "replace_choice" | "replace_single" | "equip_choice" | "equip_single" | "note"
    scope: str  # "single" | "any" | "all" | "ratio" | "up_to"
    target_model: str  # e.g. "This model", "Nob", "Boy", "model"
    ratio_per: int | None  # e.g. 10 in "For every 10 models"
    max_count: int | None  # e.g. 1 in "1 model", 2 in "Up to 2 models"
    replaced_weapons: tuple[str, ...]
    choices: tuple[WargearChoiceItem, ...]
    raw_text: str


_TIER_HEADER_RE = re.compile(
    r"YOUR\s+(?:(\d+)(?:ST|ND|RD|TH)(?:\s+TO\s+(\d+)(?:ST|ND|RD|TH))?(\+?)\s+UNITS?\s+COSTS?|UNIT\s+COSTS)",
    re.IGNORECASE,
)
_MODEL_COUNT_RE = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s+models?\b", re.IGNORECASE)
_PER_WARGEAR_RE = re.compile(r"^\s*per\s+(.+?)\s*$", re.IGNORECASE)
_COMP_LINE_RE = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s+(.+?)\s*$")
_QTY_PREFIX_RE = re.compile(r"^\s*(\d+)\s+(.+?)\s*$")


def _parse_int(val: str) -> int | None:
    s = val.strip().lstrip("+")
    return int(s) if s.isdigit() else None


def parse_model_costs(rows: list[dict[str, str]]) -> UnitCostPlan:
    """Parse Wahapedia Datasheets_models_cost.csv rows for a single datasheet."""
    if not rows:
        return UnitCostPlan(base_cost=0)

    # Sort by numeric line where available, preserving file order on ties
    sorted_rows = sorted(
        enumerate(rows),
        key=lambda pair: (int(pair[1]["line"]) if pair[1].get("line", "").isdigit() else 9999, pair[0]),
    )

    section_kind = "base"  # "base" | "surcharge" | "wargear" | "other"
    current_copies_before: int | None = None

    base_tiers: dict[str, SizeCostTier] = {}
    surcharge_tiers: dict[int, dict[str, int]] = {}  # copies_before -> {label: cost}
    wargear_costs: dict[str, int] = {}
    wargear_cost_labels: dict[str, str] = {}
    summary_parts: list[str] = []
    seen_summary: set[tuple[str, str]] = set()

    for _, row in sorted_rows:
        desc_raw = row.get("description", "")
        desc = html_to_inline(desc_raw)
        cost_str = row.get("cost", "").strip()
        cost_val = _parse_int(cost_str)

        if cost_val is None:
            upper = desc.upper()
            if upper == "WARGEAR OPTIONS":
                section_kind = "wargear"
                current_copies_before = None
                continue
            if "ASSIGNED AGENT" in upper:
                section_kind = "other"
                current_copies_before = None
                continue
            if "DETACHMENT" in upper and "AGENTS OF THE IMPERIUM" in upper:
                section_kind = "base"
                current_copies_before = None
                continue

            m = _TIER_HEADER_RE.search(desc)
            if m:
                first_n = m.group(1)
                plus = m.group(3)
                if first_n and plus == "+":
                    # e.g. "YOUR 2ND+ UNIT COSTS" -> copies_before = 1
                    # "YOUR 3RD+ UNIT COSTS" -> copies_before = 2
                    # "YOUR 4TH+ UNIT COSTS" -> copies_before = 3
                    section_kind = "surcharge"
                    current_copies_before = int(first_n) - 1
                else:
                    section_kind = "base"
                    current_copies_before = None
            continue

        # Numeric cost row
        key_pair = (f"{section_kind}:{current_copies_before}:{desc}", str(cost_val))
        if key_pair not in seen_summary:
            seen_summary.add(key_pair)
            summary_parts.append(f"{desc} = {cost_val} pts")

        if section_kind == "wargear":
            pm = _PER_WARGEAR_RE.match(desc)
            wname = pm.group(1).strip() if pm else desc
            wnorm = normalize_key(wname)
            wargear_costs[wnorm] = cost_val
            wargear_cost_labels[wnorm] = wname
            continue

        if section_kind == "other":
            continue

        # Some datasheets list "per X" without a WARGEAR OPTIONS header
        pm = _PER_WARGEAR_RE.match(desc)
        if pm:
            wname = pm.group(1).strip()
            wnorm = normalize_key(wname)
            wargear_costs[wnorm] = cost_val
            wargear_cost_labels[wnorm] = wname
            continue

        mc_match = _MODEL_COUNT_RE.match(desc)
        model_count: int | None = None
        if mc_match:
            model_count = int(mc_match.group(2) or mc_match.group(1))

        if section_kind == "base":
            if desc not in base_tiers:
                base_tiers[desc] = SizeCostTier(
                    label=desc, model_count=model_count, cost=cost_val
                )
        elif section_kind == "surcharge" and current_copies_before is not None:
            surcharge_tiers.setdefault(current_copies_before, {})[desc] = cost_val

    tiers = sorted(
        base_tiers.values(),
        key=lambda t: (t.model_count if t.model_count is not None else 9999, t.cost, t.label),
    )

    base_cost = tiers[0].cost if tiers else 0

    copy_surcharges: list[CopySurcharge] = []
    for copies_before in sorted(surcharge_tiers):
        tier_map = surcharge_tiers[copies_before]
        deltas: dict[str, int] = {}
        for t in tiers:
            if t.label in tier_map:
                delta = tier_map[t.label] - t.cost
                if delta != 0:
                    deltas[t.label] = delta
        if not deltas:
            continue
        unique_deltas = set(deltas.values())
        uniform = next(iter(unique_deltas)) if len(unique_deltas) == 1 else None
        copy_surcharges.append(
            CopySurcharge(
                copies_before=copies_before,
                delta_by_size=deltas,
                uniform_delta=uniform,
            )
        )

    return UnitCostPlan(
        base_cost=base_cost,
        size_tiers=tiers,
        copy_surcharges=copy_surcharges,
        wargear_costs=wargear_costs,
        wargear_cost_labels=wargear_cost_labels,
        raw_summary="; ".join(summary_parts),
    )


def parse_unit_composition(rows: list[dict[str, str]]) -> list[CompositionSlot]:
    """Parse Wahapedia Datasheets_unit_composition.csv rows into structured model slots."""
    slots: list[CompositionSlot] = []
    sorted_rows = sorted(
        enumerate(rows),
        key=lambda pair: (int(pair[1]["line"]) if pair[1].get("line", "").isdigit() else 9999, pair[0]),
    )
    for _, row in sorted_rows:
        desc = html_to_inline(row.get("description", ""))
        if not desc:
            continue
        m = _COMP_LINE_RE.match(desc)
        if not m:
            continue
        min_m = int(m.group(1))
        max_m = int(m.group(2) or m.group(1))
        name = re.sub(r"\s+models?$", "", m.group(3), flags=re.IGNORECASE).strip()
        slots.append(
            CompositionSlot(
                min_models=min_m, max_models=max_m, model_name=name, raw=desc
            )
        )
    return slots


def parse_default_loadout(loadout_html: str) -> dict[str, list[str]]:
    """Parse Datasheets.csv loadout text into {model_scope: [weapon_names]}."""
    text = html_to_inline(loadout_html)
    if not text:
        return {}
    result: dict[str, list[str]] = {}
    # Sentences look like:
    # "This model is equipped with: 1 Kustom Choppa; 1 Kustom Shoota."
    # "Every Nob is equipped with: 1 Kustom Choppa; 1 Kombi-skorcha. Every Boy is equipped with: ..."
    pattern = re.compile(
        r"([^.:]+?)\s+(?:is|are)\s+equipped\s+with:\s*([^.]+)\.?",
        re.IGNORECASE,
    )
    for m in pattern.finditer(text):
        subject = m.group(1).strip()
        items_str = m.group(2).strip()
        weapons: list[str] = []
        for part in re.split(r";|,", items_str):
            part = part.strip().rstrip(".")
            if not part or part.lower() == "nothing":
                continue
            qm = _QTY_PREFIX_RE.match(part)
            wname = qm.group(2).strip() if qm else part
            weapons.append(wname)
        if weapons:
            result[subject] = weapons
    return result


def _split_weapon_combo(raw_item: str) -> WargearChoiceItem:
    """Split a choice item like '1 Big Skorcha and 1 Kustom Choppa' into weapon names."""
    clean = normalize_quotes(raw_item).strip().rstrip(".;*")
    clean = re.sub(r"\s*\([^)]*\)\s*$", "", clean).strip()
    parts = re.split(r"\s+and\s+", clean, flags=re.IGNORECASE)
    weapons: list[str] = []
    qty = 1
    for idx, p in enumerate(parts):
        p = p.strip().rstrip(".,;")
        qm = _QTY_PREFIX_RE.match(p)
        if qm:
            if idx == 0:
                qty = int(qm.group(1))
            w = qm.group(2).strip()
        else:
            w = re.sub(r"^(?:a|an|one)\s+", "", p, flags=re.IGNORECASE).strip()
        if w:
            weapons.append(w)
    return WargearChoiceItem(raw=clean, quantity=qty, weapon_names=tuple(weapons))


_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def _parse_subject(prefix: str) -> tuple[str, str, int | None, int | None]:
    """Classify subject prefix -> (scope, target_model, ratio_per, max_count)."""
    p = normalize_quotes(prefix).strip()

    # "For every 10 models in this unit, 1 Boy model" — ratio wording also
    # appears as "in the unit", with spelled-out counts ("up to two"), and
    # with unit-level subjects ("this unit can be equipped with 2 ...")
    # where no leading count follows the comma.
    m = re.match(
        r"For\s+every\s+(\d+)\s+models?\s+in\s+(?:this|the)\s+unit,?\s+(.*)",
        p,
        re.IGNORECASE,
    )
    if m:
        rest = m.group(2).strip()
        cm = re.match(
            r"(?:up\s+to\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+(.+)",
            rest,
            re.IGNORECASE,
        )
        if cm:
            tok = cm.group(1).lower()
            count = int(tok) if tok.isdigit() else _NUMBER_WORDS[tok]
            return "ratio", cm.group(2).strip(), int(m.group(1)), count
        return "ratio", rest or p, int(m.group(1)), None

    # "Up to 2 Boy models"
    m = re.match(r"Up\s+to\s+(\d+)\s+(.+)", p, re.IGNORECASE)
    if m:
        return "up_to", m.group(2).strip(), None, int(m.group(1))

    # "Any number of Nob models"
    m = re.match(r"Any\s+number\s+of\s+(.+)", p, re.IGNORECASE)
    if m:
        return "any", m.group(1).strip(), None, None

    # "All models in this unit"
    if re.match(r"All\s+", p, re.IGNORECASE):
        return "all", p, None, None

    # "1 Tankbusta model"
    m = re.match(r"^(\d+)\s+(.+)", p)
    if m:
        return "up_to", m.group(2).strip(), None, int(m.group(1))

    return "single", p or "This model", None, 1


def parse_wargear_options(option_rows: list[dict[str, str]]) -> list[ParsedWargearOption]:
    """Parse Wahapedia Datasheets_options.csv rows into structured wargear options."""
    parsed: list[ParsedWargearOption] = []
    sorted_rows = sorted(
        enumerate(option_rows),
        key=lambda pair: (int(pair[1]["line"]) if pair[1].get("line", "").isdigit() else 9999, pair[0]),
    )

    for _, row in sorted_rows:
        raw_html = row.get("description", "")
        text = html_to_inline(raw_html)
        if not text or text.lower() == "none":
            continue

        li_items = extract_li_items(raw_html)
        # Strip <ul>...</ul> from lead sentence when HTML list items exist
        lead_html = re.sub(r"<ul[^>]*>.*?</ul>", "", raw_html, flags=re.IGNORECASE | re.DOTALL)
        lead = html_to_inline(lead_html)

        # Pattern 1: Replacement with choices ("... replaced with one of the following: ...")
        m_rep_choice = re.match(
            r"^(?P<subj>.+?)\s+can\s+(?:each\s+)?(?:have\s+(?:their|its)\s+(?P<old1>.+?)\s+)?be\s+replaced\s+with\s+one\s+of\s+the\s+following:?\s*(?P<tail>.*)$",
            lead,
            re.IGNORECASE,
        )
        if not m_rep_choice:
            m_rep_choice = re.match(
                r"^(?P<subj>.+?)\s+can\s+(?:each\s+)?have\s+(?:their|its)\s+(?P<old1>.+?)\s+replaced\s+with\s+one\s+of\s+the\s+following:?\s*(?P<tail>.*)$",
                lead,
                re.IGNORECASE,
            )

        if m_rep_choice:
            subj = m_rep_choice.group("subj").strip()
            old_part = (m_rep_choice.group("old1") or "").strip()
            if not old_part:
                # Handle "This model's Kustom Shoota can be replaced..."
                poss = re.match(r"^(.+?)'s\s+(.+)$", subj)
                if poss:
                    subj, old_part = poss.group(1).strip(), poss.group(2).strip()
            tail = m_rep_choice.group("tail").strip().rstrip(".")
            raw_choices = li_items if li_items else [x.strip() for x in re.split(r",|;", tail) if x.strip()]
            choices = tuple(_split_weapon_combo(c) for c in raw_choices if c)
            scope, target, ratio_per, max_c = _parse_subject(subj)
            old_weapons = _split_weapon_combo(old_part).weapon_names if old_part else ()
            if choices:
                parsed.append(
                    ParsedWargearOption(
                        kind="replace_choice",
                        scope=scope,
                        target_model=target,
                        ratio_per=ratio_per,
                        max_count=max_c,
                        replaced_weapons=old_weapons,
                        choices=choices,
                        raw_text=text,
                    )
                )
                continue

        # Pattern 2: Replacement with a single item ("... replaced with 1 Power Klaw.")
        m_rep_single = re.match(
            r"^(?P<subj>.+?)\s+can\s+(?:each\s+)?(?:have\s+(?:their|its)\s+(?P<old1>.+?)\s+)?(?:be\s+)?replaced\s+with\s+(?P<new>.+?)\.?$",
            lead,
            re.IGNORECASE,
        )
        if m_rep_single:
            subj = m_rep_single.group("subj").strip()
            old_part = (m_rep_single.group("old1") or "").strip()
            if not old_part:
                poss = re.match(r"^(.+?)'s\s+(.+)$", subj)
                if poss:
                    subj, old_part = poss.group(1).strip(), poss.group(2).strip()
            new_part = m_rep_single.group("new").strip()
            if "one of the following" not in new_part.lower():
                scope, target, ratio_per, max_c = _parse_subject(subj)
                old_weapons = _split_weapon_combo(old_part).weapon_names if old_part else ()
                choices = (_split_weapon_combo(new_part),)
                parsed.append(
                    ParsedWargearOption(
                        kind="replace_single",
                        scope=scope,
                        target_model=target,
                        ratio_per=ratio_per,
                        max_count=max_c,
                        replaced_weapons=old_weapons,
                        choices=choices,
                        raw_text=text,
                    )
                )
                continue

        # Pattern 3: Equip with one of the following
        m_eq_choice = re.match(
            r"^(?P<subj>.+?)\s+can\s+(?:each\s+)?be\s+equipped\s+with\s+(?:up\s+to\s+\d+\s+of\s+the\s+following|one\s+of\s+the\s+following):?\s*(?P<tail>.*)$",
            lead,
            re.IGNORECASE,
        )
        if m_eq_choice:
            subj = m_eq_choice.group("subj").strip()
            tail = m_eq_choice.group("tail").strip().rstrip(".")
            raw_choices = li_items if li_items else [x.strip() for x in re.split(r",|;", tail) if x.strip()]
            choices = tuple(_split_weapon_combo(c) for c in raw_choices if c)
            scope, target, ratio_per, max_c = _parse_subject(subj)
            if choices:
                parsed.append(
                    ParsedWargearOption(
                        kind="equip_choice",
                        scope=scope,
                        target_model=target,
                        ratio_per=ratio_per,
                        max_count=max_c,
                        replaced_weapons=(),
                        choices=choices,
                        raw_text=text,
                    )
                )
                continue

        # Pattern 4: Equip with a single item
        m_eq_single = re.match(
            r"^(?P<subj>.+?)\s+can\s+(?:each\s+)?be\s+equipped\s+with\s+(?P<new>.+?)\.?$",
            lead,
            re.IGNORECASE,
        )
        if m_eq_single:
            subj = m_eq_single.group("subj").strip()
            new_part = m_eq_single.group("new").strip()
            if "following" not in new_part.lower():
                scope, target, ratio_per, max_c = _parse_subject(subj)
                choices = (_split_weapon_combo(new_part),)
                parsed.append(
                    ParsedWargearOption(
                        kind="equip_single",
                        scope=scope,
                        target_model=target,
                        ratio_per=ratio_per,
                        max_count=max_c,
                        replaced_weapons=(),
                        choices=choices,
                        raw_text=text,
                    )
                )
                continue

        # Fallback: preserve as a note
        parsed.append(
            ParsedWargearOption(
                kind="note",
                scope="single",
                target_model="",
                ratio_per=None,
                max_count=None,
                replaced_weapons=(),
                choices=(),
                raw_text=text,
            )
        )

    return parsed
