"""Yearly target gaps. Difference is target minus the current figure."""

from __future__ import annotations

from decimal import Decimal

from core.money import cents, money


def target_gap(actual: Decimal, target: Decimal | None) -> dict | None:
    if target is None:
        return None
    actual_amount = money(actual)
    target_amount = money(target)
    difference = money(target_amount - actual_amount)
    if difference > 0:
        status = "under"
    elif difference < 0:
        status = "over"
    else:
        status = "met"
    return {
        "actual": str(cents(actual_amount)),
        "target": str(cents(target_amount)),
        "difference": str(cents(difference)),
        "gap": str(cents(abs(difference))),
        "status": status,
    }


def expense_year_to_date(entries: list[dict]) -> Decimal:
    from phase1.report import _expense_amount

    total = Decimal("0")
    for row in entries:
        if row.get("include_in_expenses"):
            total += _expense_amount(row)
    return money(total)
