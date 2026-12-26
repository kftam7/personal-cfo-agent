"""Wealth analysis specialist. Summarizes pending cards without writing a snapshot."""

from __future__ import annotations

from db import repository
from wealth.graph_state import WealthState


def wealth_analyst_node(state: WealthState) -> WealthState:
    pending = repository.list_wealth_pending(state["tenant_id"])
    notes = []
    for row in pending:
        payload = row.get("payload") or {}
        notes.append(
            {
                "account": row["account"],
                "as_of": str(row["as_of"]),
                "market_value_base": str(payload.get("market_value_base") or ""),
                "flags": payload.get("flags") or [],
            }
        )
    return {"analysis": notes, "status": "analyzed"}
