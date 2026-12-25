"""Ingest brokerage CSVs, pause for approval, and store snapshots."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

from core.money import cents, money, to_base
from db import repository
from phase2.accounting import apply_activity, opening_from_statement, value_snapshot
from phase2.parser import parse_wealth_bytes

DEMO_WEALTH_BASELINE = "demo_wealth_baseline"


def start_wealth_run(paths: list[Path], actor: str, auto_approve: bool = False) -> dict:
    uploads = [(path.name, path.read_bytes()) for path in paths]
    return start_wealth_uploads(uploads, actor, auto_approve=auto_approve)


def start_wealth_uploads(uploads: list[tuple[str, bytes]], actor: str, auto_approve: bool = False) -> dict:
    repository.init_db()
    tenant = repository.get_tenant()
    tenant_id = str(tenant["id"])
    created = []
    skipped = []
    for filename, raw in uploads:
        digest = hashlib.sha256(raw).hexdigest()
        existing = repository.find_source_file(tenant_id, digest)
        if existing and repository.wealth_proposal_for_source(str(existing["id"])):
            skipped.append(filename)
            continue
        statement = parse_wealth_bytes(raw, filename)
        for currency, rate in (statement.get("fx_rates") or {}).items():
            repository.upsert_fx_rate(
                tenant_id,
                currency,
                str(rate),
                f"statement:{statement['filename']}",
                statement["as_of"],
            )
        preview = preview_statement(tenant_id, statement)
        # Expenses and wealth share one source-file row per digest. Reuse it when the other desk already stored the bytes.
        source = existing or repository.insert_wealth_source(tenant_id, filename, digest, len(raw), actor)
        proposal = repository.insert_wealth_proposal(
            tenant_id,
            str(source["id"]),
            statement["as_of"],
            statement["account"],
            preview,
            f"{filename}:{statement['as_of'].isoformat()}",
        )
        created.append(proposal)
        if auto_approve:
            approve_wealth_proposal(tenant_id, str(proposal["id"]), actor)
    return {
        "created": created,
        "skipped": skipped,
        "pending": repository.list_wealth_pending(tenant_id),
    }


def preview_statement(tenant_id: str, statement: dict) -> dict:
    prior_holdings = repository.latest_security_lots(tenant_id, statement["account"], statement["as_of"])
    opening = prior_holdings or opening_from_statement(statement)
    lots, realized_native = apply_activity(opening, statement["activity"])
    valued = value_snapshot(statement, lots, lambda currency, on_date: repository.fx_lookup(tenant_id, currency, on_date))
    valued["flags"] = list(statement.get("flags") or []) + list(valued["flags"])
    realized_base = money("0")
    external = money("0")
    activity_rows = []
    for row in statement["activity"]:
        rate, source, source_date = repository.fx_lookup(tenant_id, row["currency"], row["occurred_on"])
        amount_base = to_base(row["amount"], rate)
        activity_rows.append({**_json_activity(row), "amount_base": str(amount_base), "fx_rate": str(rate), "fx_source": source, "fx_source_date": source_date.isoformat()})
        if row["kind"] == "deposit":
            external = cents(external + amount_base)
        elif row["kind"] == "withdrawal":
            external = cents(external - amount_base)
        if row["kind"] == "trade" and row["side"] == "sell":
            realized_base = cents(realized_base + to_base(realized_native, rate))
    # Realized P&L is computed in trade currency inside apply_activity. Convert the
    # combined figure with the statement currency of the sold lots when they share one currency.
    if realized_native and not realized_base:
        currencies = {row["currency"] for row in statement["activity"] if row["kind"] == "trade" and row["side"] == "sell"}
        currency = next(iter(currencies), "HKD")
        rate, _, _ = repository.fx_lookup(tenant_id, currency, statement["as_of"])
        realized_base = to_base(realized_native, rate)
    payload = {
        "as_of": statement["as_of"].isoformat(),
        "account": statement["account"],
        "filename": statement["filename"],
        "market_value_base": str(valued["market_value_base"]),
        "cost_basis_base": str(valued["cost_basis_base"]),
        "cash_base": str(valued["cash_base"]),
        "unrealized_pnl_base": str(valued["unrealized_pnl_base"]),
        "realized_pnl_base": str(realized_base),
        "external_flow_base": str(external),
        "flags": valued["flags"],
        "holdings": [_json_holding(row) for row in valued["holdings"]],
        "activity": activity_rows,
    }
    return payload


def approve_wealth_proposal(tenant_id: str, proposal_id: str, actor: str) -> None:
    proposal = repository.get_wealth_proposal(tenant_id, proposal_id)
    if proposal is None or proposal["status"] != "pending":
        raise ValueError("Wealth card not found")
    repository.post_wealth_snapshot(tenant_id, proposal, actor)


def reject_wealth_proposal(tenant_id: str, proposal_id: str, actor: str) -> None:
    repository.set_wealth_proposal_status(tenant_id, proposal_id, "rejected", actor)


def _json_holding(row: dict) -> dict:
    return {
        "symbol": row["symbol"],
        "name": row["name"],
        "asset_class": row["asset_class"],
        "quantity": str(row["quantity"]),
        "price": str(row["price"]),
        "cost_price": str(row["cost_price"]),
        "currency": row["currency"],
        "fx_rate": str(row["fx_rate"]),
        "fx_source": row["fx_source"],
        "fx_source_date": row["fx_source_date"].isoformat(),
        "market_value_base": str(row["market_value_base"]),
        "cost_basis_base": str(row["cost_basis_base"]),
        "citation": row["citation"],
        "kind": row["kind"],
    }


def _json_activity(row: dict) -> dict:
    return {
        "kind": row["kind"],
        "side": row.get("side") or "",
        "occurred_on": row["occurred_on"].isoformat(),
        "symbol": row["symbol"],
        "quantity": str(row["quantity"]),
        "price": str(row["price"]),
        "amount": str(row["amount"]),
        "fee": str(row["fee"]),
        "currency": row["currency"],
        "citation": row["citation"],
    }
