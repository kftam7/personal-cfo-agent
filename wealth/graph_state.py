"""Shared state for the wealth supervisor graph."""

from __future__ import annotations

from typing import Any, TypedDict


class WealthState(TypedDict, total=False):
    tenant_id: str
    actor: str
    file_paths: list[str]
    auto_approve: bool
    proposal_ids: list[str]
    skipped: list[str]
    decision: str
    proposal_id: str
    analysis: list[dict[str, Any]]
    status: str
