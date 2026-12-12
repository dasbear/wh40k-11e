"""HTTP fetcher for GW 40k faction points pages (stdlib only)."""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from typing import Callable

from .config import DEFAULT_RETRIES, DEFAULT_TIMEOUT_SECONDS, GW_BASE_URL, USER_AGENT


class GWFetchError(RuntimeError):
    """Raised when a GW faction page cannot be fetched or returns a soft error."""


# Markers commonly seen on HTTP 200 soft-error / challenge pages when GW's site
# fails to serve an actual faction points page.
_SOFT_ERROR_MARKERS: tuple[str, ...] = (
    "this page could not be found",
    "404: this page could not be found",
    "application error: a client-side exception",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "service temporarily unavailable",
)


def _looks_like_soft_error(html: str) -> str | None:
    stripped = html.strip()
    if not stripped:
        return "empty response body"
    lower = stripped.lower()
    has_gw_markers = ("<h3" in lower) and ("pts" in lower)
    if not has_gw_markers:
        for marker in _SOFT_ERROR_MARKERS:
            if marker in lower:
                return f"soft-error HTTP 200 page detected ({marker!r})"
    return None


def fetch_faction_page(
    slug: str,
    *,
    base_url: str = GW_BASE_URL,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    retries: int = DEFAULT_RETRIES,
    user_agent: str = USER_AGENT,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Fetch a single GW faction points page HTML with browser UA, timeout, and retry."""
    url = f"{base_url.rstrip('/')}/{slug.lstrip('/')}"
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
            # Retry transient server/rate-limit errors; don't retry 404/403/400.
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
