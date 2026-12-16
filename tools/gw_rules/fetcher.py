"""HTTP fetcher for GW 40k rules-updates pages and downloads/errata index (stdlib only)."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from tools.gw_reconcile.fetcher import GWFetchError

from .config import (
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    DOWNLOAD_TOPIC_TO_FACTION,
    GW_ASSETS_BASE_URL,
    GW_DOWNLOADS_API_URL,
    GW_RULES_BASE_URL,
    USER_AGENT,
    is_rules_download_category,
)
from .models import DocumentRecord

_SOFT_ERROR_MARKERS: tuple[str, ...] = (
    "this page could not be found",
    "404: this page could not be found",
    "application error: a client-side exception",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "service temporarily unavailable",
)

_DD_MM_YYYY_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


@dataclass(frozen=True)
class RawDownloadItem:
    """One rules PDF entry returned by GW's Warhammer Community downloads index."""

    id: str
    name: str
    faction: str
    category: str
    url: str
    date: str


def _looks_like_soft_error(html: str) -> str | None:
    stripped = html.strip()
    if not stripped:
        return "empty response body"
    lower = stripped.lower()
    has_updates_markers = (
        ("faction updates" in lower)
        or ("print:break-inside-avoid-page" in lower)
        or ("<h2" in lower and ("errata" in lower or "faq" in lower or "updates" in lower))
    )
    if not has_updates_markers:
        for marker in _SOFT_ERROR_MARKERS:
            if marker in lower:
                return f"soft-error HTTP 200 page detected ({marker!r})"
    return None


def faction_updates_url(slug: str, base_url: str = GW_RULES_BASE_URL) -> str:
    """Return canonical updates URL for a GW faction slug."""
    return f"{base_url.rstrip('/')}/{slug.lstrip('/')}/updates"


