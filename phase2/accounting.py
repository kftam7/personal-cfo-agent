"""Deterministic cost basis, returns, allocation, and scenario paths."""

from __future__ import annotations

from decimal import Decimal

from core.money import cents, money

ASSET_LABELS = {
    "hk_equity": "Hong Kong equity",
    "us_equity": "US equity",
    "cash": "Cash",
    "crypto": "Crypto",
    "other": "Other",
}


def opening_from_statement(statement: dict) -> list[dict]:
    """Rebuild opening lots from ending holdings when no earlier snapshot exists.

    Statement holdings are the closing position. Applying the period's trades on top of
    that closing position would count those trades twice.
    """
    lots = {
        row["symbol"]: dict(row)
        for row in statement["holdings"]
        if row.get("kind") == "holding"
    }
    if not any(row.get("kind") == "trade" for row in statement["activity"]):
        return list(lots.values())
    for row in statement["activity"]:
        if row.get("kind") != "trade":
            continue
        quantity = money(row["quantity"])
        lot = lots.get(row["symbol"])
        if lot is None:
            if row.get("side") == "sell":
                lots[row["symbol"]] = {
                    "symbol": row["symbol"],
                    "name": row.get("name") or row["symbol"],
                    "asset_class": row.get("asset_class") or "other",
                    "quantity": quantity,
                    "cost_price": money(row.get("price") or 0),
                    "currency": row["currency"],
                    "kind": "holding",
                }
            continue
        if row.get("side") == "buy":
            lot["quantity"] = money(lot["quantity"] - quantity)
        else:
            lot["quantity"] = money(lot["quantity"] + quantity)
    return [lot for lot in lots.values() if money(lot["quantity"]) > 0]


def apply_activity(opening: list[dict], activity: list[dict]) -> tuple[dict[str, dict], Decimal]:
    """Roll weighted-average lots forward. Realized P&L is in the trade currency."""
    lots: dict[str, dict] = {}
    for row in opening:
        if row.get("asset_class") == "cash" or row.get("kind") == "cash":
            continue
        quantity = money(row["quantity"])
        cost_price = money(row.get("cost_price") or 0)
        lots[row["symbol"]] = {
            "symbol": row["symbol"],
            "quantity": quantity,
            "cost_total": money(quantity * cost_price),
            "currency": row["currency"],
        }
    realized = money("0")
    for row in sorted(activity, key=lambda item: (item["occurred_on"], item["citation"])):
        if row["kind"] != "trade":
            continue
        symbol = row["symbol"]
        lot = lots.setdefault(
            symbol,
            {"symbol": symbol, "quantity": money("0"), "cost_total": money("0"), "currency": row["currency"]},
        )
        quantity = money(row["quantity"])
        fee = money(row.get("fee") or 0)
        if row["side"] == "buy":
            lot["quantity"] = money(lot["quantity"] + quantity)
            lot["cost_total"] = money(lot["cost_total"] + money(row["amount"]) + fee)
        else:
            if quantity > lot["quantity"]:
                raise ValueError(f"Sell of {symbol} is larger than the quantity on hand")
            average = money("0") if lot["quantity"] == 0 else money(lot["cost_total"] / lot["quantity"])
            proceeds = money(row["amount"]) - fee
            realized = money(realized + proceeds - money(average * quantity))
            lot["quantity"] = money(lot["quantity"] - quantity)
            lot["cost_total"] = money(average * lot["quantity"])
    return lots, realized


