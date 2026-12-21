from __future__ import annotations

from core.pipeline import build_proposals
from core.state import ReconciliationState


def match_node(state: ReconciliationState) -> ReconciliationState:
    proposals = build_proposals(
        state["tenant_id"],
        state["run_id"],
        state.get("extracted", []),
        state.get("actor", "system"),
    )
    return {"proposals": [_public(row) for row in proposals], "status": "awaiting_review"}


def _public(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "classification": row["classification"],
        "citation": row["citation"],
        "merchant": row["merchant_normalized"],
    }
