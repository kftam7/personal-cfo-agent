"""Parsers for the statement layouts exported by Alipay, WeChat, and the banks."""

from __future__ import annotations

import csv
import io
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from dateutil import parser as dateparser
from openpyxl import load_workbook
from pypdf import PdfReader

from core.money import money
from core.rules import normalize_merchant
from phase1.categories import categorize

MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
CURRENCY_WORDS = {"人民币": "CNY", "港币": "HKD", "港元": "HKD", "美元": "USD", "CNY": "CNY", "HKD": "HKD", "USD": "USD"}


def decode_statement_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("gb18030", errors="replace")


def extract_pdf_text(raw: bytes) -> str:
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        reader.decrypt("")
    pages = []
    for index, page in enumerate(reader.pages, start=1):
        pages.append(f"[page {index}]\n{page.extract_text() or ''}")
    text = "\n".join(pages)
    if len(re.sub(r"\[page \d+\]", "", text).strip()) >= 40:
        return text
    ocr = ocr_pdf(raw)
    return ocr or text


_OCR_ENGINE = None
MAX_OCR_PAGES = 8


def ocr_pdf(raw: bytes) -> str:
    try:
        return _ocr_pdf_with_python(raw)
    except Exception as python_error:
        if shutil.which("pdftoppm") and shutil.which("tesseract"):
            return _ocr_pdf_with_tesseract(raw)
        raise ValueError("This PDF is a scan, and its text could not be read.") from python_error


def _ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        from rapidocr import RapidOCR

        _OCR_ENGINE = RapidOCR()
    return _OCR_ENGINE


def _ocr_lines(output) -> list[str]:
    texts = getattr(output, "txts", None)
    if texts is not None:
        return [text for text in texts if text]
    result = output[0] if isinstance(output, tuple) else output
    return [item[1] for item in (result or []) if item and len(item) > 1 and item[1]]


def _ocr_pdf_with_python(raw: bytes) -> str:
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(raw)
    except Exception:
        pdf = pdfium.PdfDocument(raw, password="")
    pages = []
    try:
        page_count = min(len(pdf), MAX_OCR_PAGES)
        engine = _ocr_engine()
        for index in range(page_count):
            image = pdf[index].render(scale=160 / 72).to_pil()
            try:
                lines = _ocr_lines(engine(image))
            finally:
                image.close()
            pages.append(f"[page {index + 1}]\n" + "\n".join(lines))
    finally:
        pdf.close()
    text = "\n".join(pages)
    if len(re.sub(r"\[page \d+\]", "", text).strip()) < 20:
        raise ValueError("Scan OCR returned no text")
    return text


def _ocr_pdf_with_tesseract(raw: bytes) -> str:
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "statement.pdf"
        source.write_bytes(raw)
        prefix = Path(folder) / "page"
        subprocess.run(
            ["pdftoppm", "-png", "-r", "200", "-f", "1", "-l", str(MAX_OCR_PAGES), str(source), str(prefix)],
            check=True,
            capture_output=True,
        )
        pages = []
        for index, image in enumerate(sorted(Path(folder).glob("page*.png")), start=1):
            result = subprocess.run(
                ["tesseract", str(image), "stdout", "-l", "eng+chi_tra", "--psm", "6"],
                check=True,
                capture_output=True,
                text=True,
            )
            pages.append(f"[page {index}]\n{result.stdout}")
        return "\n".join(pages)


def parse_alipay_csv(text: str, filename: str) -> list[dict]:
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not lines or "账务流水号" not in lines[0]:
        raise ValueError(f"{filename} is not an Alipay account export")
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    rows = []
    for index, raw in enumerate(reader, start=2):
        row = {_clean(key): _clean(value) for key, value in raw.items()}
        when = row.get("发生时间", "")
        if not when:
            continue
        income = money(row.get("收入金额（+元）") or row.get("收入金额(+元)") or "0")
        expense = money(row.get("支出金额（-元）") or row.get("支出金额(-元)") or "0")
        if expense > 0:
            expense = -expense
        amount = income + expense
        kind = row.get("业务类型", "")
        merchant = row.get("商品名称") or row.get("对方账号") or kind or "Alipay"
        description = " · ".join(part for part in (kind, row.get("商品名称"), row.get("备注"), row.get("对方账号")) if part)
        external_id = row.get("账务流水号") or row.get("业务流水号") or f"line-{index}"
        rows.append(
            _row(
                source_kind="alipay",
                account="Alipay",
                occurred_at=dateparser.parse(when),
                merchant=merchant,
                description=description or merchant,
                amount=amount,
                currency="CNY",
                filename=filename,
                citation=f"{filename}:line {index}",
                external_id=external_id,
                extractor="alipay-csv",
                category=_alipay_category(kind, merchant, description),
            )
        )
    return rows


