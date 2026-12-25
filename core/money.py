from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

TWOPLACES = Decimal("0.01")
FOURPLACES = Decimal("0.00000001")


def D(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return Decimal("0")
    text = str(value).strip().replace(",", "").replace("HK$", "").replace("¥", "").replace("$", "")
    text = text.replace("CNY", "").replace("HKD", "").replace("USD", "").strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    return Decimal(text)


def money(value: object) -> Decimal:
    """Keep eight decimal places so crypto quantities and prices survive."""
    return D(value).quantize(FOURPLACES, rounding=ROUND_HALF_UP)


def cents(value: object) -> Decimal:
    return D(value).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def to_base(amount: object, rate: object) -> Decimal:
    return cents(money(amount) * money(rate))


def abs_money(value: object) -> Decimal:
    return abs(money(value))
