from __future__ import annotations

from core.state import ReconciliationState
from db import repository
from expenses.report import build_monthly_report


def report_node(state: ReconciliationState) -> ReconciliationState:
    tenant_id = state["tenant_id"]
    ledger = repository.list_ledger(tenant_id)
    if not ledger:
        return {"report": {}, "status": "reported"}
    latest = max(row["occurred_at"] for row in ledger)
    year, month = latest.year, latest.month
    current = repository.list_ledger(tenant_id, year, month)
    prior_month = month - 1 or 12
    prior_year = year if month > 1 else year - 1
    prior = repository.list_ledger(tenant_id, prior_year, prior_month)
    report = build_monthly_report(current, prior, year, month)
    repository.save_report(tenant_id, year, month, report, report["markdown"])
    return {"report": report, "status": "reported"}