def value_snapshot(statement: dict, lots: dict[str, dict], fx_lookup) -> dict:
    holdings = []
    market_value = money("0")
    cost_basis = money("0")
    cash_base = money("0")
    flags = []
    for row in statement["holdings"]:
        rate, source, source_date = fx_lookup(row["currency"], statement["as_of"])
        if row["kind"] == "cash":
            native = money(row["cash_amount"])
            base = cents(native * money(rate))
            cash_base = cents(cash_base + base)
            market_value = cents(market_value + base)
            holdings.append(
                {
                    **row,
                    "quantity": money("1"),
                    "price": native,
                    "cost_price": native,
                    "fx_rate": money(rate),
                    "fx_source": source,
                    "fx_source_date": source_date,
                    "market_value_base": base,
                    "cost_basis_base": base,
                }
            )
            continue
        lot = lots.get(row["symbol"])
        quantity = money(row["quantity"])
        if lot is None:
            flags.append(f"{row['symbol']} is on the statement, and no opening lot or trade explains it.")
            cost_price = money(row.get("cost_price") or row["price"])
            cost_total = money(quantity * cost_price)
        else:
            if money(lot["quantity"]) != quantity:
                flags.append(
                    f"{row['symbol']} quantity on the statement is {quantity}, and the rolled lot is {lot['quantity']}."
                )
            cost_total = money(lot["cost_total"])
            cost_price = money("0") if quantity == 0 else money(cost_total / quantity)
        native_value = money(quantity * money(row["price"]))
        base_value = cents(native_value * money(rate))
        base_cost = cents(cost_total * money(rate))
        market_value = cents(market_value + base_value)
        cost_basis = cents(cost_basis + base_cost)
        holdings.append(
            {
                **row,
                "cost_price": cost_price,
                "fx_rate": money(rate),
                "fx_source": source,
                "fx_source_date": source_date,
                "market_value_base": base_value,
                "cost_basis_base": base_cost,
            }
        )
    unrealized = cents(market_value - cash_base - cost_basis)
    return {
        "holdings": holdings,
        "market_value_base": market_value,
        "cost_basis_base": cost_basis,
        "cash_base": cash_base,
        "unrealized_pnl_base": unrealized,
        "flags": flags,
    }


def allocation(holdings: list[dict], targets: dict[str, Decimal]) -> list[dict]:
    total = sum((money(row["market_value_base"]) for row in holdings), money("0"))
    grouped: dict[str, Decimal] = {}
    for row in holdings:
        grouped[row["asset_class"]] = cents(grouped.get(row["asset_class"], money("0")) + money(row["market_value_base"]))
    classes = sorted(set(grouped) | set(targets))
    rows = []
    for asset_class in classes:
        value = grouped.get(asset_class, money("0"))
        weight = money("0") if total == 0 else money(value / total)
        target = money(targets.get(asset_class, 0))
        rows.append(
            {
                "asset_class": asset_class,
                "label": ASSET_LABELS.get(asset_class, asset_class),
                "market_value_base": value,
                "weight": weight,
                "target_weight": target,
                "drift": money(weight - target),
            }
        )
    return rows


def period_returns(start_value: Decimal, end_value: Decimal, external_flow: Decimal, days: int) -> dict:
    """One-period TWR and a money-weighted return for the same cash-flow dates."""
    start = money(start_value)
    end = money(end_value)
    flow = money(external_flow)
    if start <= 0:
        twr = money("0")
    else:
        twr = money((end - start - flow) / start)
    mwr = _money_weighted(start, end, flow, days)
    return {"twr": twr, "mwr": mwr, "external_flow": flow}


def trajectory(
    start_value: Decimal,
    target: Decimal,
    years: int,
    monthly_contribution: Decimal,
    annual_return: Decimal,
) -> list[dict]:
    monthly = _monthly_rate(annual_return)
    value = money(start_value)
    points = [{"month": 0, "value": cents(value)}]
    for month in range(1, years * 12 + 1):
        value = money(value * (Decimal("1") + monthly) + money(monthly_contribution))
        if month % 12 == 0 or month == years * 12:
            points.append({"month": month, "value": cents(value)})
    points[-1]["gap"] = cents(money(target) - money(points[-1]["value"]))
    return points


def _monthly_rate(annual: Decimal) -> Decimal:
    return money((Decimal("1") + money(annual)) ** (Decimal("1") / Decimal("12")) - Decimal("1"))


def _money_weighted(start: Decimal, end: Decimal, flow: Decimal, days: int) -> Decimal:
    """Solve the period rate where start grows and a mid-period flow is included."""
    if start <= 0 or days <= 0:
        return money("0")
    # Contribution is treated as occurring halfway through the period.
    guess = Decimal("0")
    for _ in range(24):
        growth = Decimal("1") + guess
        if growth <= 0:
            guess = Decimal("-0.5")
            continue
        half = growth ** (Decimal("0.5"))
        value = start * growth + flow * half - end
        derivative = start + flow * Decimal("0.5") * (half / growth if growth else Decimal("0"))
        if derivative == 0:
            break
        guess = guess - (value / derivative)
    return money(guess)
