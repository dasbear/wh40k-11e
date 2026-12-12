"""HTML parser for GW 40k faction points pages (stdlib html.parser only)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Iterable


class GWParseError(RuntimeError):
    """Raised when a GW faction HTML page cannot be parsed into points tables."""


@dataclass(frozen=True)
class GWSizeRow:
    """Single size-option row within a unit pricing tier."""

    size: int
    pts: int
    raw_label: str


@dataclass
class GWUnitEntry:
    """Parsed unit pricing table from a GW faction page."""

    name: str
    section: str
    # tier_label (e.g. "UNIT", "1ST TO 2ND UNITS", "3RD + UNIT") -> {size -> pts | None (ambiguous)}
    tiers: dict[str, dict[int, int | None]] = field(default_factory=dict)
    raw_rows: dict[str, list[GWSizeRow]] = field(default_factory=dict)

    def all_sizes(self) -> list[int]:
        sizes: set[int] = set()
        for tier_map in self.tiers.values():
            sizes.update(tier_map.keys())
        return sorted(sizes)

    def price(self, copy_n: int, size: int) -> int | None:
        """Return the GW price for the Nth copy of a unit at `size` models, or None if missing/ambiguous."""
        for label, tier_map in self.tiers.items():
            if copy_n in tier_copies(label):
                return tier_map.get(size)
        return None


@dataclass(frozen=True)
class GWEnhancementEntry:
    """Parsed enhancement cost from a GW detachment card."""

    detachment: str
    name: str
    pts: int


@dataclass
class GWPageData:
    """Complete parsed points data from one GW faction page."""

    slug: str
    units_by_section: dict[str, list[GWUnitEntry]] = field(default_factory=dict)
    enhancements: list[GWEnhancementEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def units_for_sections(self, allowed_sections: frozenset[str] | None = None) -> list[GWUnitEntry]:
        out: list[GWUnitEntry] = []
        for sec, entries in self.units_by_section.items():
            if allowed_sections is None or sec in allowed_sections:
                out.extend(entries)
        return out


# ---------------------------------------------------------------------------
# Lightweight DOM tree built via stdlib HTMLParser
# ---------------------------------------------------------------------------


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag = tag
        self.attrs: dict[str, str] = {k: (v or "") for k, v in attrs}
        self.children: list[_Node | str] = []

    def text(self) -> str:
        parts: list[str] = []
        for c in self.children:
            if isinstance(c, str):
                parts.append(c)
            else:
                parts.append(c.text())
        return re.sub(r"\s+", " ", "".join(parts)).strip()


class _DOMParser(HTMLParser):
    _VOID_TAGS = frozenset(
        {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }
    )
    _SKIP_TAGS = frozenset({"script", "style", "svg", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", [])
        self._stack: list[_Node] = [self.root]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        node = _Node(tag, attrs)
        self._stack[-1].children.append(node)
        if tag not in self._VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth or tag in self._VOID_TAGS:
            return
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self._stack[-1].children.append(data)


def _iter_spans(node: _Node) -> list[_Node]:
    out: list[_Node] = []

    def _walk(n: _Node) -> None:
        if n.tag == "span":
            out.append(n)
        for c in n.children:
            if isinstance(c, _Node):
                _walk(c)

    _walk(node)
    return out


def _iter_list_items(node: _Node) -> Iterable[_Node]:
    for c in node.children:
        if isinstance(c, _Node):
            if c.tag == "li":
                yield c
            else:
                yield from _iter_list_items(c)


# ---------------------------------------------------------------------------
# Value & tier label parsing
# ---------------------------------------------------------------------------

_FOOTNOTE_SUFFIX_RE = re.compile(r"(?:\s*(?:\[\d+\]|[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+))+$")
_RANGE_PTS_RE = re.compile(r"\d+\s*[-–—]\s*\d+\s*pts\b", re.IGNORECASE)
_RANGE_MODEL_RE = re.compile(r"^\d+\s*[-–—]\s*\d+\s+models?\b", re.IGNORECASE)

_PTS_RE = re.compile(
    r"^(?:[▲▼](?:\s*\([+-][\d,]+\))?\s+)?([\d,]+)(?:[*†‡¹²³]+)?\s+pts"
    r"(?:\s*(?:\[\d+\]|[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+))*$",
    re.IGNORECASE,
)

_TIER_HEADER_RE = re.compile(r"^YOUR\s+(.+?)\s+COSTS?$", re.IGNORECASE)
_SIMPLE_SIZE_RE = re.compile(
    r"^(\d+)\s+models?(?:\s*(?:\[\d+\]|[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+))*$",
    re.IGNORECASE,
)


def strip_footnote_markers(text: str) -> str:
    """Remove trailing footnote markers (*, †, ‡, superscript digits, [1]) from a label."""
    return _FOOTNOTE_SUFFIX_RE.sub("", text.strip()).strip()


def parse_points_text(raw: str) -> tuple[int | None, str | None]:
    """Parse a GW points cell string.

    Returns (pts_value, warning_or_none).
    Ranges like '100-120 pts' return (None, warning) so callers never guess.
    Non-points strings (e.g. 'REPENTIA SQUAD' in LEADER rows) return (None, None).
    """
    text = re.sub(r"\s+", " ", raw).strip()
    if not text:
        return None, None
    if _RANGE_PTS_RE.search(text):
        return None, f"Skipping points range {text!r}"
    m = _PTS_RE.match(text)
    if not m:
        if "pts" in text.lower():
            return None, f"Unrecognized points value {text!r}"
        return None, None
    return int(m.group(1).replace(",", "")), None


def parse_size_label(raw: str) -> tuple[int | None, str | None]:
    """Parse a GW model-count cell string.

    Returns (model_count, warning_or_none).
    - Standard '5 models', '1 model', '10 models*' -> int
    - Composition '1 Sword Brother, 4 Neophytes, 5 Initiates' -> sum of model counts
    - Ranges '5-10 models' -> (None, warning)
    - Wargear/add-ons ('per ...', '+ 1 ...') -> (None, None) (out of scope)
    """
    text = re.sub(r"\s+", " ", raw).strip()
    if not text:
        return None, None
    low = text.lower()
    if low.startswith("per ") or text.startswith("+"):
        return None, None
    if _RANGE_MODEL_RE.match(text):
        return None, f"Skipping model count range {text!r}"
    m = _SIMPLE_SIZE_RE.match(text)
    if m:
        return int(m.group(1)), None
    cleaned = strip_footnote_markers(text)
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if parts:
        nums: list[int] = []
        for part in parts:
            mp = re.match(r"^(\d+)\s+\S", part)
            if not mp:
                return None, None
            nums.append(int(mp.group(1)))
        if nums:
            return sum(nums), None
    return None, None


def tier_copies(label: str) -> range:
    """Return copy-count range (1-based) covered by a GW tier label.

    Matches the Dec 10 patch_points.py tier grammar.
    """
    upper = re.sub(r"\s+", " ", label).strip().upper()
    if upper == "UNIT":
        return range(1, 9)
    m = re.match(r"^(\d+)(?:ST|ND|RD|TH) TO (\d+)(?:ST|ND|RD|TH) UNITS$", upper)
    if m:
        return range(int(m.group(1)), int(m.group(2)) + 1)
    m = re.match(r"^(\d+)(?:ST|ND|RD|TH) \+ UNIT$", upper)
    if m:
        return range(int(m.group(1)), 9)
    m = re.match(r"^(\d+)(?:ST|ND|RD|TH) UNIT$", upper)
    if m:
        n = int(m.group(1))
        return range(n, n + 1)
    return range(0)


# ---------------------------------------------------------------------------
# Main page parser
# ---------------------------------------------------------------------------


def _is_card_div(node: _Node) -> bool:
    if node.tag != "div":
        return False
    cls = node.attrs.get("class", "")
    return "print:break-inside-avoid-page" in cls


def _card_header_title(header_div: _Node) -> str:
    # GW unit/detachment card headers are either:
    #   <div class="bg-slate-500 ...">UNIT NAME</div>
    # or (when changed with arrow / detachment with DP):
    #   <div class="flex flex-row justify-between ..."><span>UNIT NAME</span><span>▲</span></div>
    direct_spans = [c for c in header_div.children if isinstance(c, _Node) and c.tag == "span"]
    raw_title = direct_spans[0].text() if direct_spans else header_div.text()
    # Strip trailing delta arrows or footnote markers from unit titles
    raw_title = re.sub(r"\s*[▲▼]\s*$", "", raw_title).strip()
    return strip_footnote_markers(raw_title)


def parse_gw_page(html: str, slug: str) -> GWPageData:
    """Parse a GW faction points HTML page into units and enhancements."""
    if not html or not html.strip():
        raise GWParseError(f"Empty HTML for GW slug {slug!r}")

    dom = _DOMParser()
    dom.feed(html)
    dom.close()

    result = GWPageData(slug=slug)
    current_section: str | None = None

    def _walk(node: _Node) -> None:
        nonlocal current_section
        if node.tag == "h3":
            current_section = node.text().upper()
            return

        if _is_card_div(node) and current_section:
            _parse_card(node, current_section, result)
            return

        for child in node.children:
            if isinstance(child, _Node):
                _walk(child)

    _walk(dom.root)

    total_units = sum(len(v) for v in result.units_by_section.values())
    if total_units == 0 and len(result.enhancements) == 0:
        raise GWParseError(
            f"No GW units or enhancements found in page for {slug!r} "
            "(possible soft-error page or markup change)"
        )

    return result


def _parse_card(card: _Node, section: str, result: GWPageData) -> None:
    child_divs = [c for c in card.children if isinstance(c, _Node) and c.tag == "div"]
    if not child_divs:
        return

    title = _card_header_title(child_divs[0])
    if not title:
        return

    if section == "DETACHMENTS":
        for sub in child_divs[1:]:
            sub_divs = [c for c in sub.children if isinstance(c, _Node) and c.tag == "div"]
            if not sub_divs or sub_divs[0].text().upper() != "ENHANCEMENTS":
                continue
            for li in _iter_list_items(sub):
                spans = _iter_spans(li)
                if len(spans) < 2:
                    continue
                enh_name = strip_footnote_markers(spans[0].text())
                pts_val, warn = parse_points_text(spans[1].text())
                if warn:
                    result.warnings.append(f"[{result.slug}] Enhancement {title}/{enh_name}: {warn}")
                if pts_val is not None and enh_name:
                    result.enhancements.append(
                        GWEnhancementEntry(detachment=title, name=enh_name, pts=pts_val)
                    )
        return

    # Unit card
    unit = GWUnitEntry(name=title, section=section)
    for sub in child_divs[1:]:
        sub_divs = [c for c in sub.children if isinstance(c, _Node) and c.tag == "div"]
        if not sub_divs:
            continue
        sub_label = sub_divs[0].text()
        mt = _TIER_HEADER_RE.match(sub_label)
        if not mt:
            # WARGEAR OPTIONS, LEADER, etc. are intentionally out of scope
            continue
        tier_label = re.sub(r"\s+", " ", mt.group(1)).strip().upper()
        if not tier_copies(tier_label):
            result.warnings.append(
                f"[{result.slug}] Unit {title}: unrecognized tier header {sub_label!r}"
            )
            continue

        tier_map = unit.tiers.setdefault(tier_label, {})
        raw_list = unit.raw_rows.setdefault(tier_label, [])
        for li in _iter_list_items(sub):
            spans = _iter_spans(li)
            if len(spans) < 2:
                continue
            size_text = spans[0].text()
            pts_text = spans[1].text()

            size_val, size_warn = parse_size_label(size_text)
            if size_warn:
                result.warnings.append(f"[{result.slug}] Unit {title}: {size_warn}")
            if size_val is None:
                continue

            pts_val, pts_warn = parse_points_text(pts_text)
            if pts_warn:
                result.warnings.append(f"[{result.slug}] Unit {title} ({size_text}): {pts_warn}")
            if pts_val is None:
                continue

            raw_list.append(GWSizeRow(size=size_val, pts=pts_val, raw_label=size_text))
            if size_val in tier_map and tier_map[size_val] != pts_val:
                # Two distinct rows in the same tier collapsed to the same total model count
                # with different prices (e.g. "3 Headtakers, 3 Wolves" vs "6 Headtakers").
                # Mark ambiguous (None) so we never guess.
                tier_map[size_val] = None
                result.warnings.append(
                    f"[{result.slug}] Unit {title} ({tier_label}): ambiguous model count "
                    f"{size_val} from {size_text!r}; skipping size option"
                )
            elif size_val not in tier_map:
                tier_map[size_val] = pts_val

    if any(unit.tiers.values()):
        result.units_by_section.setdefault(section, []).append(unit)
