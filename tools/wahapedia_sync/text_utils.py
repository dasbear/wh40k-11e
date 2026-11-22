"""HTML and text cleaning utilities for Wahapedia CSV fields."""

from __future__ import annotations

import html
import re

_TAG_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_LI_OPEN_RE = re.compile(r"<li[^>]*>", re.IGNORECASE)
_TAG_LI_CLOSE_RE = re.compile(r"</li>", re.IGNORECASE)
_TAG_P_CLOSE_RE = re.compile(r"</(?:p|div|tr|ul|ol)>", re.IGNORECASE)
_TAG_ANY_RE = re.compile(r"<[^>]+>")
_MULTI_SPACE_RE = re.compile(r"[ \t\r]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def normalize_quotes(text: str) -> str:
    """Replace curly apostrophes/quotes/dashes with standard ASCII equivalents."""
    return (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u00a0", " ")
    )


def html_to_text(raw: str | None) -> str:
    """Convert Wahapedia HTML snippets into clean, readable plain text."""
    if not raw:
        return ""
    text = raw
    text = _TAG_BR_RE.sub("\n", text)
    text = _TAG_LI_OPEN_RE.sub("\n- ", text)
    text = _TAG_LI_CLOSE_RE.sub("", text)
    text = _TAG_P_CLOSE_RE.sub("\n", text)
    text = _TAG_ANY_RE.sub("", text)
    text = html.unescape(text)
    text = normalize_quotes(text)
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    cleaned = "\n".join(lines).strip()
    cleaned = _MULTI_NL_RE.sub("\n\n", cleaned)
    return cleaned


def html_to_inline(raw: str | None) -> str:
    """Convert HTML to single-line normalized text."""
    text = html_to_text(raw)
    return re.sub(r"\s*\n\s*", " ", text).strip()


def extract_li_items(raw: str) -> list[str]:
    """Extract cleaned text of <li>...</li> items from an HTML fragment."""
    items = re.findall(r"<li[^>]*>(.*?)</li>", raw, flags=re.IGNORECASE | re.DOTALL)
    return [html_to_inline(item) for item in items if html_to_inline(item)]
