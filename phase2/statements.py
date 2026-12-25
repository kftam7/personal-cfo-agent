"""Parse HSBC, Bright Smart, Binance, and Futu wealth statement PDFs."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

from core.money import money
from phase1.statements import extract_pdf_text

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def parse_wealth_pdf(path: Path) -> dict:
    return parse_wealth_bytes(path.read_bytes(), path.name)


def parse_wealth_bytes(raw: bytes, filename: str) -> dict:
    try:
        text = extract_pdf_text(raw)
    except Exception as exc:
        raise ValueError(f"{filename} could not be read as a PDF statement") from exc
    return parse_wealth_text(text, filename)


def parse_wealth_text(text: str, filename: str) -> dict:
    if len(re.sub(r"\[page \d+\]", "", text).strip()) < 40:
        raise ValueError(f"{filename} has no readable statement text")
    if "BRIGHT SMART" in text or "耀才證券" in text:
        statement = _bright_smart(text, filename)
    elif "ACCOUNT STATEMENT" in text and "Report Period" in text and "Binance" in text:
        statement = _binance(text, filename)
    elif "加密貨幣帳戶月結單" in text:
        statement = _futu_crypto(text, filename)
    elif "證券月結單" in text and "富途" in text:
        statement = _futu_stock(text, filename)
    elif ("Bank code" in text or "Integrated Account" in text) and "Statement Date" in text:
        statement = _hsbc(text, filename)
    else:
        raise ValueError(
            f"{filename} is not a recognized wealth statement. "
            "Upload an HSBC, Bright Smart, Binance, Futu securities, or Futu crypto PDF, or a brokerage CSV."
        )
    if not statement["holdings"]:
        raise ValueError(f"{filename} has no holdings or cash rows")
    return statement


def _hsbc(text: str, filename: str) -> dict:
    as_of = _english_date(_search(text, r"Statement Date\s+(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})", filename))
    holdings = []
    cash_rows = [
        (r"HKD Statement Savings HKD\s+([\d,]+\.\d+)", "CASH-HKD-SAVINGS", "HKD statement savings", "HKD"),
        (r"\nCurrent HKD\s+([\d,]+\.\d+)", "CASH-HKD-CURRENT", "HKD current", "HKD"),
        (r"Foreign Currency Savings JPY\s+([\d,]+)", "CASH-JPY", "JPY savings", "JPY"),
        (r"\nUSD\s+([\d,]+\.\d+)\s+[\d,]+\.\d+", "CASH-USD", "USD savings", "USD"),
        (r"\nCNY\s+([\d,]+\.\d+)\s+[\d,]+\.\d+", "CASH-CNY", "CNY savings", "CNY"),
        (r"Time Deposits Foreign Currency USD\s+([\d,]+\.\d+)", "TD-USD", "USD time deposit", "USD"),
        (r"HKD Savings\s+\S+\s+HKD\s+([\d,]+\.\d+)", "CASH-HKD-OTHER", "Other HKD savings", "HKD"),
        (r"Foreign Currency Current\s+\S+\s+CNY\s+([\d,]+\.\d+)", "CASH-CNY-OTHER", "Other CNY current", "CNY"),
    ]
    for pattern, symbol, name, currency in cash_rows:
        match = re.search(pattern, text)
        if match and _amount(match.group(1)) != 0:
            holdings.append(_cash(symbol, name, match.group(1), currency, filename))
    equity = re.search(r"Equities HKD\s+([\d,]+\.\d+)", text)
    if equity and _amount(equity.group(1)) != 0:
        amount = _amount(equity.group(1))
        holdings.append(
            _holding("HSBC-EQUITIES", "HSBC equities", "other", "1", str(amount), "HKD", filename, cost=str(amount))
        )
    flags = ["HSBC equities are stored as the statement total because the statement does not list each stock."]
    mortgage = re.search(r"Mortgage Total\s+([\d,]+\.\d+)DR", text)
    if mortgage:
        flags.append("The mortgage balance is a liability and is not included in market value.")
    card = re.search(r"Mastercard.*?([\d,]+\.\d+)DR", text)
    if card:
        flags.append("The credit card balance is a liability and is not included in market value.")
    fx = {}
    header = text.split("FINANCIAL POSITION", 1)[0]
    for currency, rate in re.findall(r"\b(USD|JPY|CNY)\s+(\d+\.\d+)", header):
        fx[currency] = rate
    return _statement(as_of, "HSBC", filename, holdings, [], flags, fx)


def _bright_smart(text: str, filename: str) -> dict:
    dated = re.search(r"Statement Date\s+(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})", text)
    if dated:
        as_of = _english_date(dated.group(1))
    else:
        as_of = _english_date(_search(text, r"(\d{1,2}\s+[A-Za-z]{3}\s+\d{4})", filename))
    holdings = []
    cash = re.search(r"([\d,]+\.\d+)\s*Balance C/F", text) or re.search(r"Balance B/F[^\d]*([\d,]+\.\d+)", text)
    if cash:
        holdings.append(_cash("CASH-USD", "USD cash", cash.group(1), "USD", filename))
    section = text.split("Portfolio & Margin", 1)[-1]
    seen = set()
    for match in re.finditer(
        r"(?:^|\n)([A-Z0-9.]{1,10})\s+([A-Z][A-Z0-9 .&'/-]+?)\s+(\d+\.\d+)\s+(\d+)(?:\s+\4)?\s+([\d,]+\.\d+)",
        section,
    ):
        symbol, name, price_token, quantity, _market = match.groups()
        if symbol in seen:
            continue
        if price_token.endswith(quantity) and price_token != quantity:
            price = _price_before_quantity(price_token, quantity)
        elif re.fullmatch(r"\d+\.\d+", price_token):
            price = price_token
        else:
            continue
        seen.add(symbol)
        currency = _bright_currency(section, match.start())
        asset = "hk_equity" if currency == "HKD" else "us_equity"
        holdings.append(_holding(symbol, name.strip(), asset, quantity, price, currency, filename))
    if re.search(r"\n[A-Z]{1,6}\s+[A-Z][A-Z0-9 .&'/-]+\s+\d+\.\d+", section) and not seen:
        raise ValueError(f"{filename} lists a Bright Smart holding that could not be read")
    flags = ["Bright Smart statement does not show cost, so cost starts at the statement price."]
    return _statement(as_of, "Bright Smart", filename, holdings, [], flags, {})


def _bright_currency(section: str, position: int) -> str:
    prefix = section[:position]
    usd = prefix.rfind("USD Product")
    hkd = prefix.rfind("HKD Product")
    if hkd > usd:
        return "HKD"
    return "USD"


def _price_before_quantity(smashed: str, quantity: str) -> str:
    if smashed.endswith(quantity) and len(smashed) > len(quantity):
        price = smashed[: -len(quantity)]
        if re.fullmatch(r"\d+\.\d+", price):
            return price
    raise ValueError("Bright Smart holding price could not be separated from the quantity")


def _binance(text: str, filename: str) -> dict:
    period = re.search(
        r"Report Period:\s+[A-Za-z]+\s+\d{1,2},\s+\d{4}\s+-\s+([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})",
        text,
    )
    if not period:
        raise ValueError(f"{filename} is missing the Binance report period")
    as_of = date(int(period.group(3)), MONTHS[period.group(1)[:3].lower()], int(period.group(2)))
    holdings = _binance_top_assets(text, filename) or _binance_crypto_holdings(text, filename)
    flags = ["Binance statement does not show purchase cost, so cost starts at the statement price."]
    return _statement(as_of, "Binance", filename, holdings, [], flags, {})


def _binance_top_assets(text: str, filename: str) -> list[dict]:
    block = text.split("Asset Allocation Your Consolidated Top 10 Assets", 1)
    if len(block) < 2:
        return []
    section = re.split(r"Page\s*2\b", block[1], maxsplit=1)[0]
    holdings = []
    for match in re.finditer(
        r"\n([A-Z0-9]{2,10})\n[A-Za-z0-9 .]+?\s*([\d.]+)\s+[\d.]+\s*/\s*[-\d.]+\s*\$([\d,]+\.\d+)",
        section,
    ):
        holdings.append(_binance_asset(match.group(1), match.group(2), match.group(3), filename))
    return holdings


def _binance_crypto_holdings(text: str, filename: str) -> list[dict]:
    block = text.split("Crypto Holdings (As of", 1)
    if len(block) < 2:
        return []
    section = block[1].split("Stock Holdings", 1)[0]
    holdings = []
    for match in re.finditer(
        r"\n([A-Z0-9]{2,10})\n[A-Za-z0-9 .]+?\s*\$([\d,]+\.\d+)\s+\$[-\d,.]+\n\s*([\d.]+)\s+",
        section,
    ):
        holdings.append(_binance_asset(match.group(1), match.group(3), match.group(2), filename))
    return holdings


def _binance_asset(symbol: str, quantity: str, price: str, filename: str) -> dict:
    if symbol in {"USDC", "USDT", "FDUSD"}:
        value = money(_amount(quantity) * _amount(price))
        return _cash(f"CASH-{symbol}", symbol, str(value), "USD", filename)
    return _holding(symbol, symbol, "crypto", quantity, price.replace(",", ""), "USD", filename)


def _futu_stock(text: str, filename: str) -> dict:
    month = re.search(r"證券月結單\s+(\d{4})/(\d{2})", text)
    if not month:
        raise ValueError(f"{filename} is missing the Futu statement month")
    as_of = _month_end(int(month.group(1)), int(month.group(2)))
    holdings = []
    ending = text.split("期末概覽-股票和股票期權", 1)
    section = ending[1] if len(ending) == 2 else ""
    for match in re.finditer(
        r"([A-Z0-9.]+)\(([^)]+)\)\s+([A-Z]{2})\s+(USD|HKD|CNY)\s+([\d,.]+)\s+([\d.]+)\s+-\s+([\d,]+\.\d+)",
        section,
    ):
        symbol, name, market, currency, quantity, price, _value = match.groups()
        asset = "us_equity" if market == "US" else "hk_equity" if market == "HK" else "other"
        holdings.append(_holding(symbol, name, asset, quantity.replace(",", ""), price, currency, filename))
    cash = re.search(
        r"期末概覽.*?現金結餘\s+[\d,]+\.\d+\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)\s+([\d,]+\.\d+)",
        text,
        re.S,
    )
    if cash:
        for amount, symbol, name, currency in (
            (cash.group(1), "CASH-HKD", "HKD cash", "HKD"),
            (cash.group(2), "CASH-USD", "USD cash", "USD"),
            (cash.group(3), "CASH-CNY", "CNY cash", "CNY"),
        ):
            if _amount(amount) != 0:
                holdings.append(_cash(symbol, name, amount, currency, filename))
    activity = []
    for match in re.finditer(
        r"(\d{4}/\d{2}/\d{2})\s+減少\s+資金調撥\s+(USD|HKD|CNY)\s+-?([\d,]+\.\d+)\s+(internal transfer[^\n]*)",
        text,
    ):
        activity.append(
            _activity(
                "transfer",
                match.group(1).replace("/", "-"),
                "CASH-" + match.group(2),
                match.group(3),
                match.group(2),
                filename,
                match.group(4),
            )
        )
    fx = {}
    rate = re.search(r"USD/HKD=([\d.]+)", text)
    if rate:
        fx["USD"] = rate.group(1)
    cnh = re.search(r"CNH/HKD=([\d.]+)", text)
    if cnh:
        fx["CNY"] = cnh.group(1)
    flags = ["Futu securities statement does not show cost, so cost starts at the statement price."]
    return _statement(as_of, "Futu Securities", filename, holdings, activity, flags, fx)


def _futu_crypto(text: str, filename: str) -> dict:
    month = re.search(r"加密貨幣帳戶月結單\s+(\d{4})/(\d{2})", text)
    if not month:
        raise ValueError(f"{filename} is missing the Futu crypto statement month")
    as_of = _month_end(int(month.group(1)), int(month.group(2)))
    holdings = []
    hkd = re.search(r"港幣\s+[\d.]+\s+([\d.]+)", text)
    usd = re.search(r"美元\s+[\d.]+\s+([\d.]+)", text)
    if hkd and _amount(hkd.group(1)) != 0:
        holdings.append(_cash("CASH-HKD", "HKD cash", hkd.group(1), "HKD", filename))
    if usd and _amount(usd.group(1)) != 0:
        holdings.append(_cash("CASH-USD", "USD cash", usd.group(1), "USD", filename))
    for match in re.finditer(
        r"\n([A-Z]{2,10})\s+([\d.]+)\s+([\d.]+)\s+[+\-\d.]+\s+([\d,]+\.\d+)\s+USD",
        text,
    ):
        holdings.append(
            _holding(match.group(1), match.group(1), "crypto", match.group(3), match.group(4).replace(",", ""), "USD", filename)
        )
    activity = []
    for match in re.finditer(
        r"資金調撥轉入\s+美元\s+(\d{4}-\d{2}-\d{2})[^\n]*?([\d,.]+)\s+--\s+\+?([\d,.]+)\s+(internal transfer[^\n]*)",
        text,
    ):
        activity.append(_activity("transfer", match.group(1), "CASH-USD", match.group(3), "USD", filename, match.group(4)))
    lines = text.splitlines()
    for index, line in enumerate(lines):
        buy = re.match(
            r"買\s+([A-Z]+)/USD\s+現貨\s+美元\s+--\s+--\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)",
            line,
        )
        if not buy:
            continue
        trade_date = as_of.isoformat()
        for follow in lines[index + 1 : index + 4]:
            dated = re.match(r"(\d{4}-\d{2}-\d{2})\s+", follow)
            if dated:
                trade_date = dated.group(1)
                break
        quantity = _amount(buy.group(2))
        amount = _amount(buy.group(3))
        price = money("0") if quantity == 0 else money(amount / quantity)
        fee = money(_amount(buy.group(4)) + _amount(buy.group(5)))
        activity.append(
            {
                "kind": "trade",
                "side": "buy",
                "occurred_on": date.fromisoformat(trade_date),
                "symbol": buy.group(1),
                "name": buy.group(1),
                "asset_class": "crypto",
                "quantity": quantity,
                "price": price,
                "amount": amount,
                "fee": fee,
                "currency": "USD",
                "citation": f"{filename}:{buy.group(1)}:{trade_date}",
            }
        )
    flags = ["Futu crypto statement does not show cost, so cost starts at the statement price."]
    return _statement(as_of, "Futu Crypto", filename, holdings, activity, flags, {})


def _statement(as_of, account, filename, holdings, activity, flags, fx) -> dict:
    return {
        "as_of": as_of,
        "account": account,
        "filename": filename,
        "holdings": holdings,
        "activity": activity,
        "flags": flags,
        "fx_rates": fx,
    }


def _holding(symbol, name, asset_class, quantity, price, currency, filename, cost=None) -> dict:
    price_amount = _amount(price)
    return {
        "symbol": symbol,
        "name": name,
        "asset_class": asset_class,
        "quantity": _amount(quantity),
        "price": price_amount,
        "cost_price": _amount(cost) if cost is not None else price_amount,
        "cash_amount": money("0"),
        "currency": currency,
        "kind": "holding",
        "citation": f"{filename}:{symbol}",
    }


def _cash(symbol, name, amount, currency, filename) -> dict:
    value = _amount(amount)
    return {
        "symbol": symbol,
        "name": name,
        "asset_class": "cash",
        "quantity": money("1"),
        "price": value,
        "cost_price": value,
        "cash_amount": value,
        "currency": currency,
        "kind": "cash",
        "citation": f"{filename}:{symbol}",
    }


def _activity(kind, occurred, symbol, amount, currency, filename, note) -> dict:
    return {
        "kind": kind,
        "side": "",
        "occurred_on": date.fromisoformat(occurred),
        "symbol": symbol,
        "name": note,
        "asset_class": "cash",
        "quantity": money("0"),
        "price": money("0"),
        "amount": _amount(amount),
        "fee": money("0"),
        "currency": currency,
        "citation": f"{filename}:{note}",
    }


def _amount(value: str) -> Decimal:
    return money(str(value).replace(",", "").replace("$", "").strip())


def _search(text: str, pattern: str, filename: str) -> str:
    match = re.search(pattern, text)
    if not match:
        raise ValueError(f"{filename} is missing a statement date")
    return match.group(1)


def _english_date(value: str) -> date:
    day, month, year = value.replace(",", "").split()
    return date(int(year), MONTHS[month[:3].lower()], int(day))


def _month_end(year: int, month: int) -> date:
    if month == 12:
        return date(year, 12, 31)
    return date.fromordinal(date(year, month + 1, 1).toordinal() - 1)
