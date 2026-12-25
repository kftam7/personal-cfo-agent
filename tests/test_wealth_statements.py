from datetime import date
from pathlib import Path

from core.money import money
from phase2.parser import parse_wealth_file
from phase2.statements import parse_wealth_text


HSBC = """
Exchange Rate
USD 7.800000 JPY 0.050000 CNY 1.100000
Bank code  024
Statement Date 9 Dec 2026
FINANCIAL POSITION
ACCOUNT SUMMARY
HKD Statement Savings HKD 100.00 100.00
Current HKD 20.00 20.00
Foreign Currency Savings JPY 1,000 50.00
USD 10.00 78.00
CNY 5.00 5.50
Time Deposits Foreign Currency USD 50.00 390.00
HKD Savings 000-000000 HKD 3.00 3.00
Foreign Currency Current 000-000000 CNY 2.00 2.20
Equities HKD 40.00 40.00
Mortgage Total 9.00DR
CUHK World Mastercard 0000 HKD 1,000.00 4.00DR 4.00DR
"""

BRIGHT = """
BRIGHT SMART SECURITIES
30 Nov 2026
Statement Date
Balance B/F 承上結餘 12.50
12.50Balance C/F 結餘轉下
Portfolio & Margin Ratio
USD Product 美元產品
ABCD SAMPLE INC 10.50000012 12 126.00
"""

BINANCE = """
ACCOUNT STATEMENT
Report Period: November 01, 2026 - November 30, 2026
Binance
Asset Allocation Your Consolidated Top 10 Assets
BTC
Bitcoin 0.123456 0.123456 / 0.000000 $10,000.000000
SOL
Solana 1.250000 1.250000 / 0.000000 $20.000000
USDC
USDC 2.000000 2.000000 / 0.000000 $1.000000
Page 2 /
"""

FUTU_STOCK = """
富途
證券月結單
2026/11
參考匯率：USD/HKD=7.800000 CNH/HKD=1.100000
期初概覽-股票和股票期權
ZZZ(Old) US USD 1 1.0000 - 1.00
期末概覽
現金結餘 78.00 0.00 10.00 0.00 0.00 0.00 0.00
期末概覽-股票和股票期權
ABC(Sample ETF) US USD 5 12.5000 - 62.50
資金進出
2026/11/16 減少 資金調撥 USD -8.00 internal transfer to account(0000)
"""

FUTU_CRYPTO = """
富途
加密貨幣帳戶月結單
2026/11
港幣 10.0 10.0 0
美元 1.0000 1.2500 +0.2500
BTC 0.10000 0.12000 +0.02000 50,000.00 USD 6,000.00 USD
資金調撥轉入 美元 2026-11-14 11:51:46 8 -- +8 internal transfer from account( 0000)
買 BTC/USD 現貨 美元 -- -- 0.02000 100.00 0.10 0.10 -100.20 Venue
2026-11-14 12:13:34 5,000 0.02000 100.00
"""


def test_hsbc_statement_keeps_assets_and_flags_liabilities():
    statement = parse_wealth_text(HSBC, "hsbc.pdf")
    assert statement["account"] == "HSBC"
    assert statement["as_of"] == date(2026, 12, 9)
    symbols = {row["symbol"] for row in statement["holdings"]}
    assert "CASH-JPY" in symbols
    assert "HSBC-EQUITIES" in symbols
    assert "TD-USD" in symbols
    assert statement["fx_rates"]["JPY"] == "0.050000"
    assert any("mortgage" in flag for flag in statement["flags"])
    assert any("credit card" in flag for flag in statement["flags"])


def test_bright_smart_splits_smashed_price_and_quantity():
    statement = parse_wealth_text(BRIGHT, "bright.pdf")
    holding = next(row for row in statement["holdings"] if row["symbol"] == "ABCD")
    assert holding["quantity"] == money("12")
    assert holding["price"] == money("10.50")
    cash = next(row for row in statement["holdings"] if row["kind"] == "cash")
    assert cash["cash_amount"] == money("12.50")
    assert statement["as_of"] == date(2026, 11, 30)


def test_binance_reads_holdings_when_the_name_runs_into_the_quantity():
    smashed = BINANCE.replace("Bitcoin ", "Bitcoin").replace("Solana ", "Solana").replace("USDC 2", "USDC2")
    statement = parse_wealth_text(smashed, "binance.pdf")
    symbols = {row["symbol"] for row in statement["holdings"]}
    assert symbols == {"BTC", "SOL", "CASH-USDC"}


def test_bright_smart_reads_a_separated_price_and_quantity():
    separated = BRIGHT.replace("10.50000012 12", "10.500000 12 12")
    statement = parse_wealth_text(separated, "bright.pdf")
    holding = next(row for row in statement["holdings"] if row["symbol"] == "ABCD")
    assert holding["quantity"] == money("12")
    assert holding["price"] == money("10.50")


def test_binance_keeps_crypto_quantity_and_treats_usdc_as_cash():
    statement = parse_wealth_text(BINANCE, "binance.pdf")
    btc = next(row for row in statement["holdings"] if row["symbol"] == "BTC")
    assert btc["quantity"] == money("0.123456")
    assert btc["asset_class"] == "crypto"
    cash = next(row for row in statement["holdings"] if row["symbol"] == "CASH-USDC")
    assert cash["cash_amount"] == money("2.000000")
    assert statement["as_of"] == date(2026, 11, 30)


def test_futu_statements_read_ending_positions_and_internal_transfers():
    stock = parse_wealth_text(FUTU_STOCK, "futu-stock.pdf")
    assert stock["account"] == "Futu Securities"
    assert stock["holdings"][0]["symbol"] == "ABC"
    assert stock["holdings"][0]["quantity"] == money("5")
    assert any(row["symbol"] == "CASH-USD" for row in stock["holdings"])
    assert stock["activity"][0]["kind"] == "transfer"
    assert stock["fx_rates"]["USD"] == "7.800000"

    crypto = parse_wealth_text(FUTU_CRYPTO, "futu-crypto.pdf")
    btc = next(row for row in crypto["holdings"] if row["symbol"] == "BTC")
    assert btc["quantity"] == money("0.12000")
    buys = [row for row in crypto["activity"] if row["kind"] == "trade"]
    assert buys[0]["quantity"] == money("0.02000")
    assert buys[0]["occurred_on"] == date(2026, 11, 14)
    assert any(row["kind"] == "transfer" for row in crypto["activity"])


def test_unknown_pdf_text_is_rejected():
    try:
        parse_wealth_text("This is not a wealth statement and it is long enough to pass the empty check.", "notes.pdf")
    except ValueError as exc:
        assert "not a recognized wealth statement" in str(exc)
        return
    raise AssertionError("unknown statement text should be rejected")


def test_csv_upload_still_parses(tmp_path: Path):
    sample = Path(__file__).resolve().parents[1] / "samples" / "wealth" / "2026-11-futu.csv"
    statement = parse_wealth_file(sample)
    assert statement["account"] == "Futu"
    unknown = tmp_path / "notes.txt"
    unknown.write_text("nope", encoding="utf-8")
    try:
        parse_wealth_file(unknown)
    except ValueError:
        return
    raise AssertionError("txt wealth uploads should be rejected")
