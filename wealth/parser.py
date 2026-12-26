"""Parse wealth statement PDFs and the Ledger Desk brokerage CSV."""

from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path

from core.money import money

ALLOWED_CURRENCIES = {"HKD", "CNY", "USD", "JPY"}
ROW_TYPES = {"holding", "cash", "trade", "dividend", "fee", "deposit", "withdrawal"}


def parse_wealth_file(path: Path) -> dict:
    return parse_wealth_bytes(path.read_bytes(), path.name)


def parse_wealth_bytes(raw: bytes, filename: str) -> dict:
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        return parse_brokerage_csv_bytes(raw, filename)
    if suffix == ".pdf":
        from wealth.statements import parse_wealth_bytes as parse_pdf_bytes

        return parse_pdf_bytes(raw, filename)
    raise ValueError(f"{filename} must be a brokerage CSV or a wealth statement PDF")


def parse_brokerage_csv(path: Path) -> dict:
    return parse_brokerage_csv_bytes(path.read_bytes(), path.name)


def parse_brokerage_csv_bytes(raw: bytes, filename: str) -> dict:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{filename} is not a brokerage CSV. It needs a row_type column.") from exc
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames or "row_type" not in reader.fieldnames:
        raise ValueError(f"{filename} is not a brokerage CSV. It needs a row_type column.")
    holdings: list[dict] = []
    activity: list[dict] = []
    statement_dates: list[date] = []
    account = ""
    for index, raw in enumerate(reader, start=2):
        kind = (raw.get("row_type") or "").strip().lower()
        if not kind:
            continue
        if kind not in ROW_TYPES:
            raise ValueError(f"{filename} line {index} has unknown row_type {kind}")
        row_date = _parse_date(raw.get("as_of"), filename, index)
        account = account or (raw.get("account") or "").strip()
        currency = (raw.get("currency") or "").strip().upper()
        if currency not in ALLOWED_CURRENCIES:
            raise ValueError(f"{filename} line {index} needs HKD, CNY, USD, or JPY")
        symbol = (raw.get("symbol") or "").strip()
        if not symbol:
            raise ValueError(f"{filename} line {index} is missing a symbol")
        citation = f"{filename}:line {index}"
        if kind in {"holding", "cash"}:
            quantity = money(raw.get("quantity") or ("1" if kind == "cash" else "0"))
            price = money(raw.get("price") or ("1" if kind == "cash" else "0"))
            amount = money(raw.get("amount") or "0")
            if kind == "cash" and amount == 0 and quantity and price:
                amount = money(quantity * price)
            if kind == "holding" and (quantity <= 0 or price < 0):
                raise ValueError(f"{filename} line {index} needs a positive holding quantity")
            statement_dates.append(row_date)
            holdings.append(
                {
                    "symbol": symbol,
                    "name": (raw.get("name") or symbol).strip(),
                    "asset_class": (raw.get("asset_class") or ("cash" if kind == "cash" else "other")).strip(),
                    "quantity": quantity if kind == "holding" else money("1"),
                    "price": price if kind == "holding" else amount,
                    "cost_price": money(raw.get("cost_price") or "0"),
                    "cash_amount": amount if kind == "cash" else money("0"),
                    "currency": currency,
                    "kind": kind,
                    "citation": citation,
                }
            )
        else:
            side = (raw.get("side") or "").strip().lower()
            quantity = money(raw.get("quantity") or "0")
            price = money(raw.get("price") or "0")
            amount = money(raw.get("amount") or "0")
            fee = money(raw.get("fee") or "0")
            if kind == "trade":
                if side not in {"buy", "sell"}:
                    raise ValueError(f"{filename} line {index} trade needs side buy or sell")
                if quantity <= 0 or price < 0:
                    raise ValueError(f"{filename} line {index} trade needs quantity and price")
                if amount == 0:
                    amount = money(quantity * price)
            elif amount == 0:
                raise ValueError(f"{filename} line {index} needs an amount")
            activity.append(
                {
                    "kind": kind,
                    "side": side,
                    "occurred_on": row_date,
                    "symbol": symbol,
                    "name": (raw.get("name") or symbol).strip(),
                    "asset_class": (raw.get("asset_class") or "other").strip(),
                    "quantity": quantity,
                    "price": price,
                    "amount": amount,
                    "fee": fee,
                    "currency": currency,
                    "citation": citation,
                }
            )
    if not holdings or not statement_dates:
        raise ValueError(f"{filename} has no holdings or cash rows")
    if not account:
        raise ValueError(f"{filename} is missing an account")
    return {
        "as_of": max(statement_dates),
        "account": account,
        "filename": filename,
        "holdings": holdings,
        "activity": activity,
    }


def _parse_date(value: str | None, filename: str, line: int) -> date:
    text = (value or "").strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{filename} line {line} needs as_of as YYYY-MM-DD") from exc
