"""Chrome-resilient HTML parser and normalizer for GW 40k rules-updates pages (stdlib only)."""

from __future__ import annotations

import datetime as _dt
import re
from collections import defaultdict
from html.parser import HTMLParser

from .models import FactionSnapshot, GWRulesParseError, RulesSection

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

# Tags stripped unconditionally as non-rules chrome or non-visible markup.
_SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "svg",
        "noscript",
        "nav",
        "header",
        "footer",
        "aside",
        "button",
        "form",
        "iframe",
        "template",
    }
)

_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "section",
        "article",
        "li",
        "tr",
        "blockquote",
        "pre",
        "dt",
        "dd",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
)

_CHROME_ROLE_VALUES = frozenset({"navigation", "banner", "contentinfo", "complementary", "dialog"})

_RELEASE_HEADING_RE = re.compile(
    r"^(v\d+(?:\.\d+)*)\s*[-–—]\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{4}-\d{2}-\d{2})$",
    re.IGNORECASE,
)
_VERSION_ONLY_RE = re.compile(r"^v\d+(?:\.\d+)*$", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_MONTH_DAY_YEAR_RE = re.compile(r"\b([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})\b")
_DAY_MONTH_YEAR_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(\d{4})\b", re.IGNORECASE)

_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_BOILERPLATE_LINES: frozenset[str] = frozenset(
    {
        "faction updates",
        "return to points",
        "copy to clipboard",
        "terms of website use",
        "cookie notice",
        "cookies settings",
        "privacy notice",
    }
)


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag = tag
        self.attrs: dict[str, str] = {k.lower(): (v or "") for k, v in attrs}
        self.children: list[_Node | str] = []

    def raw_text(self) -> str:
        parts: list[str] = []

        def _collect(n: _Node | str) -> None:
            if isinstance(n, str):
                parts.append(n)
                return
            if n.tag == "br":
                parts.append("\n")
                return
            is_block = n.tag in _BLOCK_TAGS
            if is_block:
                parts.append("\n")
            if n.tag == "li":
                parts.append("- ")
            for c in n.children:
                _collect(c)
            if is_block:
                parts.append("\n")

        _collect(self)
        return "".join(parts)

    def inline_text(self) -> str:
        return normalize_inline(self.raw_text())


class _CleanDOMParser(HTMLParser):
    """Build a lightweight DOM tree while stripping page chrome (nav/header/footer/scripts/buttons)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", [])
        self._stack: list[_Node] = [self.root]
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        role = attr_map.get("role", "").strip().lower()
        is_chrome = (t in _SKIP_TAGS) or (role in _CHROME_ROLE_VALUES)

        if self._skip_depth:
            if t not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if is_chrome:
            if t not in _VOID_TAGS:
                self._skip_depth = 1
            return

        node = _Node(t, attrs)
        self._stack[-1].children.append(node)
        if t not in _VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_TAGS:
            return
        if self._skip_depth:
            self._skip_depth -= 1
            return
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == t:
                del self._stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data:
            self._stack[-1].children.append(data)


def normalize_inline(text: str) -> str:
    """Normalize punctuation and collapse all whitespace to single spaces."""
    if not text:
        return ""
    s = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00a0", " ")
        .replace("\u200b", "")
        .replace("\ufeff", "")
    )
    return re.sub(r"\s+", " ", s).strip()


def normalize_block_text(text: str) -> str:
    """Normalize rules body text: smart quotes/bullets/dashes, collapse whitespace, keep paragraphs."""
    if not text:
        return ""
    s = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00a0", " ")
        .replace("\u200b", "")
        .replace("\ufeff", "")
        .replace("\u25aa", "-")
        .replace("\u25a0", "-")
        .replace("\u2022", "-")
    )
    # Collapse each line's horizontal whitespace and normalize blank lines to single paragraph gaps
    raw_lines = s.split("\n")
    paragraphs: list[str] = []
    cur: list[str] = []
    for raw_ln in raw_lines:
        ln = re.sub(r"[ \t]+", " ", raw_ln).strip()
        if not ln:
            if cur:
                paragraphs.append(" ".join(cur))
                cur = []
            continue
        if ln.lower() in _BOILERPLATE_LINES:
            continue
        # Keep bullet items as separate lines rather than merging into previous sentence
        if ln.startswith("- "):
            if cur:
                paragraphs.append(" ".join(cur))
                cur = []
            paragraphs.append(ln)
        else:
            cur.append(ln)
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n\n".join(paragraphs).strip()


def parse_date_string(text: str) -> str:
    """Extract an ISO YYYY-MM-DD date from human-readable GW date strings, or ''."""
    s = normalize_inline(text)
    if not s:
        return ""
    m = _ISO_DATE_RE.search(s)
    if m:
        return m.group(1)
    m = _MONTH_DAY_YEAR_RE.search(s)
    if m:
        mon = _MONTHS.get(m.group(1).lower())
        if mon:
            try:
                return _dt.date(int(m.group(3)), mon, int(m.group(2))).isoformat()
            except ValueError:
                pass
    m = _DAY_MONTH_YEAR_RE.search(s)
    if m:
        mon = _MONTHS.get(m.group(2).lower())
        if mon:
            try:
                return _dt.date(int(m.group(3)), mon, int(m.group(1))).isoformat()
            except ValueError:
                pass
    return ""


def make_section_key(heading: str) -> str:
    """Create a deterministic, punctuation/case-insensitive key for a section heading."""
    norm = normalize_inline(heading).lower()
    norm = re.sub(r"[^a-z0-9]+", "-", norm).strip("-")
    return norm or "section"


def _is_gw_update_card(node: _Node) -> bool:
    if node.tag != "div":
        return False
    cls = node.attrs.get("class", "")
    if "print:break-inside-avoid-page" in cls:
        return True
    # Structural fallback if Tailwind print class is renamed: card div containing an .anchor heading
    for child in node.children:
        if isinstance(child, _Node) and child.tag == "div":
            spans = [c for c in child.children if isinstance(c, _Node) and c.tag == "span"]
            if len(spans) >= 2 and any(
                isinstance(sc, _Node) and "anchor" in sc.attrs.get("class", "").split()
                for sc in spans[0].children
            ):
                return True
    return False


def _extract_gw_cards(root: _Node) -> list[tuple[str, str, str, str, str, str]]:
    """Extract GW 40k-rules update cards as (release, date, publication, category, title, text)."""
    cards: list[tuple[str, str, str, str, str, str]] = []
    ctx = {"release": "", "date": "", "publication": "", "category": ""}

    def _walk(node: _Node) -> None:
        if node.tag == "h2":
            heading_txt = node.inline_text()
            if _RELEASE_HEADING_RE.match(heading_txt):
                ctx["release"] = heading_txt
                ctx["date"] = parse_date_string(heading_txt)
                ctx["publication"] = ""
                ctx["category"] = ""
                return
            if _VERSION_ONLY_RE.match(heading_txt):
                return
            if heading_txt and heading_txt.lower() not in _BOILERPLATE_LINES:
                ctx["publication"] = heading_txt
                ctx["category"] = ""
            return

        if node.tag == "h3":
            cat_txt = node.inline_text()
            if cat_txt and cat_txt.lower() not in _BOILERPLATE_LINES:
                ctx["category"] = cat_txt
            return

        if _is_gw_update_card(node):
            inner_divs = [c for c in node.children if isinstance(c, _Node) and c.tag == "div"]
            target = inner_divs[0] if inner_divs else node
            spans = [c for c in target.children if isinstance(c, _Node) and c.tag == "span"]
            if spans:
                title = spans[0].inline_text()
                body_parts = [normalize_block_text(s.raw_text()) for s in spans[1:]]
                body = "\n\n".join(p for p in body_parts if p)
                if title:
                    cards.append(
                        (
                            ctx["release"],
                            ctx["date"],
                            ctx["publication"],
                            ctx["category"],
                            title,
                            body,
                        )
                    )
            return

        for child in node.children:
            if isinstance(child, _Node):
                _walk(child)

    _walk(root)
    return cards


def _extract_generic_sections(root: _Node) -> tuple[list[tuple[str, str, str, str, str, str]], str]:
    """Heading-anchored fallback for generic semantic HTML pages without GW card markup."""
    sections: list[tuple[str, str, str, str, str, str]] = []
    page_dates: list[str] = []

    current_release = ""
    current_release_date = ""
    current_heading = ""
    current_blocks: list[str] = []

    def _flush() -> None:
        nonlocal current_heading, current_blocks
        if current_heading:
            body = normalize_block_text("\n\n".join(current_blocks))
            if body:
                sections.append(
                    (
                        current_release,
                        current_release_date,
                        "",
                        "",
                        current_heading,
                        body,
                    )
                )
        current_heading = ""
        current_blocks = []

    def _walk(node: _Node) -> None:
        nonlocal current_release, current_release_date, current_heading

        if node.tag == "time":
            dt = parse_date_string(node.attrs.get("datetime", "") or node.inline_text())
            if dt:
                page_dates.append(dt)

        if node.tag == "h1":
            txt = node.inline_text()
            dt = parse_date_string(txt)
            if dt:
                page_dates.append(dt)
            return

        if node.tag in ("h2", "h3", "h4"):
            txt = node.inline_text()
            if not txt or txt.lower() in _BOILERPLATE_LINES or _VERSION_ONLY_RE.match(txt):
                return
            if _RELEASE_HEADING_RE.match(txt):
                _flush()
                current_release = txt
                current_release_date = parse_date_string(txt)
                if current_release_date:
                    page_dates.append(current_release_date)
                return
            _flush()
            current_heading = txt
            return

        if node.tag in ("p", "ul", "ol", "table", "blockquote", "pre"):
            txt = normalize_block_text(node.raw_text())
            if txt and txt.lower() not in _BOILERPLATE_LINES:
                dt = parse_date_string(txt) if not current_heading else ""
                if dt:
                    page_dates.append(dt)
                if current_heading:
                    current_blocks.append(txt)
            return

        for child in node.children:
            if isinstance(child, _Node):
                _walk(child)

    _walk(root)
    _flush()

    best_date = max(page_dates) if page_dates else ""
    return sections, best_date


def _compose_heading(release: str, publication: str, category: str, title: str) -> str:
    parts = [p for p in (release, publication, category, title) if p]
    return " | ".join(parts)


def parse_faction_updates_html(
    html: str,
    *,
    faction: str,
    source_url: str,
) -> FactionSnapshot:
    """Parse a GW faction rules-updates HTML page into a canonical, order-invariant FactionSnapshot."""
    if not html or not html.strip():
        raise GWRulesParseError(f"Empty HTML for GW rules faction {faction!r}")

    dom = _CleanDOMParser()
    dom.feed(html)
    dom.close()

    raw_items = _extract_gw_cards(dom.root)
    fallback_date = ""
    if not raw_items:
        raw_items, fallback_date = _extract_generic_sections(dom.root)

    if not raw_items:
        raise GWRulesParseError(
            f"No rules-update sections extracted for faction {faction!r} from {source_url}"
        )

    # Group by canonical section key so duplicate headings within the same release/publication/category
    # (e.g. Night Scythe having two Errata cards under v1.6) merge deterministically and remain
    # completely invariant to HTML ordering.
    grouped_bodies: dict[str, list[str]] = defaultdict(list)
    meta_by_key: dict[str, tuple[str, str, str, str, str, str]] = {}
    all_dates: list[str] = [fallback_date] if fallback_date else []

    for release, date_iso, publication, category, title, body in raw_items:
        heading = _compose_heading(release, publication, category, title)
        key = make_section_key(heading)
        if date_iso:
            all_dates.append(date_iso)
        if key not in meta_by_key:
            meta_by_key[key] = (heading, release, date_iso, publication, category, title)
        grouped_bodies[key].append(body)

    doc_date = max(all_dates) if all_dates else ""

    sections: list[RulesSection] = []
    for key in sorted(meta_by_key):
        heading, release, date_iso, publication, category, title = meta_by_key[key]
        # Sort multiple bodies under identical heading key for full reorder invariance
        bodies = sorted(b for b in grouped_bodies[key] if b)
        merged_text = "\n\n".join(bodies)
        sections.append(
            RulesSection(
                key=key,
                heading=heading,
                text=merged_text,
                release=release,
                date=date_iso or doc_date,
                publication=publication,
                category=category,
                title=title,
            )
        )

    return FactionSnapshot(
        faction=faction,
        source_url=source_url,
        document_date=doc_date,
        sections=tuple(sections),
    )
