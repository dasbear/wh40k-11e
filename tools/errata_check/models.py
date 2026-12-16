"""Core data structures for tools/errata_check."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class CheckerConfigError(ValueError):
    """Raised on malformed assertion JSON, detachment registry JSON, or baseline JSON."""


@dataclass(frozen=True)
class Finding:
    """One deterministic, diff-friendly checker finding (no timestamps)."""

    key: str
    check: str
    severity: str  # "error" | "warning" | "info"
    catalogue: str
    target: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.check, self.catalogue, self.target, self.key)

    def to_dict(self, *, baseline_reason: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "check": self.check,
            "severity": self.severity,
            "catalogue": self.catalogue,
            "target": self.target,
            "message": self.message,
        }
        if self.details:
            payload["details"] = self.details
        if baseline_reason is not None:
            payload["baseline_reason"] = baseline_reason
        return payload


@dataclass(frozen=True)
class BaselineEntry:
    """One committed baseline entry explaining a known-benign finding."""

    key: str
    check: str
    catalogue: str
    target: str
    reason: str

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.check, self.catalogue, self.target, self.key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "check": self.check,
            "catalogue": self.catalogue,
            "target": self.target,
            "reason": self.reason,
        }


@dataclass
class DriftReport:
    """Full structured output of an errata_check run."""

    catalogue_dir: str
    overlay_mode: str  # "disk" | "in-memory"
    new_findings: list[Finding] = field(default_factory=list)
    known_findings: list[tuple[Finding, str]] = field(default_factory=list)
    resolved_findings: list[BaselineEntry] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    phantom_census: dict[str, dict[str, Any]] = field(default_factory=dict)
    overlay_obsolete: list[dict[str, Any]] = field(default_factory=list)

    def summary_counts(self) -> dict[str, int]:
        by_check_new: dict[str, int] = {}
        for f in self.new_findings:
            by_check_new[f.check] = by_check_new.get(f.check, 0) + 1
        return {
            "total_findings": len(self.new_findings) + len(self.known_findings),
            "new_findings": len(self.new_findings),
            "known_findings": len(self.known_findings),
            "resolved_findings": len(self.resolved_findings),
            "overlay_obsolete": len(self.overlay_obsolete),
            "new_errors": sum(1 for f in self.new_findings if f.severity == "error"),
            "new_warnings": sum(1 for f in self.new_findings if f.severity == "warning"),
            "new_info": sum(1 for f in self.new_findings if f.severity == "info"),
        }
