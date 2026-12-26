from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from pathlib import Path

from dateutil import parser as dateparser

from core.money import money
from core.pdf import extract_pdf_text
from core.rules import normalize_merchant
from expenses.categories import categorize
from expenses.statements import (
    decode_statement_bytes,
    looks_like_alipay_export,
    looks_like_wechat_export,
    parse_alipay_csv,
    parse_boc_text,
    parse_credit_card_text,
    parse_hangseng_text,
    parse_mortgage_advice,
    parse_wechat_xlsx,
)


def detect_source_kind(filename: str, text: str = "") -> str:
    name = filename.lower()
    blob = f"{name} {text[:800].lower()}"
    if "receipt" in blob or "收据" in blob:
        return "receipt"
    if "mortgage" in name or "按揭" in blob or "repayment advice" in blob:
        return "mortgage"
    if "alipay" in blob or "支付宝" in blob:
        return "alipay"
    if "wechat" in blob or "weixin" in name or "微信" in blob:
        return "wechat"
    if (
        "credit_card" in name
        or name.startswith("creditcard")
        or "信用卡" in blob
        or "card centre" in blob
        or "new activity" in blob
    ):
        return "credit_card"
    if (
        "hangseng" in name
        or name.startswith("hsb")
        or "hang seng" in blob
        or "恒生" in blob
        or "transaction history" in blob
        or "integrated account" in blob
    ):
        return "hangseng"
    if "boc" in blob or "中银" in blob or "中国银行" in blob or "bank of china" in blob:
        return "boc"
    return "generic"


def parse_file(path: Path, source_kind: str | None = None) -> list[dict]:
    suffix = path.suffix.lower()
    raw = path.read_bytes()
    kind = source_kind or detect_source_kind(path.name)
    if suffix == ".csv":
        text = decode_statement_bytes(raw)
        kind = source_kind or detect_source_kind(path.name, text)
        if looks_like_alipay_export(text):
            return _require_rows(parse_alipay_csv(text, path.name), path.name)
        return parse_csv(text, path.name, kind)
    if suffix == ".xlsx":
        return _require_rows(parse_wechat_xlsx(path), path.name)
    if suffix == ".pdf":
        text = extract_pdf_text(raw)
        kind = source_kind or detect_source_kind(path.name, text)
        if kind == "receipt":
            return [parse_receipt_text(text, path.name)]
        if kind == "boc" or "中国银行交易流水" in text:
            return _require_rows(parse_boc_text(text, path.name), path.name)
        if kind == "credit_card" or "NEW ACTIVITY" in text:
            return _require_rows(parse_credit_card_text(text, path.name), path.name)
        if kind == "mortgage" or "instalment amount" in text.lower() or "instalmentamount" in text.lower() or "还款通知" in text or "還款通知" in text:
            return _require_rows(parse_mortgage_advice(text, path.name), path.name)
        if kind == "hangseng" or "TRANSACTION HISTORY" in text:
            return _require_rows(parse_hangseng_text(text, path.name), path.name)
        rows = parse_statement_text(text, path.name, kind)
        return rows
    if suffix in {".png", ".jpg", ".jpeg", ".webp"}:
        return [
            {
                "source_kind": "receipt",
                "account": "receipt",
                "occurred_at": datetime(2026, 11, 1),
                "merchant_raw": path.stem,
                "description": f"Image receipt {path.name} needs structured extraction.",
                "amount": money("0"),
                "currency": "HKD",
                "direction": "debit",
                "citation": f"{path.name}:image",
                "confidence": money("0.20"),
                "extractor": "image-placeholder",
                "source_row_key": f"{path.name}:image",
                "needs_llm": True,
            }
        ]
    raise ValueError(f"Unsupported file type: {path.name}")


def parse_csv(text: str, filename: str, source_kind: str) -> list[dict]:
    sample = "\n".join(line for line in text.splitlines() if line.strip() and not line.startswith("#"))
    if looks_like_wechat_export(sample):
        table = list(csv.reader(io.StringIO(sample)))
        from expenses.statements import parse_wechat_table

        return _require_rows(parse_wechat_table(table, filename), filename)
    reader = csv.DictReader(io.StringIO(sample))
    if not reader.fieldnames:
        raise ValueError(f"{filename} has no header row")
    rows = []
    for index, row in enumerate(reader, start=2):
        parsed = _row_from_mapping(row, filename, index, source_kind)
        if parsed:
            rows.append(parsed)
    return rows


def _require_rows(rows: list[dict], filename: str) -> list[dict]:
    if not rows:
        raise ValueError(f"No transactions could be read from {filename}")
    return rows


def _get(row: dict, *names: str) -> str:
    lowered = {(key or "").strip().lower(): (value or "").strip() for key, value in row.items()}
    for name in names:
        if name.lower() in lowered and lowered[name.lower()]:
            return lowered[name.lower()]
    return ""


