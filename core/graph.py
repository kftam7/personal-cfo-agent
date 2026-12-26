"""Expense supervisor graph. Specialists run in order and pause for a human decision."""

from __future__ import annotations

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from core.nodes.approver import human_review_node, persist_node
from core.nodes.matcher_agent import matcher_agent
from core.nodes.parser_agent import parser_agent
from core.nodes.reporter_agent import reporter_agent
from core.state import ReconciliationState
from core.supervisor import expense_supervisor, route_expense
from db import repository

_CHECKPOINTER = MemorySaver()
_GRAPH = None


def build_graph():
    graph = StateGraph(ReconciliationState)
    graph.add_node("supervisor", expense_supervisor)
    graph.add_node("parser", parser_agent)
    graph.add_node("matcher", matcher_agent)
    graph.add_node("human_review", human_review_node)
    graph.add_node("persist", persist_node)
    graph.add_node("reporter", reporter_agent)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        route_expense,
        {
            "parser": "parser",
            "matcher": "matcher",
            "human_review": "human_review",
            "persist": "persist",
            "reporter": "reporter",
            END: END,
        },
    )
    graph.add_edge("parser", "supervisor")
    graph.add_edge("matcher", "supervisor")
    graph.add_edge("human_review", "supervisor")
    graph.add_edge("persist", "supervisor")
    graph.add_edge("reporter", "supervisor")
    # Pause before any human decision is applied or any ledger row is written.
    return graph.compile(checkpointer=_CHECKPOINTER, interrupt_before=["human_review"])


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


def start_expense_run(file_paths: list[str], actor: str = "user", allow_llm: bool = False) -> dict:
    repository.init_db()
    tenant = repository.get_tenant()
    run = repository.create_run(str(tenant["id"]), {"file_paths": file_paths})
    run_id = str(run["id"])
    config = {"configurable": {"thread_id": run_id}}
    state = {
        "tenant_id": str(tenant["id"]),
        "run_id": run_id,
        "actor": actor,
        "file_paths": file_paths,
        "allow_llm": allow_llm,
        "decisions": {},
        "errors": [],
    }
    result = get_graph().invoke(state, config)
    snapshot = get_graph().get_state(config)
    repository.update_run(run_id, "awaiting_review", dict(snapshot.values))
    return {
        "run_id": run_id,
        "status": "awaiting_review",
        "skipped_files": result.get("skipped_files", []),
        "pending": repository.list_pending(str(tenant["id"])),
        "next": list(snapshot.next),
    }


def resume_expense_run(run_id: str, decisions: dict[str, str], actor: str = "user") -> dict:
    tenant = repository.get_tenant()
    config = {"configurable": {"thread_id": run_id}}
    graph = get_graph()
    snapshot = graph.get_state(config)
    if snapshot.next:
        graph.update_state(config, {"decisions": decisions, "actor": actor})
        result = graph.invoke(None, config)
    else:
        # Browser refresh can drop the in-memory checkpoint. Pending rows stay in
        # PostgreSQL, and the same approval rules still gate every ledger write.
        from core.pipeline import apply_decisions
        from core.nodes.reporter import report_node

        apply_decisions(str(tenant["id"]), decisions, actor)
        result = report_node({"tenant_id": str(tenant["id"]), "run_id": run_id})
    repository.update_run(run_id, result.get("status", "reported"), dict(result))
    return {
        "run_id": run_id,
        "status": result.get("status"),
        "report": result.get("report") or {},
        "pending": repository.list_pending(str(tenant["id"])),
    }
