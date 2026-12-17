"""Read-only per-entry overlay verdict evaluation and state-file I/O.

Evaluates `overlay.json` entries against an arbitrary catalogue directory (typically
the fresh raw Wahapedia build before `gw_reconcile` mutates it) and records each
entry's source verdict (`applied` | `noop` | `error`) keyed by the canonical
`overlay_entry_key` identity shared with `tools/errata_check`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import DEFAULT_OVERLAY_PATH
from .overlay import (
    OverlayEntry,
    apply_overlay_entry,
    load_gs_categories,
    load_overlay,
)

SOURCE_VERDICTS_SCHEMA_VERSION = 1
VALID_VERDICT_STATUSES: frozenset[str] = frozenset({"applied", "noop", "error"})


class SourceVerdictsError(ValueError):
    """Raised when a source_verdicts.json file is malformed or fails schema validation."""


@dataclass(frozen=True)
class EntryVerdict:
    """Recorded source-evaluation verdict for one overlay entry."""

    key: str
    status: str  # "applied" | "noop" | "error"
    catalogue: str
    kind: str
    entry: str
    field: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "status": self.status,
            "catalogue": self.catalogue,
            "kind": self.kind,
            "entry": self.entry,
            "field": self.field,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class SourceVerdictsReport:
    """Full schema-versioned source verdicts snapshot."""

    schema_version: int
    wahapedia_last_update: str
    verdicts: dict[str, EntryVerdict]

    def counts(self) -> dict[str, int]:
        return {
            "total": len(self.verdicts),
            "applied": sum(1 for v in self.verdicts.values() if v.status == "applied"),
            "noop": sum(1 for v in self.verdicts.values() if v.status == "noop"),
            "error": sum(1 for v in self.verdicts.values() if v.status == "error"),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "wahapedia_last_update": self.wahapedia_last_update,
            "summary": self.counts(),
            "verdicts": {k: self.verdicts[k].to_dict() for k in sorted(self.verdicts)},
        }


def read_wahapedia_last_update(
    catalogue_dir: Path, state_file: Path | None = None
) -> str:
    """Read `wahapedia_last_update` from `.wahapedia-state.json` if available."""
    path = state_file if state_file is not None else (catalogue_dir / ".wahapedia-state.json")
    if not path.exists():
        return ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(raw, dict):
        return ""
    val = raw.get("wahapedia_last_update")
    return val.strip() if isinstance(val, str) else ""


def _evaluate_single_entry(
    ov: OverlayEntry,
    catalogue_dir: Path,
    raw_text_cache: dict[str, tuple[str | None, str | None]],
    gs_categories: dict[str, tuple[str, str]],
) -> EntryVerdict:
    key = ov.entry_key()
    field_lbl = ov.field_label()

    if ov.catalogue not in raw_text_cache:
        cat_path = catalogue_dir / ov.catalogue
        if not cat_path.exists():
            raw_text_cache[ov.catalogue] = (
                None,
                f"Overlay target catalogue does not exist: {ov.catalogue!r} (in {catalogue_dir})",
            )
        else:
            try:
                raw_text_cache[ov.catalogue] = (cat_path.read_text(encoding="utf-8"), None)
            except OSError as exc:
                raw_text_cache[ov.catalogue] = (
                    None,
                    f"Failed to read catalogue {ov.catalogue!r}: {exc}",
                )

    raw_text, read_err = raw_text_cache[ov.catalogue]
    if read_err is not None or raw_text is None:
        return EntryVerdict(
            key=key,
            status="error",
            catalogue=ov.catalogue,
            kind=ov.kind,
            entry=ov.entry,
            field=field_lbl,
            detail=read_err or f"Catalogue {ov.catalogue!r} unavailable",
        )

    try:
        # Fresh parse per entry guarantees complete isolation without mutating disk or siblings.
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return EntryVerdict(
            key=key,
            status="error",
            catalogue=ov.catalogue,
            kind=ov.kind,
            entry=ov.entry,
            field=field_lbl,
            detail=f"Overlay target catalogue {ov.catalogue!r} is invalid JSON: {exc}",
        )

    if not isinstance(data, dict) or not isinstance(data.get("catalogue"), dict):
        return EntryVerdict(
            key=key,
            status="error",
            catalogue=ov.catalogue,
            kind=ov.kind,
            entry=ov.entry,
            field=field_lbl,
            detail=f"Overlay target catalogue {ov.catalogue!r} missing top-level 'catalogue' object",
        )

    try:
        outcome, _changed = apply_overlay_entry(ov, data, gs_categories=gs_categories)
    except Exception as exc:  # pragma: no cover - defensive isolation
        return EntryVerdict(
            key=key,
            status="error",
            catalogue=ov.catalogue,
            kind=ov.kind,
            entry=ov.entry,
            field=field_lbl,
            detail=f"Unexpected error evaluating entry: {exc}",
        )

    status = outcome.status if outcome.status in VALID_VERDICT_STATUSES else "error"
    return EntryVerdict(
        key=key,
        status=status,
        catalogue=ov.catalogue,
        kind=ov.kind,
        entry=ov.entry,
        field=field_lbl,
        detail=outcome.detail,
    )


def evaluate_overlay_verdicts(
    *,
    catalogue_dir: Path,
    overlay_path: Path = DEFAULT_OVERLAY_PATH,
    wahapedia_last_update: str | None = None,
    state_file: Path | None = None,
) -> SourceVerdictsReport:
    """Evaluate every entry in `overlay_path` against `catalogue_dir` without writing catalogues.

    Raises `OverlayConfigError` only if `overlay_path` itself is missing or malformed.
    Per-entry evaluation failures (missing catalogue/target, guard mismatch, band mismatch,
    etc.) are recorded as status='error' so callers can capture partial results without aborting.
    """
    catalogue_dir = catalogue_dir.resolve()
    overlay_entries = load_overlay(overlay_path)
    gs_categories = load_gs_categories(catalogue_dir) if overlay_entries else {}
    stamp = (
        wahapedia_last_update
        if wahapedia_last_update is not None
        else read_wahapedia_last_update(catalogue_dir, state_file=state_file)
    )

    raw_text_cache: dict[str, tuple[str | None, str | None]] = {}
    verdicts: dict[str, EntryVerdict] = {}
    for ov in overlay_entries:
        verdict = _evaluate_single_entry(ov, catalogue_dir, raw_text_cache, gs_categories)
        verdicts[verdict.key] = verdict

    sorted_verdicts = {k: verdicts[k] for k in sorted(verdicts)}
    return SourceVerdictsReport(
        schema_version=SOURCE_VERDICTS_SCHEMA_VERSION,
        wahapedia_last_update=stamp,
        verdicts=sorted_verdicts,
    )


def write_source_verdicts(report: SourceVerdictsReport, output_path: Path) -> Path:
    """Write `SourceVerdictsReport` as deterministic, diff-friendly JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return output_path


