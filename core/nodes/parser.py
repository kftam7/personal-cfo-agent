from __future__ import annotations

from pathlib import Path

from core.pipeline import ingest_files
from core.state import ReconciliationState


def parse_node(state: ReconciliationState) -> ReconciliationState:
    paths = [Path(path) for path in state.get("file_paths", [])]
    extracted, skipped = ingest_files(
        state["tenant_id"],
        state["run_id"],
        paths,
        state.get("actor", "system"),
        allow_llm=bool(state.get("allow_llm")),
    )
    return {"extracted": extracted, "skipped_files": skipped, "status": "parsed"}