def parse_wechat_table(table: list[list[object]], filename: str) -> list[dict]:
    header_index = next(
        (index for index, row in enumerate(table) if row and _clean(row[0]) == "交易时间" and "交易对方" in [_clean(cell) for cell in row]),
        None,
    )
    if header_index is None:
        raise ValueError(f"{filename} has no WeChat Pay header row")
    headers = [_clean(cell) for cell in table[header_index]]
    rows = []
    for offset, values in enumerate(table[header_index + 1 :], start=header_index + 2):
        if not values or values[0] in (None, ""):
            continue
        mapped = {headers[index]: values[index] if index < len(values) else "" for index in range(len(headers))}
        direction = _clean(mapped.get("收/支"))
        amount = money(mapped.get("金额(元)") or mapped.get("金额") or "0")
        if direction in {"支出", "支"}:
            amount = -abs(amount)
        elif direction in {"收入", "收"}:
            amount = abs(amount)
        merchant = _clean(mapped.get("交易对方")) or _clean(mapped.get("商品")) or "WeChat Pay"
        pay_method = _clean(mapped.get("支付方式"))
        kind = _clean(mapped.get("交易类型"))
        goods = _clean(mapped.get("商品"))
        status = _clean(mapped.get("当前状态"))
        description = " · ".join(part for part in (kind, goods, pay_method, status) if part and part != "/")
        occurred = mapped.get("交易时间")
        if isinstance(occurred, datetime):
            when = occurred
        else:
            when = dateparser.parse(_clean(occurred))
        external_id = _clean(mapped.get("交易单号")) or f"line-{offset}"
        currency = (_clean(mapped.get("币种")) or "CNY").upper()
        account = _clean(mapped.get("账户")) or "WeChat Pay"
        parsed = _row(
            source_kind="wechat",
            account=account,
            occurred_at=when,
            merchant=merchant,
            description=description or merchant,
            amount=amount,
            currency=currency,
            filename=filename,
            citation=f"{filename}:row {offset}",
            external_id=external_id,
            extractor="wechat-xlsx",
            category=categorize(merchant, description),
        )
        parsed["payment_method"] = pay_method
        rows.append(parsed)
    return rows


def parse_wechat_xlsx(path: Path) -> list[dict]:
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        sheet = workbook.active
        table = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    return parse_wechat_table(table, path.name)


def parse_boc_text(text: str, filename: str) -> list[dict]:
    lines = text.splitlines()
    records: list[dict] = []
    current: dict | None = None
    page = 1
    start = re.compile(
        r"^(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2}) (?P<ccy>人民币|港币|港元|美元|CNY|HKD|USD) "
        r"(?P<amount>-?[0-9,]+\.\d{2}) (?P<balance>[0-9,]+\.\d{2}) (?P<rest>.*)$"
    )
    for line in lines:
        page_match = re.match(r"\[page (\d+)\]", line.strip())
        if page_match:
            page = int(page_match.group(1))
            continue
        match = start.match(line.strip())
        if match:
            if current:
                records.append(current)
            current = {
                "page": page,
                "when": f"{match.group('date')} {match.group('time')}",
                "currency": CURRENCY_WORDS[match.group("ccy")],
                "amount": money(match.group("amount")),
                "rest": match.group("rest").strip(),
            }
            continue
        if current and line.strip() and not _boc_noise(line):
            current["rest"] = _join_wrapped(current["rest"], line.strip())
    if current:
        records.append(current)

    rows = []
    for index, record in enumerate(records, start=1):
        merchant, txn_name = _boc_merchant(record["rest"])
        rows.append(
            _row(
                source_kind="boc",
                account="Bank of China",
                occurred_at=dateparser.parse(record["when"]),
                merchant=merchant,
                description=f"{txn_name} {merchant}".strip(),
                amount=record["amount"],
                currency=record["currency"],
                filename=filename,
                citation=f"{filename}:page {record['page']} row {index}",
                external_id=f"p{record['page']}-{record['when']}-{record['amount']}-{index}",
                extractor="boc-pdf",
                category=_boc_category(merchant, txn_name),
            )
        )
    return rows


