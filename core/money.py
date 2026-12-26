from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

CENTS = Decimal("0.01")
EIGHT_PLACES = Decimal("0.00000001")


def parse_decimal(value: object) -> Decimal:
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
    return parse_decimal(value).quantize(EIGHT_PLACES, rounding=ROUND_HALF_UP)


def cents(value: object) -> Decimal:
    return parse_decimal(value).quantize(CENTS, rounding=ROUND_HALF_UP)


def to_base(amount: object, rate: object) -> Decimal:
    return cents(money(amount) * money(rate))


def abs_money(value: object) -> Decimal:
    return abs(money(value))
