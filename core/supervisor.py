"""Route a desk run to the next specialist. Routing does not calculate amounts."""

from __future__ import annotations

from langgraph.graph import END

from core.state import ReconciliationState
from wealth.graph_state import WealthState


def route_expense(state: ReconciliationState) -> str:
    status = state.get("status") or ""
    if status == "":
        return "parser"
    if status == "parsed":
        return "matcher"
    if status == "awaiting_review":
        return "human_review"
    if status == "reviewed":
        return "persist"
    if status == "posted":
        return "reporter"
    return END


def route_wealth(state: WealthState) -> str:
    status = state.get("status") or ""
    if status == "":
        return "parser"
    if status == "parsed":
        return "wealth_analyst"
    if status == "analyzed":
        return "human_review"
    if status == "reviewed":
        return "persist"
    return END


def expense_supervisor(state: ReconciliationState) -> ReconciliationState:
    return {}


def wealth_supervisor(state: WealthState) -> WealthState:
    return {}