def parse_credit_card_text(text: str, filename: str) -> list[dict]:
    pattern = re.compile(
        r"(?P<txn>\d{2} [A-Z]{3} \d{4})\s+(?P<post>\d{2} [A-Z]{3} \d{4})\s+(?P<desc>.+?)\s+(?P<amount>[0-9,]+\.\d{2})(?P<credit>-)?\s*$"
    )
    rows = []
    pending_fx = ""
    for line in text.splitlines():
        fx = re.search(r"FOREIGN CURRENCY AMOUNT:\s*([A-Z]{3})\s*([0-9,.]+)", line)
        rate = re.search(r"EXCHANGE RATE\*?:\s*([0-9.]+)", line)
        if (fx or rate) and rows:
            extra = []
            if fx:
                extra.append(f"original {fx.group(1)} {fx.group(2)}")
            if rate:
                extra.append(f"statement rate {rate.group(1)}")
            rows[-1]["description"] = f"{rows[-1]['description']} · {' · '.join(extra)}"
            continue
        match = pattern.search(line.strip())
        if not match:
            continue
        amount = money(match.group("amount"))
        if not match.group("credit"):
            amount = -amount
        description = re.sub(r"\s+", " ", match.group("desc")).strip()
        merchant = description
        category = "transfer" if re.search(r"\b(PYMT|PAYMENT)\b", description, re.I) else categorize(merchant, description)
        rows.append(
            _row(
                source_kind="credit_card",
                account="Hang Seng Credit Card",
                occurred_at=_parse_card_date(match.group("txn")),
                merchant=merchant,
                description=description,
                amount=amount,
                currency="HKD",
                filename=filename,
                citation=f"{filename}:{match.group('txn')}",
                external_id=f"{match.group('txn')}-{match.group('post')}-{description}-{amount}",
                extractor="hangseng-card-pdf",
                category=category,
            )
        )
        pending_fx = ""
    return rows


def parse_hangseng_text(text: str, filename: str) -> list[dict]:
    statement_date = _statement_date(text)
    section = ""
    currency = "HKD"
    balance: Decimal | None = None
    pending = ""
    rows = []
    date_start = re.compile(r"^(?:(?P<ccy>HKD|USD|CNY|JPY)\s+)?(?P<day>\d{1,2}) (?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b(?P<rest>.*)$")
    money_tail = re.compile(r"(?P<amount>[0-9,]+\.\d{2}|[0-9,]+)\s+(?P<balance>-?[0-9,]+\.\d{2}|-?[0-9,]+)\s*$")

    def flush_pending_into(line: str) -> str:
        nonlocal pending
        combined = f"{pending} {line}".strip() if pending else line
        pending = ""
        return combined

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("[page"):
            continue
        if line.startswith("Integrated Account Statement Savings"):
            if section != "Hang Seng Statement Savings":
                section, currency, balance, pending = "Hang Seng Statement Savings", "HKD", None, ""
            continue
        if line.startswith("Integrated Account Current"):
            if section != "Hang Seng Current":
                section, currency, balance, pending = "Hang Seng Current", "HKD", None, ""
            continue
        if line.startswith("Integrated Account FCY Savings"):
            if section != "Hang Seng FCY Savings":
                section, currency, balance, pending = "Hang Seng FCY Savings", currency, None, ""
            continue
        if line.startswith("Integrated Account Time Deposits") or line.startswith("Integrated Account Mortgage-Link"):
            section, pending = "", ""
            continue
        if not section:
            continue
        if line.startswith(("Date ", "CCY Date", "Transaction Summary", "Credit Interest Accrued", "Deposit No.")):
            continue
        if "B/F BALANCE" in line or "C/F BALANCE" in line:
            tail = money_tail.search(line.replace("DR", "").strip()) or re.search(r"([0-9,]+\.\d{2}|[0-9,]+)\s*$", line)
            if tail:
                balance = money(tail.group(1) if tail.lastindex else tail.group(0))
            pending = ""
            ccy_match = re.match(r"^(HKD|USD|CNY|JPY)\b", line)
            if ccy_match:
                currency = ccy_match.group(1)
            continue

        started = date_start.match(line)
        if started and started.group("ccy"):
            currency = started.group("ccy")
            line = f"{started.group('day')} {started.group('mon')}{started.group('rest')}".strip()
            started = date_start.match(line)
        if started:
            pending = line
        elif pending:
            pending = f"{pending} {line}".strip()
        else:
            continue

        tail = money_tail.search(pending)
        if not tail or balance is None:
            continue
        amount = money(tail.group("amount"))
        new_balance = money(tail.group("balance"))
        description = pending[: tail.start()].strip()
        description = re.sub(
            r"^\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+",
            "",
            description,
        ).strip()
        signed = amount if new_balance > balance else -amount
        if new_balance == balance:
            signed = -amount
        occurred = _hangseng_date(started.group("day") if started else pending, statement_date, pending)
        balance = new_balance
        pending = ""
        rows.append(
            _row(
                source_kind="hangseng",
                account=f"{section} {currency}",
                occurred_at=occurred,
                merchant=description or section,
                description=description or section,
                amount=signed,
                currency=currency,
                filename=filename,
                citation=f"{filename}:{occurred:%Y-%m-%d}",
                external_id=f"{section}-{currency}-{occurred:%Y-%m-%d}-{description}-{signed}-{new_balance}",
                extractor="hangseng-pdf",
                category=_hangseng_category(description, signed),
            )
        )
    return rows


