"""Startup reconciler — orphan-cleanup of broker vs local state (Phase 4)."""

from __future__ import annotations


def reconcile() -> None:
    """Reconcile open positions / orders with broker on startup."""
    raise NotImplementedError("Phase 4")
