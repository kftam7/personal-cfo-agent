from __future__ import annotations

from typing import Any, TypedDict


class ReconciliationState(TypedDict, total=False):
    tenant_id: str
    run_id: str
    actor: str
    file_paths: list[str]
    allow_llm: bool
    skipped_files: list[dict[str, Any]]
    extracted: list[dict[str, Any]]
    proposals: list[dict[str, Any]]
    decisions: dict[str, str]
    report: dict[str, Any]
    errors: list[str]
    status: str
