from datetime import datetime
from decimal import Decimal

from core.money import to_base
from core.rules import classify_records, normalize_merchant


def _row(**overrides):
    base = {
        "source_row_key": "a",
        "source_kind": "hangseng",
        "occurred_at": datetime(2026, 11, 2, 9, 0),
        "merchant_raw": "WECHAT PAY TOP UP",
        "merchant_normalized": "wechat pay top up",
        "description": "WECHAT PAY TOP UP",
        "amount": Decimal("-2000"),
        "amount_base": Decimal("-2000.00"),
        "account": "Hang Seng",
        "category": "transfer",
        "citation": "hangseng.csv:line 2",
    }
    base.update(overrides)
    return base


def test_fx_uses_decimal():
    assert to_base("42.00", "1.085") == Decimal("45.57")


def test_merchant_alias():
    assert normalize_merchant("星巴克 中环") == "starbucks"


def test_transfer_pair():
    rows = [
        _row(),
        _row(
            source_row_key="b",
            source_kind="wechat",
            merchant_raw="WeChat Wallet",
            merchant_normalized="wechat wallet",
            description="零钱充值 top up",
            amount=Decimal("2000"),
            amount_base=Decimal("2000.00"),
            account="WeChat Pay",
            occurred_at=datetime(2026, 11, 2, 9, 14),
        ),
    ]
    classified = classify_records(rows, [])
    assert {item["classification"] for item in classified} == {"transfer"}


def test_receipt_duplicate():
    rows = [
        _row(
            source_row_key="card",
            source_kind="credit_card",
            merchant_raw="HAIDILAO TST",
            merchant_normalized="haidilao",
            description="HAIDILAO TST",
            amount=Decimal("-428"),
            amount_base=Decimal("-428.00"),
            account="Hang Seng Credit Card",
            category="dining",
            occurred_at=datetime(2026, 11, 7, 0, 0),
            citation="card.csv:line 2",
        ),
        _row(
            source_row_key="receipt",
            source_kind="receipt",
            merchant_raw="Haidilao TST",
            merchant_normalized="haidilao",
            description="Receipt Haidilao TST",
            amount=Decimal("-428"),
            amount_base=Decimal("-428.00"),
            account="receipt",
            category="dining",
            occurred_at=datetime(2026, 11, 7, 19, 42),
            citation="receipt.pdf:page 1",
        ),
    ]
    classified = classify_records(rows, [])
    by_key = {item["source_row_key"]: item for item in classified}
    assert by_key["receipt"]["classification"] == "duplicate"
    assert by_key["card"]["classification"] == "new"


def test_price_hike_flag():
    history = [
        {
            "id": "old",
            "merchant_normalized": "netflix",
            "amount_base": Decimal("-78.00"),
            "include_in_expenses": True,
            "occurred_at": datetime(2026, 10, 16),
        }
    ]
    rows = [
        _row(
            source_row_key="nf",
            merchant_raw="NETFLIX.COM",
            merchant_normalized="netflix",
            description="NETFLIX.COM",
            amount=Decimal("-93"),
            amount_base=Decimal("-93.00"),
            account="Hang Seng Credit Card",
            category="subscriptions",
            occurred_at=datetime(2026, 11, 16),
        )
    ]
    classified = classify_records(rows, history)
    kinds = [flag["kind"] for flag in classified[0]["flags"]]
    assert "price_hike" in kinds
