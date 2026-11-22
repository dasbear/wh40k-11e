"""Fetch and load Wahapedia 11th Edition pipe-delimited CSV exports."""

from __future__ import annotations

import csv
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import WAHAPEDIA_BASE_URL, WAHAPEDIA_CSV_FILES

USER_AGENT = "wh40k-11e-wahapedia-sync/1.0 (+https://wahapedia.ru)"
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 2.0


@dataclass
class WahapediaDataset:
    last_update: str
    factions: list[dict[str, str]]
    sources: list[dict[str, str]]
    datasheets: list[dict[str, str]]
    datasheets_abilities: list[dict[str, str]]
    datasheets_keywords: list[dict[str, str]]
    datasheets_models: list[dict[str, str]]
    datasheets_options: list[dict[str, str]]
    datasheets_wargear: list[dict[str, str]]
    datasheets_unit_composition: list[dict[str, str]]
    datasheets_models_cost: list[dict[str, str]]
    datasheets_stratagems: list[dict[str, str]]
    datasheets_enhancements: list[dict[str, str]]
    datasheets_detachment_abilities: list[dict[str, str]]
    datasheets_leader: list[dict[str, str]]
    stratagems: list[dict[str, str]]
    abilities: list[dict[str, str]]
    enhancements: list[dict[str, str]]
    enhancements_wargear: list[dict[str, str]]
    detachment_abilities: list[dict[str, str]]
    detachments: list[dict[str, str]]
    detachments_chapter_dp: list[dict[str, str]]


def _http_get_bytes(
    url: str,
    timeout: int = 30,
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF_SECONDS,
) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500 and exc.code != 429:
                raise
            if attempt < retries:
                time.sleep(backoff * (2 ** (attempt - 1)))
    assert last_exc is not None
    raise last_exc


def fetch_remote_last_update(base_url: str = WAHAPEDIA_BASE_URL, timeout: int = 30) -> str:
    """Fetch only Last_update.csv and return the timestamp string."""
    url = f"{base_url.rstrip('/')}/Last_update.csv"
    raw = _http_get_bytes(url, timeout=timeout).decode("utf-8-sig")
    rows = _parse_pipe_csv_text(raw)
    if not rows:
        raise ValueError("Wahapedia Last_update.csv returned no rows")
    return rows[0].get("last_update", "").strip()


def download_all_csvs(
    cache_dir: Path,
    base_url: str = WAHAPEDIA_BASE_URL,
    timeout: int = 30,
) -> str:
    """Download all Wahapedia 11e CSV files into cache_dir and return last_update."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    for filename in WAHAPEDIA_CSV_FILES:
        url = f"{base_url.rstrip('/')}/{filename}"
        data = _http_get_bytes(url, timeout=timeout)
        (cache_dir / filename).write_bytes(data)

    rows = read_pipe_csv(cache_dir / "Last_update.csv")
    return rows[0].get("last_update", "").strip() if rows else ""


def _parse_pipe_csv_text(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(text.splitlines(), delimiter="|")
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned: dict[str, str] = {}
        for k, v in raw_row.items():
            if not k:
                continue
            cleaned[k.strip()] = (v or "").strip()
        if cleaned:
            rows.append(cleaned)
    return rows


def read_pipe_csv(path: Path) -> list[dict[str, str]]:
    """Read a Wahapedia pipe-delimited UTF-8 CSV cleanly, stripping trailing empty columns."""
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="|")
        rows: list[dict[str, str]] = []
        for raw_row in reader:
            cleaned: dict[str, str] = {}
            for k, v in raw_row.items():
                if not k:
                    continue
                cleaned[k.strip()] = (v or "").strip()
            if cleaned:
                rows.append(cleaned)
        return rows


def load_dataset(cache_dir: Path) -> WahapediaDataset:
    """Load all 22 Wahapedia CSV tables from cache_dir."""
    last_rows = read_pipe_csv(cache_dir / "Last_update.csv")
    last_update = last_rows[0].get("last_update", "") if last_rows else ""

    def load_opt(filename: str) -> list[dict[str, str]]:
        p = cache_dir / filename
        return read_pipe_csv(p) if p.exists() else []

    return WahapediaDataset(
        last_update=last_update,
        factions=read_pipe_csv(cache_dir / "Factions.csv"),
        sources=read_pipe_csv(cache_dir / "Source.csv"),
        datasheets=read_pipe_csv(cache_dir / "Datasheets.csv"),
        datasheets_abilities=read_pipe_csv(cache_dir / "Datasheets_abilities.csv"),
        datasheets_keywords=read_pipe_csv(cache_dir / "Datasheets_keywords.csv"),
        datasheets_models=read_pipe_csv(cache_dir / "Datasheets_models.csv"),
        datasheets_options=read_pipe_csv(cache_dir / "Datasheets_options.csv"),
        datasheets_wargear=read_pipe_csv(cache_dir / "Datasheets_wargear.csv"),
        datasheets_unit_composition=read_pipe_csv(
            cache_dir / "Datasheets_unit_composition.csv"
        ),
        datasheets_models_cost=read_pipe_csv(cache_dir / "Datasheets_models_cost.csv"),
        datasheets_stratagems=load_opt("Datasheets_stratagems.csv"),
        datasheets_enhancements=load_opt("Datasheets_enhancements.csv"),
        datasheets_detachment_abilities=load_opt("Datasheets_detachment_abilities.csv"),
        datasheets_leader=load_opt("Datasheets_leader.csv"),
        stratagems=load_opt("Stratagems.csv"),
        abilities=read_pipe_csv(cache_dir / "Abilities.csv"),
        enhancements=load_opt("Enhancements.csv"),
        enhancements_wargear=load_opt("Enhancements_wargear.csv"),
        detachment_abilities=load_opt("Detachment_abilities.csv"),
        detachments=load_opt("Detachments.csv"),
        detachments_chapter_dp=load_opt("Detachments_chapter_dp.csv"),
    )