def load_source_verdicts(path: Path) -> SourceVerdictsReport:
    """Load and validate a `source_verdicts.json` state file."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SourceVerdictsError(f"Malformed source verdicts JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise SourceVerdictsError(f"Failed to read source verdicts file {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise SourceVerdictsError(f"{path}: expected top-level JSON object")

    if raw.get("schemaVersion") != SOURCE_VERDICTS_SCHEMA_VERSION:
        raise SourceVerdictsError(
            f"{path}: expected schemaVersion == {SOURCE_VERDICTS_SCHEMA_VERSION}, "
            f"got {raw.get('schemaVersion')!r}"
        )

    stamp = raw.get("wahapedia_last_update", "")
    if not isinstance(stamp, str):
        raise SourceVerdictsError(f"{path}: 'wahapedia_last_update' must be a string")

    raw_verdicts = raw.get("verdicts")
    if not isinstance(raw_verdicts, dict):
        raise SourceVerdictsError(f"{path}: 'verdicts' must be a JSON object")

    verdicts: dict[str, EntryVerdict] = {}
    for key, item in raw_verdicts.items():
        if not isinstance(key, str) or not key.strip():
            raise SourceVerdictsError(f"{path}: verdict key must be a non-empty string")
        if not isinstance(item, dict):
            raise SourceVerdictsError(f"{path}: verdict for {key!r} must be an object")
        status = item.get("status")
        if not isinstance(status, str) or status not in VALID_VERDICT_STATUSES:
            raise SourceVerdictsError(
                f"{path}: verdict for {key!r} has invalid status {status!r}; "
                f"expected one of {sorted(VALID_VERDICT_STATUSES)}"
            )
        verdicts[key] = EntryVerdict(
            key=key,
            status=status,
            catalogue=str(item.get("catalogue", "")),
            kind=str(item.get("kind", "")),
            entry=str(item.get("entry", "")),
            field=str(item.get("field", "")),
            detail=str(item.get("detail", "")),
        )

    return SourceVerdictsReport(
        schema_version=SOURCE_VERDICTS_SCHEMA_VERSION,
        wahapedia_last_update=stamp,
        verdicts={k: verdicts[k] for k in sorted(verdicts)},
    )


def format_verdicts_summary(report: SourceVerdictsReport) -> str:
    """Format a concise human-readable summary of evaluated source verdicts."""
    c = report.counts()
    lines = [
        "Overlay Source Verdicts Summary:",
        f"  Wahapedia stamp : {report.wahapedia_last_update or '(unknown)'}",
        f"  Entries checked : {c['total']}",
        f"  Applied         : {c['applied']}",
        f"  Noop            : {c['noop']}",
        f"  Error           : {c['error']}",
    ]
    return "\n".join(lines)
