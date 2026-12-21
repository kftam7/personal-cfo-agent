from __future__ import annotations

from core.pipeline import apply_decisions
from core.state import ReconciliationState
from db import repository


def human_review_node(state: ReconciliationState) -> ReconciliationState:
    """Runs only after the graph resumes past interrupt_before."""
    decisions = state.get("decisions") or {}
    if not decisions:
        pending = repository.list_pending(state["tenant_id"])
        if pending:
            raise RuntimeError("Human review is required before ledger writes.")
    return {"status": "reviewed"}


def persist_node(state: ReconciliationState) -> ReconciliationState:
    apply_decisions(state["tenant_id"], state.get("decisions") or {}, state.get("actor", "user"))
    return {"status": "posted"}