def fetch_faction_updates_page(
    slug: str,
    *,
    base_url: str = GW_RULES_BASE_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    user_agent: str = USER_AGENT,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Fetch one GW faction rules-updates HTML page with browser UA, timeout, and retry."""
    url = faction_updates_url(slug, base_url=base_url)
    attempts = max(1, 1 + retries)
    last_err: Exception | None = None

    for attempt in range(attempts):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status and int(status) >= 400:
                    raise GWFetchError(f"HTTP {status} fetching {url}")
                raw = resp.read()
                html = raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            last_err = GWFetchError(f"HTTP {exc.code} fetching {url}: {exc.reason}")
            if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 >= attempts:
                raise last_err from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = GWFetchError(f"Network error fetching {url}: {exc}")
            if attempt + 1 >= attempts:
                raise last_err from exc
        except GWFetchError as exc:
            last_err = exc
            if attempt + 1 >= attempts:
                raise
        else:
            soft_err = _looks_like_soft_error(html)
            if soft_err is not None:
                last_err = GWFetchError(f"{soft_err} from {url}")
                if attempt + 1 >= attempts:
                    raise last_err
            else:
                return html

        sleep_fn(1.0 * (attempt + 1))

    raise last_err or GWFetchError(f"Failed to fetch {url}")


def _normalize_gw_date(raw_date: str | None) -> str:
    """Convert GW DD/MM/YYYY dates to ISO YYYY-MM-DD when possible."""
    if not isinstance(raw_date, str):
        return ""
    s = raw_date.strip()
    if not s:
        return ""
    m = _ISO_DATE_RE.match(s)
    if m:
        return s
    m = _DD_MM_YYYY_RE.match(s)
    if m:
        dd, mm, yyyy = m.groups()
        return f"{yyyy}-{mm}-{dd}"
    return s


def _infer_download_faction(hit: dict[str, Any], detail: dict[str, Any], title: str) -> str:
    """Map a GW download hit's title (preferred) or topics to a canonical faction slug or 'core-rules'."""
    # Prefer the document title over GW CMS topics because GW occasionally copy-pastes
    # topic tags across faction packs (e.g. Thousand Sons tagged with 'emperors-children').
    norm_title = re.sub(r"[^a-z0-9]+", " ", title.lower().replace("'", "").replace("\u2019", "")).strip()
    for key in sorted(DOWNLOAD_TOPIC_TO_FACTION.keys(), key=len, reverse=True):
        spaced = re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()
        if spaced and re.search(rf"(?<![a-z0-9]){re.escape(spaced)}(?![a-z0-9])", norm_title):
            return DOWNLOAD_TOPIC_TO_FACTION[key]

    topics: list[str] = []
    for t in hit.get("topics") or []:
        if isinstance(t, str):
            topics.append(t.strip().lower())
    for t in detail.get("topics") or []:
        if isinstance(t, dict) and isinstance(t.get("slug"), str):
            topics.append(t["slug"].strip().lower())

    for topic in topics:
        if topic in DOWNLOAD_TOPIC_TO_FACTION:
            return DOWNLOAD_TOPIC_TO_FACTION[topic]

    return "core-rules"


def _build_asset_url(file_field: str, assets_base_url: str = GW_ASSETS_BASE_URL) -> str:
    f = file_field.strip()
    if f.startswith("http://") or f.startswith("https://"):
        return f
    # Encode spaces/special path chars safely while preserving GW's standard filename chars
    encoded = urllib.parse.quote(f.lstrip("/"), safe="/-_.~&,'()!+")
    return f"{assets_base_url.rstrip('/')}/{encoded}"


def parse_downloads_api_hits(
    hits: list[dict[str, Any]],
    *,
    assets_base_url: str = GW_ASSETS_BASE_URL,
) -> list[RawDownloadItem]:
    """Filter and normalize GW downloads API hits into tracked rules RawDownloadItem records."""
    items: list[RawDownloadItem] = []
    seen_ids: set[str] = set()

    for hit in hits:
        if not isinstance(hit, dict):
            continue
        cats = [
            c.strip().lower()
            for c in (hit.get("download_categories") or [])
            if isinstance(c, str) and c.strip()
        ]
        if not is_rules_download_category(cats):
            continue

        detail = hit.get("id") if isinstance(hit.get("id"), dict) else {}
        title = str(detail.get("title") or hit.get("title") or "").strip()
        file_name = str(detail.get("file") or hit.get("file") or "").strip()
        if not title or not file_name:
            continue

        # Derive stable ID from normalized title rather than GW CMS `id.slug`, which
        # has real-world copy-paste collisions (e.g. Leagues of Votann carrying 'faction-pack-drukhari').
        slug_id = re.sub(
            r"[^a-z0-9]+",
            "-",
            title.lower().replace("'", "").replace("\u2019", ""),
        ).strip("-")
        if not slug_id:
            slug_id = str(detail.get("slug") or "").strip()
        if not slug_id or slug_id in seen_ids:
            continue
        seen_ids.add(slug_id)

        raw_date = detail.get("last_updated") or detail.get("created_at") or hit.get("last_updated")
        date_iso = _normalize_gw_date(raw_date if isinstance(raw_date, str) else "")
        faction = _infer_download_faction(hit, detail, title)
        url = _build_asset_url(file_name, assets_base_url=assets_base_url)

        items.append(
            RawDownloadItem(
                id=slug_id,
                name=title,
                faction=faction,
                category=cats[0] if cats else "",
                url=url,
                date=date_iso,
            )
        )

    items.sort(key=lambda x: (x.faction, x.id, x.name))
    return items


def fetch_downloads_index(
    *,
    api_url: str = GW_DOWNLOADS_API_URL,
    assets_base_url: str = GW_ASSETS_BASE_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    user_agent: str = USER_AGENT,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[RawDownloadItem]:
    """Fetch all tracked 40K rules PDF descriptors from GW's downloads search API."""
    all_hits: list[dict[str, Any]] = []
    page = 0

    while True:
        payload_dict: dict[str, Any] = {
            "index": "downloads_v2",
            "searchTerm": "",
            "gameSystem": "warhammer-40000",
            "language": "english",
        }
        if page > 0:
            payload_dict["page"] = page

        payload = json.dumps(payload_dict).encode("utf-8")
        attempts = max(1, 1 + retries)
        last_err: Exception | None = None
        parsed_page: dict[str, Any] | None = None

        for attempt in range(attempts):
            req = urllib.request.Request(
                api_url,
                data=payload,
                headers={
                    "User-Agent": user_agent,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    if status and int(status) >= 400:
                        raise GWFetchError(f"HTTP {status} fetching {api_url}")
                    data = json.loads(resp.read().decode("utf-8"))
                    if not isinstance(data, dict) or not isinstance(data.get("hits"), list):
                        raise GWFetchError(f"Unexpected JSON schema from {api_url}")
                    parsed_page = data
                    break
            except urllib.error.HTTPError as exc:
                last_err = GWFetchError(f"HTTP {exc.code} fetching {api_url}: {exc.reason}")
                if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 >= attempts:
                    raise last_err from exc
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_err = GWFetchError(f"Error fetching {api_url}: {exc}")
                if attempt + 1 >= attempts:
                    raise last_err from exc
            except GWFetchError as exc:
                last_err = exc
                if attempt + 1 >= attempts:
                    raise
            sleep_fn(1.0 * (attempt + 1))

        if parsed_page is None:
            raise last_err or GWFetchError(f"Failed to fetch {api_url}")

        hits = parsed_page.get("hits") or []
        all_hits.extend(h for h in hits if isinstance(h, dict))
        total_pages = int(parsed_page.get("totalPages") or 1)
        page += 1
        if page >= total_pages or not hits:
            break

    return parse_downloads_api_hits(all_hits, assets_base_url=assets_base_url)


def fetch_document_fingerprint(
    url: str,
    *,
    existing: DocumentRecord | None = None,
    date: str = "",
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    user_agent: str = USER_AGENT,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, str, int | None]:
    """Return (sha256_hash, etag, content_length) for a PDF URL.

    Issues an HTTP HEAD first; if `existing` matches URL, date, strong ETag, and
    Content-Length and already has a `sha256:` digest, reuses it without
    re-downloading multi-megabyte unchanged PDFs. Otherwise streams GET in 64KB
    chunks to compute the exact `sha256:<hex>` content digest.
    """
    attempts = max(1, 1 + retries)
    etag = ""
    content_length: int | None = None

    # 1. Polite HEAD check
    for attempt in range(attempts):
        req = urllib.request.Request(
            url,
            method="HEAD",
            headers={"User-Agent": user_agent, "Accept": "application/pdf,*/*;q=0.8"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_etag = (resp.headers.get("ETag") or "").strip().strip('"')
                if raw_etag and not raw_etag.startswith("W/"):
                    etag = raw_etag
                raw_len = resp.headers.get("Content-Length")
                if raw_len and raw_len.strip().isdigit():
                    content_length = int(raw_len.strip())
                break
        except urllib.error.HTTPError as exc:
            if exc.code == 405:
                # Server doesn't allow HEAD; fall through to streaming GET
                break
            if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 >= attempts:
                raise GWFetchError(f"HTTP {exc.code} checking {url}: {exc.reason}") from exc
            sleep_fn(1.0 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt + 1 >= attempts:
                raise GWFetchError(f"Network error checking {url}: {exc}") from exc
            sleep_fn(1.0 * (attempt + 1))

    if (
        existing is not None
        and existing.url == url
        and existing.date == date
        and existing.hash.startswith("sha256:")
        and etag
        and existing.etag == etag
        and content_length is not None
        and existing.content_length == content_length
    ):
        return existing.hash, etag, content_length

    # 2. Streaming GET to compute true SHA-256 content hash
    last_err: Exception | None = None
    for attempt in range(attempts):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": user_agent, "Accept": "application/pdf,*/*;q=0.8"},
        )
        try:
            with urllib.request.urlopen(req, timeout=max(timeout, 60)) as resp:
                raw_etag = (resp.headers.get("ETag") or "").strip().strip('"')
                if raw_etag and not raw_etag.startswith("W/"):
                    etag = raw_etag
                hasher = hashlib.sha256()
                total_bytes = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    total_bytes += len(chunk)
                return f"sha256:{hasher.hexdigest()}", etag, total_bytes
        except urllib.error.HTTPError as exc:
            last_err = GWFetchError(f"HTTP {exc.code} downloading {url}: {exc.reason}")
            if exc.code not in (429, 500, 502, 503, 504) or attempt + 1 >= attempts:
                raise last_err from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = GWFetchError(f"Network error downloading {url}: {exc}")
            if attempt + 1 >= attempts:
                raise last_err from exc
        sleep_fn(1.0 * (attempt + 1))

    raise last_err or GWFetchError(f"Failed to download {url}")