def parse_mortgage_advice(text: str, filename: str) -> list[dict]:
    amount_match = re.search(r"Next\s*instalment\s*amount\s*:?\s*HKD\s*([0-9,.\s]+)", text, re.I)
    due_match = re.search(
        r"Next\s*instalment\s*due\s*date\s*:?\s*([0-9]{1,3}\s*[A-Za-z]{3}\s*\d{4})",
        text,
        re.I,
    )
    if not amount_match or not due_match:
        raise ValueError(f"{filename} looks like a mortgage advice, but the next instalment could not be read")
    amount = -abs(money(_normalize_ocr_number(amount_match.group(1))))
    due = _parse_ocr_day_month(due_match.group(1))
    balance_match = re.search(
        r"outstanding\s*balance\s*on\s*([0-9]{1,2}\s*[A-Za-z]{3}\s*\d{4})\s*:?\s*HKD\s*([0-9,.\s]+)",
        text,
        re.I,
    )
    balance_note = ""
    if balance_match:
        balance_note = f" Outstanding balance on {balance_match.group(1)} was HKD {_normalize_ocr_number(balance_match.group(2))} and is not an expense."
    description = (
        f"Hang Seng mortgage repayment advice. Next instalment HKD {abs(amount)} due {due:%Y-%m-%d}."
        f"{balance_note}"
    )
    row = _row(
        source_kind="mortgage",
        account="Hang Seng Mortgage",
        occurred_at=due,
        merchant="Hang Seng Mortgage",
        description=description,
        amount=amount,
        currency="HKD",
        filename=filename,
        citation=f"{filename}:repayment advice",
        external_id=f"mortgage-advice-{due:%Y-%m-%d}-{abs(amount)}",
        extractor="mortgage-ocr",
        category="housing",
    )
    row["flags"] = [{"kind": "repayment_advice", "due": due.date().isoformat()}]
    row["confidence"] = money("0.84")
    return [row]


def looks_like_alipay_export(text: str) -> bool:
    return "账务流水号" in text and "发生时间" in text


def looks_like_wechat_export(text: str) -> bool:
    return "微信支付账单" in text or ("交易时间" in text and "交易对方" in text and "金额(元)" in text)


def _row(**kwargs) -> dict:
    merchant = kwargs["merchant"]
    description = kwargs["description"]
    amount = money(kwargs["amount"])
    category = kwargs.get("category") or categorize(merchant, description)
    return {
        "source_kind": kwargs["source_kind"],
        "account": kwargs["account"],
        "occurred_at": kwargs["occurred_at"],
        "merchant_raw": merchant,
        "merchant_normalized": normalize_merchant(merchant),
        "description": description,
        "amount": amount,
        "currency": kwargs["currency"],
        "direction": "credit" if amount > 0 else "debit",
        "category": category,
        "citation": kwargs["citation"],
        "confidence": money("0.93"),
        "extractor": kwargs["extractor"],
        "source_row_key": f"{kwargs['filename']}:{kwargs['external_id']}",
        "external_id": kwargs["external_id"],
        "payment_method": kwargs.get("payment_method", ""),
    }


def _clean(value: object) -> str:
    if value is None:
        return ""
    return str(value).replace("\t", " ").strip()


def _alipay_category(kind: str, merchant: str, description: str) -> str:
    if kind in {"提现", "转账"}:
        return "transfer"
    if kind == "收费":
        return "fees"
    if kind == "交易退款":
        return categorize(merchant, description)
    return categorize(merchant, description)


