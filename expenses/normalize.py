from __future__ import annotations

from core.money import money, to_base
from core.rules import normalize_merchant
from expenses.categories import categorize


def normalize_rows(rows: list[dict], fx_lookup) -> list[dict]:
    normalized = []
    for row in rows:
        currency = row["currency"].upper()
        rate, source, source_date = fx_lookup(currency, row["occurred_at"].date())
        merchant = row.get("merchant_normalized") or normalize_merchant(row["merchant_raw"])
        amount = money(row["amount"])
        normalized.append(
            {
                **row,
                "merchant_normalized": merchant,
                "amount": amount,
                "currency": currency,
                "fx_rate": rate,
                "fx_source": source,
                "fx_source_date": source_date,
                "amount_base": to_base(amount, rate),
                "category": row.get("category") or categorize(row["merchant_raw"], row["description"]),
                "direction": "credit" if amount > 0 else "debit",
            }
        )
    return normalized
