"""Baseline loading, strict validation, and deterministic diffing."""

from __future__ import annotations

import json
from pathlib import Path

from .models import BaselineEntry, CheckerConfigError, Finding


def load_baseline(baseline_path: Path) -> list[BaselineEntry]:
    """Load and strictly validate tools/errata_check/baseline.json."""
    if not baseline_path.exists():
        raise CheckerConfigError(f"Baseline file not found: {baseline_path}")
    try:
        raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CheckerConfigError(f"Malformed baseline JSON in {baseline_path}: {exc}") from exc

    if not isinstance(raw, dict) or raw.get("schemaVersion") != 1:
        raise CheckerConfigError(f"{baseline_path}: expected object with schemaVersion == 1")
    items = raw.get("entries")
    if not isinstance(items, list):
        raise CheckerConfigError(f"{baseline_path}: 'entries' must be a list")

    entries: list[BaselineEntry] = []
    seen_keys: set[str] = set()
    for idx, item in enumerate(items):
        ctx = f"{baseline_path.name}#entries[{idx}]"
        if not isinstance(item, dict):
            raise CheckerConfigError(f"{ctx}: must be an object")
        for req in ("key", "check", "catalogue", "target", "reason"):
            val = item.get(req)
            if not isinstance(val, str) or not val.strip():
                raise CheckerConfigError(f"{ctx}: field {req!r} must be a non-empty string")
        key = item["key"].strip()
        if key in seen_keys:
            raise CheckerConfigError(f"{ctx}: duplicate baseline key {key!r}")
        seen_keys.add(key)
        entries.append(
            BaselineEntry(
                key=key,
                check=item["check"].strip(),
                catalogue=item["catalogue"].strip(),
                target=item["target"].strip(),
                reason=item["reason"].strip(),
            )
        )

    entries.sort(key=lambda e: e.sort_key())
    return entries


def diff_findings(
    findings: list[Finding],
    baseline: list[BaselineEntry],
) -> tuple[list[Finding], list[tuple[Finding, str]], list[BaselineEntry]]:
    """Partition findings against baseline into (new, known, resolved), stably sorted."""
    base_by_key = {b.key: b for b in baseline}
    current_keys: set[str] = set()

    new_findings: list[Finding] = []
    known_findings: list[tuple[Finding, str]] = []

    for f in sorted(findings, key=lambda x: x.sort_key()):
        current_keys.add(f.key)
        if f.key in base_by_key:
            known_findings.append((f, base_by_key[f.key].reason))
        else:
            new_findings.append(f)

    resolved_findings = sorted(
        (b for b in baseline if b.key not in current_keys),
        key=lambda b: b.sort_key(),
    )
    return new_findings, known_findings, resolved_findings
