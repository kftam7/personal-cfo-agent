"""LangGraph flow for brokerage statements. Snapshot writes wait for a human decision."""

from __future__ import annotations

from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from wealth.service import DEMO_WEALTH_BASELINE, approve_wealth_proposal, reject_wealth_proposal, start_wealth_run
from db import repository

_CHECKPOINTER = MemorySaver()
_GRAPH = None


class WealthState(TypedDict, total=False):
    tenant_id: str
    actor: str
    file_paths: list[str]
    auto_approve: bool
    proposal_ids: list[str]
    skipped: list[str]
    decision: str
    proposal_id: str


def build_graph():
    graph = StateGraph(WealthState)
    graph.add_node("parse", _parse)
    graph.add_node("review", _review)
    graph.add_node("persist", _persist)
    graph.add_edge(START, "parse")
    graph.add_edge("parse", "review")
    graph.add_edge("review", "persist")
    graph.add_edge("persist", END)
    return graph.compile(checkpointer=_CHECKPOINTER, interrupt_before=["persist"])


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


def start_wealth_review(file_paths: list[str], actor: str = "user", auto_approve: bool = False) -> dict:
    tenant = repository.get_tenant()
    if auto_approve:
        return start_wealth_run([Path(path) for path in file_paths], actor or DEMO_WEALTH_BASELINE, auto_approve=True)
    before = {str(row["id"]) for row in repository.list_wealth_pending(str(tenant["id"]))}
    config = {"configurable": {"thread_id": f"wealth-{uuid4()}"}}
    state = {
        "tenant_id": str(tenant["id"]),
        "actor": actor,
        "file_paths": file_paths,
        "auto_approve": False,
    }
    result = get_graph().invoke(state, config)
    pending = repository.list_wealth_pending(str(tenant["id"]))
    created = [row for row in pending if str(row["id"]) not in before]
    return {"created": created, "pending": pending, "skipped": result.get("skipped") or []}


def decide_wealth_proposal(proposal_id: str, decision: str, actor: str = "user") -> None:
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    if decision == "approved":
        approve_wealth_proposal(tenant_id, proposal_id, actor)
    elif decision == "rejected":
        reject_wealth_proposal(tenant_id, proposal_id, actor)
    else:
        raise ValueError("Choose approve or reject")


def _parse(state: WealthState) -> WealthState:
    result = start_wealth_run([Path(path) for path in state["file_paths"]], state.get("actor", "user"), auto_approve=False)
    return {"proposal_ids": [str(row["id"]) for row in result["created"]], "skipped": result["skipped"]}


def _review(state: WealthState) -> WealthState:
    return state


def _persist(state: WealthState) -> WealthState:
    # The web approval route writes the decision. This node only runs after a resume.
    proposal_id = state.get("proposal_id")
    decision = state.get("decision")
    if proposal_id and decision:
        decide_wealth_proposal(proposal_id, decision, state.get("actor", "user"))
    return state
