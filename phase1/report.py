from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from core.money import abs_money, cents, money
from core.rules import spending_spikes


def _expense_amount(row: dict) -> Decimal:
    """Debits increase spend. Refunds reduce it. Other credits are not expenses."""
    amount = money(row["amount_base"])
    if amount < 0:
        return -amount
    blob = f"{row.get('description', '')} {row.get('merchant_normalized', '')}"
    if amount > 0 and "退款" in blob:
        return -amount
    return Decimal("0")


def build_monthly_report(entries: list[dict], prior_entries: list[dict], year: int, month: int) -> dict:
    expenses = [row for row in entries if row["include_in_expenses"]]
    excluded = [row for row in entries if not row["include_in_expenses"]]
    by_category: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for row in expenses:
        by_category[row["category"]] += _expense_amount(row)
    prior_by_category: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for row in prior_entries:
        if row["include_in_expenses"]:
            prior_by_category[row["category"]] += _expense_amount(row)

    total = sum(by_category.values(), Decimal("0"))
    prior_total = sum(prior_by_category.values(), Decimal("0"))
    spikes = spending_spikes(dict(by_category), dict(prior_by_category))
    hikes = [
        row
        for row in expenses
        if row["classification"] != "duplicate"
    ]
    observations = []
    if prior_total > 0:
        delta = total - prior_total
        direction = "higher" if delta > 0 else "lower"
        observations.append(
            f"Expense total is HKD {cents(total)}, {direction} than the prior month by HKD {cents(abs(delta))}."
        )
    else:
        observations.append(f"Expense total for this month is HKD {cents(total)}.")
    if by_category:
        top = max(by_category.items(), key=lambda item: item[1])
        observations.append(f"The largest category is {top[0]} at HKD {cents(top[1])}.")
    for spike in spikes:
        observations.append(
            f"{spike['category'].title()} spending of HKD {spike['current']} is well above last month's HKD {spike['previous']}."
        )
    transfer_total = sum((abs_money(row["amount_base"]) for row in excluded if row["classification"] == "transfer"), Decimal("0"))
    if transfer_total:
        observations.append(
            f"HKD {cents(transfer_total)} moved between your own accounts and was left out of expense totals."
        )
    duplicate_count = sum(1 for row in excluded if row["classification"] == "duplicate")
    if duplicate_count:
        observations.append(f"{duplicate_count} approved duplicate row(s) were kept for the audit trail and excluded from totals.")

    body = {
        "year": year,
        "month": month,
        "base_currency": "HKD",
        "expense_total": str(cents(total)),
        "prior_expense_total": str(cents(prior_total)),
        "categories": {key: str(cents(value)) for key, value in sorted(by_category.items())},
        "prior_categories": {key: str(cents(value)) for key, value in sorted(prior_by_category.items())},
        "spikes": spikes,
        "excluded_count": len(excluded),
        "expense_count": len(expenses),
        "observations": observations,
        "disclaimer": "These notes are observations from the approved ledger. They are not personalized financial advice.",
        "generated_at": datetime.now(UTC).isoformat(),
    }
    body["markdown"] = render_markdown(body, expenses, excluded)
    return body


def render_markdown(body: dict, expenses: list[dict], excluded: list[dict]) -> str:
    lines = [
        f"# Expense report — {body['year']}-{body['month']:02d}",
        "",
        f"Base currency: {body['base_currency']}",
        f"Expense total: HKD {body['expense_total']}",
        f"Prior month expense total: HKD {body['prior_expense_total']}",
        "",
        "## Category breakdown",
        "",
    ]
    for category, amount in body["categories"].items():
        lines.append(f"- {category}: HKD {amount}")
    lines.extend(["", "## Observations", ""])
    for note in body["observations"]:
        lines.append(f"- {note}")
    lines.extend(["", body["disclaimer"], "", "## Included expenses", ""])
    for row in expenses:
        lines.append(
            f"- {row['occurred_at']:%Y-%m-%d} {row['merchant_normalized']} "
            f"{row['amount']} {row['currency']} (HKD {row['amount_base']}) · {row['citation']}"
        )
    lines.extend(["", "## Excluded rows", ""])
    for row in excluded:
        lines.append(
            f"- {row['occurred_at']:%Y-%m-%d} {row['merchant_normalized']} "
            f"{row['classification']} · {row['citation']}"
        )
    lines.append("")
    return "\n".join(lines)
