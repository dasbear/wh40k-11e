"""GW reconciliation pass for wh40k-11e BSData JSON catalogues."""

from __future__ import annotations

__all__ = ["evaluate_overlay_verdicts", "load_source_verdicts", "run_reconcile"]

from .reconciler import run_reconcile
from .verdicts import evaluate_overlay_verdicts, load_source_verdicts
