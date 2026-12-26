"""Read-only ledger queries. Each tool uses the personal tenant and existing repository reads."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from db import repository
from expenses.report import build_monthly_report

PENDING_FIELDS = (
    "id",
    "occurred_at",
    "merchant_normalized",
    "description",
    "amount",
    "currency",
    "amount_base",
    "category",
    "account",
    "classification",
    "citation",
    "status",
)
LEDGER_FIELDS = PENDING_FIELDS + ("include_in_expenses",)
AUDIT_FIELDS = ("id", "action", "entity_type", "entity_id", "actor", "detail", "created_at")
SNAPSHOT_FIELDS = (
    "id",
    "as_of",
    "account",
    "market_value_base",
    "cost_basis_base",
    "cash_base",
    "realized_pnl_base",
    "unrealized_pnl_base",
    "currency",
    "citation",
)
HOLDING_FIELDS = (
    "symbol",
    "name",
    "asset_class",
    "quantity",
    "price",
    "cost_price",
    "currency",
    "market_value_base",
    "cost_basis_base",
    "citation",
    "account",
)


def tenant_id() -> str:
    repository.init_db()
    return str(repository.get_tenant()["id"])


def get_monthly_expense_report(year: int, month: int) -> dict:
    """Return the monthly expense report built from approved ledger rows."""
    if month < 1 or month > 12:
        raise ValueError("Month must be between 1 and 12")
    current_tenant = tenant_id()
    current = repository.list_ledger(current_tenant, year, month)
    prior_month = month - 1 or 12
    prior_year = year if month > 1 else year - 1
    prior = repository.list_ledger(current_tenant, prior_year, prior_month)
    report = build_monthly_report(current, prior, year, month)
    report.pop("markdown", None)
    return _public(report)


def list_pending_proposals() -> list[dict]:
    """List expense and wealth cards waiting for a human decision."""
    current_tenant = tenant_id()
    expenses = [_pick(row, PENDING_FIELDS) for row in repository.list_pending(current_tenant)]
    wealth = [
        {
            "id": str(row["id"]),
            "account": row["account"],
            "as_of": str(row["as_of"]),
            "status": row["status"],
            "citation": row["citation"],
        }
        for row in repository.list_wealth_pending(current_tenant)
    ]
    return [{"desk": "expense", **row} for row in expenses] + [{"desk": "wealth", **row} for row in wealth]


def get_portfolio_snapshot() -> dict:
    """Return the latest approved snapshot for each account, with holdings."""
    current_tenant = tenant_id()
    snapshots = repository.list_snapshots(current_tenant)
    latest: dict[str, dict] = {}
    for row in snapshots:
        latest[row["account"]] = row
    accounts = []
    for row in sorted(latest.values(), key=lambda item: (str(item["as_of"]), item["account"])):
        holdings = []
        for holding in repository.list_holdings(str(row["id"])):
            holdings.append(_pick({**holding, "account": row["account"]}, HOLDING_FIELDS))
        accounts.append({**_pick(row, SNAPSHOT_FIELDS), "holdings": holdings})
    return {"accounts": accounts}


def search_transactions(
    merchant: str = "",
    category: str = "",
    year: int | None = None,
    month: int | None = None,
    limit: int = 50,
) -> list[dict]:
    """Search approved ledger rows by merchant, category, and month."""
    if (year is None) != (month is None):
        raise ValueError("Pass both year and month, or neither")
    if month is not None and (month < 1 or month > 12):
        raise ValueError("Month must be between 1 and 12")
    rows = repository.list_ledger(tenant_id(), year, month)
    merchant_query = merchant.strip().lower()
    category_query = category.strip().lower()
    matched = []
    for row in rows:
        if merchant_query and merchant_query not in str(row["merchant_normalized"]).lower():
            continue
        if category_query and category_query != str(row["category"]).lower():
            continue
        matched.append(_pick(row, LEDGER_FIELDS))
        if len(matched) >= max(1, min(limit, 200)):
            break
    return matched


def get_audit_log(limit: int = 50, scope: str = "") -> list[dict]:
    """Return recent audit entries. Scope may be expense, wealth, or empty for both."""
    chosen = scope.strip().lower() or None
    if chosen not in {None, "expense", "wealth"}:
        raise ValueError("Scope must be expense, wealth, or empty")
    rows = repository.list_audit(tenant_id(), limit=max(1, min(limit, 200)), scope=chosen)
    return [_pick(row, AUDIT_FIELDS) for row in rows]


def _pick(row: dict, fields: tuple[str, ...]) -> dict:
    return {field: _public(row.get(field)) for field in fields if field in row or field == "account"}


def _public(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _public(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value