def _boc_category(merchant: str, txn_name: str) -> str:
    blob = f"{merchant} {txn_name}"
    if "提现" in blob or "转账" in blob:
        return "transfer"
    return categorize(merchant, txn_name)


def _hangseng_category(description: str, amount: Decimal) -> str:
    blob = description.upper()
    if "CREDIT INTEREST" in blob:
        return "income"
    if any(token in blob for token in ("TRANSFER", "CR TO", "WISE PAYMENTS")):
        return "transfer"
    if "INSTALMENT LOAN" in blob or "MORTGAGE" in blob:
        return "housing"
    if "BANK CHARGE" in blob:
        return "fees"
    if amount > 0:
        return "income"
    return categorize(description, description)


def _boc_noise(line: str) -> bool:
    text = line.strip()
    return text.startswith(("记账日期", "中国银行", "交易区间", "借记卡号", "账号：", "第", "打印"))


def _join_wrapped(left: str, right: str) -> str:
    if left and right and _is_cjk(left[-1]) and _is_cjk(right[0]):
        return left + right
    return f"{left} {right}".strip()


def _is_cjk(char: str) -> bool:
    return "\u4e00" <= char <= "\u9fff"


def _boc_merchant(rest: str) -> tuple[str, str]:
    txn_name = rest.split()[0] if rest.split() else "Bank of China"
    pieces = re.split(r"-{3,}", rest)
    candidates = [re.sub(r"\s+", " ", piece).strip(" -") for piece in pieces if piece.strip(" -")]
    merchant = ""
    for piece in candidates[1:]:
        cleaned = re.sub(r"\b[A-Z]?\d[\dA-Z]{5,}\b", "", piece)
        cleaned = re.sub(r"\s+N$", "", cleaned).strip(" -")
        if cleaned and cleaned not in {"网上快捷支付", "网上快捷退款", "无卡支付"}:
            merchant = cleaned
            break
    if not merchant:
        merchant = candidates[-1] if candidates else rest
    # Statements repeat the counterparty name. Keep one copy.
    half = len(merchant) // 2
    if half >= 4 and merchant[:half].strip() == merchant[half:].strip():
        merchant = merchant[:half].strip()
    merchant = _collapse_repeated_merchant(merchant)
    return merchant or "Bank of China", txn_name


def _collapse_repeated_merchant(merchant: str) -> str:
    text = re.sub(r"\s+", " ", merchant).strip()
    compact = re.sub(r"[\s()（）\-]", "", text)
    half = len(compact) // 2
    if half >= 4 and compact[:half] == compact[half:]:
        # Keep the first readable half from the original text.
        for split_at in range(len(text) // 2 - 4, len(text) // 2 + 8):
            if split_at <= 0 or split_at >= len(text):
                continue
            left = re.sub(r"[\s()（）\-]", "", text[:split_at])
            right = re.sub(r"[\s()（）\-]", "", text[split_at:])
            if left and left == right:
                return text[:split_at].strip(" -")
    return text


def _parse_card_date(value: str) -> datetime:
    day, mon, year = value.split()
    return datetime(int(year), MONTHS[mon.lower()], int(day))


def _statement_date(text: str) -> datetime:
    match = re.search(r"Statement Date\s+(\d{1,2} [A-Za-z]{3} \d{4})", text)
    if not match:
        raise ValueError("Hang Seng statement date was not found")
    return dateparser.parse(match.group(1))


def _hangseng_date(day_text: str, statement_date: datetime, pending: str) -> datetime:
    match = re.search(r"(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", pending)
    if not match:
        raise ValueError(f"Hang Seng transaction date was not found in {pending}")
    month = MONTHS[match.group(2).lower()]
    year = statement_date.year
    if month > statement_date.month:
        year -= 1
    return datetime(year, month, int(match.group(1)))


def _normalize_ocr_number(value: str) -> str:
    return re.sub(r"\s+", "", value).replace("，", ",")


def _parse_ocr_day_month(value: str) -> datetime:
    match = re.search(r"(\d{1,3})\s*([A-Za-z]{3})\s*(\d{4})", value)
    if not match:
        raise ValueError(f"Could not read date {value}")
    day = int(match.group(1))
    if day > 31:
        day = int(str(day)[-2:])
    month = MONTHS[match.group(2).lower()[:3]]
    return datetime(int(match.group(3)), month, day)