def _row_from_mapping(row: dict, filename: str, line: int, source_kind: str) -> dict | None:
    when = _get(row, "transaction_time", "交易时间", "date", "交易日期", "transaction date", "transaction_date", "posting date", "发生时间")
    merchant = _get(row, "merchant", "交易对方", "counterparty", "description", "摘要", "商品说明", "商品", "商品名称")
    description = _get(row, "description", "商品说明", "商品", "摘要", "交易类型", "transaction type") or merchant
    currency = (_get(row, "currency", "币种", "货币") or _default_currency(source_kind)).upper()
    direction_raw = _get(row, "direction", "收/支", "收支")
    amount_raw = _get(row, "amount", "金额", "金额(元)", "金额（元）")
    debit = _get(row, "withdrawal", "debit", "支出", "expense")
    credit = _get(row, "deposit", "credit", "收入", "income")
    account = _get(row, "account", "账户") or _default_account(source_kind)
    external_id = _get(row, "transaction_id", "交易订单号", "交易单号", "reference") or f"line-{line}"

    if amount_raw:
        amount = money(amount_raw)
        if direction_raw in {"支出", "支", "debit", "out"} and amount > 0:
            amount = -amount
        elif direction_raw in {"收入", "收", "credit", "in"} and amount < 0:
            amount = -amount
    elif debit or credit:
        amount = money(credit or "0") - money(debit or "0")
    else:
        return None

    occurred = dateparser.parse(when) if when else None
    if occurred is None:
        return None
    merchant = merchant or description or "Unknown"
    category = categorize(merchant, description)
    return {
        "source_kind": source_kind,
        "account": account,
        "occurred_at": occurred,
        "merchant_raw": merchant,
        "merchant_normalized": normalize_merchant(merchant),
        "description": description,
        "amount": amount,
        "currency": currency,
        "direction": "credit" if amount > 0 else "debit",
        "category": category,
        "citation": f"{filename}:line {line}",
        "confidence": money("0.96"),
        "extractor": "csv-parser",
        "source_row_key": f"{filename}:{external_id}",
        "external_id": external_id,
    }


def parse_receipt_text(text: str, filename: str) -> dict:
    merchant = _search(text, r"(?im)^(?:merchant|商户)[:：]\s*(.+)$") or _first_content_line(text)
    date_raw = _search(text, r"(?im)^(?:date|日期)[:：]\s*(.+)$")
    total_raw = _search(text, r"(?im)(?:total|合计|總額|总额)[:：]?\s*(?:HKD|CNY|USD)?\s*([0-9,.]+)")
    currency = (_search(text, r"\b(HKD|CNY|USD)\b") or "HKD").upper()
    occurred = dateparser.parse(date_raw) if date_raw else datetime(2026, 11, 1)
    amount = -abs(money(total_raw or "0"))
    return {
        "source_kind": "receipt",
        "account": "receipt",
        "occurred_at": occurred,
        "merchant_raw": merchant,
        "merchant_normalized": normalize_merchant(merchant),
        "description": f"Receipt {merchant}",
        "amount": amount,
        "currency": currency,
        "direction": "debit",
        "category": categorize(merchant, "receipt"),
        "citation": f"{filename}:page 1",
        "confidence": money("0.90") if total_raw and date_raw else money("0.55"),
        "extractor": "receipt-parser",
        "source_row_key": f"{filename}:receipt",
    }


def parse_statement_text(text: str, filename: str, source_kind: str) -> list[dict]:
    rows = []
    pattern = re.compile(
        r"(?P<date>\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?)\s+(?P<desc>.+?)\s+(?P<amount>-?[0-9,]+\.\d{2})\s*(?P<ccy>HKD|CNY|USD)?"
    )
    for index, match in enumerate(pattern.finditer(text), start=1):
        amount = money(match.group("amount"))
        merchant = match.group("desc").strip()
        rows.append(
            {
                "source_kind": source_kind,
                "account": _default_account(source_kind),
                "occurred_at": dateparser.parse(match.group("date")),
                "merchant_raw": merchant,
                "merchant_normalized": normalize_merchant(merchant),
                "description": merchant,
                "amount": amount,
                "currency": (match.group("ccy") or _default_currency(source_kind)).upper(),
                "direction": "credit" if amount > 0 else "debit",
                "category": categorize(merchant, merchant),
                "citation": f"{filename}:match {index}",
                "confidence": money("0.80"),
                "extractor": "pdf-text-parser",
                "source_row_key": f"{filename}:match-{index}",
            }
        )
    return rows


def _default_currency(source_kind: str) -> str:
    if source_kind in {"alipay", "wechat", "boc"}:
        return "CNY"
    return "HKD"


def _default_account(source_kind: str) -> str:
    return {
        "alipay": "Alipay",
        "wechat": "WeChat Pay",
        "boc": "Bank of China",
        "hangseng": "Hang Seng",
        "credit_card": "Hang Seng Credit Card",
        "mortgage": "Hang Seng Mortgage",
        "receipt": "receipt",
    }.get(source_kind, "Imported")


def _search(text: str, pattern: str) -> str:
    match = re.search(pattern, text)
    return match.group(1).strip() if match else ""


def _first_content_line(text: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned and not cleaned.startswith("[page"):
            return cleaned
    return "Unknown receipt"
